"""AC-08: a policy publish or provider_state update racing the commit gives one of two clean
outcomes, forced deterministically with a pause after the locks (doc 06 section 10)."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from tl_platform.db import tenant_tx

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-08")]


def pause_once(hooks):
    locked, release = threading.Event(), threading.Event()

    def hold():
        hooks.pop("after_locks")
        locked.set()
        assert release.wait(20)

    hooks["after_locks"] = hold
    return locked, release


def publish_pointer(flow):  # a publisher's own transaction, as the app role
    flow.publish_v5(flow.api.app.state.engine)


def bump_state(flow):  # the import apply transaction: provider_state FOR UPDATE, version + 1
    with tenant_tx(flow.worker, "t-north") as c:
        c.execute(
            text(
                "UPDATE provider_state SET state_version = state_version + 1 "
                "WHERE provider_id = 1042"
            )
        )


def blocked_then_released(flow, hooks, writer):
    """Commit paused holding its share locks; the writer must wait for it; returns the commit."""
    pv = flow.ready()
    locked, release = pause_once(hooks)
    with ThreadPoolExecutor(2) as ex:
        commit = ex.submit(flow.decide, "race-key-0001", pv)
        assert locked.wait(20)
        write = ex.submit(writer, flow)
        with pytest.raises(TimeoutError):
            write.result(timeout=0.7)  # blocked behind the commit's FOR SHARE lock
        release.set()
        write.result(timeout=20)
        return commit.result(timeout=20)


def test_publish_races_commit(flow, hooks):
    # commit first: it used v4 while v4 was current, and the publish waited for it
    r = blocked_then_released(flow, hooks, publish_pointer)
    assert r.status_code == 201 and r.json()["versions"]["policy_version"] == "v4"
    assert flow.one("SELECT policy_version FROM policy_pointer WHERE tenant_id = 't-north'") == "v5"


def test_publish_before_commit_is_dependency_changed(flow):
    pv = flow.ready()
    flow.publish_v5()
    r = flow.decide("race-key-0002", pv)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "dependency_changed"
    assert r.json()["error"]["details"] == {"changed": ["policy_version"]}
    assert flow.counts() == (0, 0, 0)


def test_state_update_races_commit(flow, hooks):
    r = blocked_then_released(flow, hooks, bump_state)
    assert r.status_code == 201 and r.json()["state_version"] == 1
    assert (
        flow.one(
            "SELECT state_version FROM provider_state "
            "WHERE tenant_id = 't-north' AND provider_id = 1042"
        )
        == 2
    )


def test_state_update_before_commit_is_dependency_changed(flow):
    pv = flow.ready()
    bump_state(flow)
    r = flow.decide("race-key-0003", pv)
    assert r.status_code == 409
    assert r.json()["error"]["details"] == {"changed": ["provider_state"]}
    assert flow.counts() == (0, 0, 0)


def test_stale_preview_rejected_with_refresh_conflict(flow):
    pv = flow.ready()
    flow.set_clock("2026-01-09T10:08:00Z")  # past the 120 s preview TTL
    r = flow.decide("stale-key-0001", pv)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "preview_expired")
    assert flow.counts() == (0, 0, 0)
    assert flow.one("SELECT count(*) FROM previews WHERE consumed_by_key IS NOT NULL") == 0
    flow.set_clock("2026-01-09T10:09:00Z")  # a fresh preview commits
    assert flow.decide("stale-key-0002", flow.preview()).status_code == 201


def test_a_feed_that_went_stale_is_dependency_changed(flow):
    pv = flow.ready()
    flow.set_clock("2026-01-10T11:00:00Z")  # 25 h after the last validated sync
    r = flow.decide("stale-key-0003", pv)
    assert r.status_code == 409 and r.json()["error"]["details"] == {"changed": ["feed"]}
    assert flow.counts() == (0, 0, 0)


def test_blocked_preview_cannot_prioritize_but_defer_works(flow):
    flow.set_clock("2026-01-06T10:15:00Z", sync=True)  # inside the 48 h cooldown
    pv = flow.preview()
    assert pv["status"] == "blocked"
    r = flow.decide("block-key-0001", pv)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "preview_not_eligible")
    assert r.json()["error"]["details"]["reasons"] == ["COOLDOWN_ACTIVE"]
    d = flow.decide("block-key-0002", None, action="defer", reason="Visiting next week")
    assert d.status_code == 201 and d.json()["delivery"]["state"] == "deferred"
    assert flow.counts() == (1, 1, 0)  # a defer writes no outbox row


def test_a_preview_is_single_use_and_bound_to_its_scope(flow):
    pv = flow.ready()
    assert flow.decide("use-key-00001", pv).status_code == 201
    again = flow.decide("use-key-00002", pv)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "preview_consumed")
    tampered = flow.decide("use-key-00003", {"preview_ref": pv["preview_ref"][:-4] + "AAAA"})
    assert (tampered.status_code, tampered.json()["error"]["code"]) == (400, "preview_invalid")
    other = flow.decide("use-key-00004", pv, provider_id=1077)
    assert (other.status_code, other.json()["error"]["code"]) == (400, "preview_invalid")
    assert flow.counts() == (1, 1, 1)
