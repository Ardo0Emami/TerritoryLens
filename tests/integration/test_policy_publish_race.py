# ruff: noqa: E501
import threading

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-15")]


def audits(sim) -> int:
    return sim.api.sql(
        "t-north",
        "SELECT count(*) FROM audit_log WHERE action = 'policy.publish' AND tenant_id = 't-north'",
    )[0][0]


def test_concurrent_publishes_against_one_prior_version_give_one_success(sim):
    sim.thursday()
    d = sim.draft(72)
    before = audits(sim)
    out: list[tuple[int, str | None]] = []
    lock = threading.Lock()

    def go() -> None:
        r = sim.publish(d)
        with lock:
            out.append((r.status_code, None if r.status_code == 200 else r.json()["error"]["code"]))

    ts = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]

    assert sorted(out, key=str) == [(200, None)] + [(409, "policy_version_conflict")] * 4
    rows = sim.api.sql(
        "t-north",
        "SELECT policy_version, pointer_version FROM policy_pointer WHERE tenant_id = 't-north'",
    )
    assert rows == [("v5", 2)]
    assert (
        sim.api.sql("t-north", "SELECT count(*) FROM policy_versions WHERE tenant_id = 't-north'")[
            0
        ][0]
        == 2
    )
    assert audits(sim) == before + 1


def test_publish_records_the_exact_draft_and_audits_prior_and_new_version(sim):
    sim.thursday()
    d = sim.draft(72)
    r = sim.publish(d)
    assert r.status_code == 200
    b = r.json()
    assert (b["policy_version"], b["previous_version"]) == ("v5", "v4") and b["audit_id"]
    row = sim.api.sql(
        "t-north",
        "SELECT rules, checksum FROM policy_versions WHERE policy_version = 'v5' AND tenant_id = 't-north'",
    )[0]
    assert row[0]["cooldown_hours"] == 72
    assert row[1] == "sha256:c1717a5220cf9a4576e74de3f3b9b8c5bff10438d0d70dd38d01f27f826380f8"
    det = sim.api.sql(
        "t-north", "SELECT details, actor FROM audit_log WHERE audit_id = :a", a=int(b["audit_id"])
    )[0]
    assert det[0]["prior_version"] == "v4" and det[0]["new_version"] == "v5"
    assert det[0]["reason"] == "Longer cooldown after digital touches" and det[1] is not None
    me = sim.api.get("op-north", "/v1/me").json()
    assert me["active_policy_version"] == "v5"


def test_a_draft_that_moved_is_draft_version_conflict_and_changes_nothing(sim):
    d = sim.draft(72)
    sim.api.call(
        "PUT",
        "op-north",
        f"/v1/policies/br-north/drafts/{d['draft_id']}",
        json={"cooldown_hours": 96, "draft_version": 1},
    )
    r = sim.publish(d)  # reviewed version 1, stored is 2
    assert (r.status_code, r.json()["error"]["code"]) == (409, "draft_version_conflict")
    wrong = sim.publish({**d, "draft_version": 2})  # right version, checksum of version 1
    assert wrong.status_code == 409 and wrong.json()["error"]["code"] == "draft_version_conflict"
    assert sim.api.sql(
        "t-north", "SELECT policy_version FROM policy_pointer WHERE tenant_id = 't-north'"
    ) == [("v4",)]


def test_a_stale_based_draft_is_rejected_not_rebased(sim):
    old, newer = sim.draft(72), sim.draft(96)
    assert sim.publish(newer).status_code == 200
    r = sim.publish(old, prior="v5")  # prior matches the pointer, but the draft was based on v4
    assert (r.status_code, r.json()["error"]["code"]) == (409, "draft_version_conflict")
    assert r.json()["error"]["details"]["base_policy_version"] == "v4"
    assert sim.publish(old, prior="v4").json()["error"]["code"] == "policy_version_conflict"
