"""AC-11 (doc 07 sections 2, 7): scripted CRM faults never duplicate or lose a note."""

import pytest
from tl_worker.outbox import run_once

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-11")]

PUT = {"method": "PUT", "path": "/v1/notes/*", "nth": [1]}


def outcomes(flow):
    return [r[0] for r in flow.sql("SELECT outcome FROM delivery_attempts ORDER BY attempt_no")]


def test_429_then_timeout_after_commit_one_external_note(flow):
    d = flow.friday_decision()
    flow.faults(
        [
            {
                "match": PUT,
                "action": {"type": "status", "status": 429, "headers": {"Retry-After": "30"}},
            },
            {"match": PUT, "action": {"type": "timeout_after_commit", "hold_ms": 1}},
        ]
    )
    assert run_once(flow.dispatcher()) == ["pending"]  # 429: backed off by at least Retry-After
    assert run_once(flow.dispatcher()) == []  # not due yet
    flow.advance(40)
    assert run_once(flow.dispatcher()) == ["pending"]  # stored remotely, the answer never arrived
    assert len(flow.remote_notes()) == 1
    flow.advance(1000)
    assert run_once(flow.dispatcher()) == ["synced"]  # same external_ref: no second note

    assert outcomes(flow) == ["transient", "ambiguous", "synced"]  # durable attempts
    (note,) = flow.remote_notes().values()
    assert note["external_ref"] == d["decision_id"]
    assert flow.counts() == (1, 1, 1)
    got = flow.api.get("rep-north", f"/v1/decisions/{d['decision_id']}").json()["delivery"]
    assert (got["state"], got["attempts"], got["receipt_id"]) == ("synced", 3, note["receipt_id"])
    assert got["last_attempt_at"] and got["message"] == "CRM accepted the note."


def test_expired_auth_single_refresh(flow):
    flow.friday_decision()
    flow.faults([{"match": PUT, "action": {"type": "expire_auth"}}])
    assert run_once(flow.dispatcher()) == ["synced"]  # one token refresh, then the note lands
    assert len(flow.remote_notes()) == 1


def test_permanent_4xx_fails_without_retry(flow):
    flow.friday_decision()
    flow.faults(
        [
            {
                "match": {"method": "PUT", "path": "/v1/notes/*"},
                "action": {"type": "status", "status": 422},
            }
        ]
    )
    assert run_once(flow.dispatcher()) == ["failed"]
    assert flow.sql("SELECT state, error_class, attempts FROM outbox") == [
        ("failed", "permanent_4xx", 1)
    ]
    flow.advance(10_000)
    assert run_once(flow.dispatcher()) == []


def test_retries_exhausted_then_recovery_by_operator_retry(flow):
    d = flow.friday_decision()
    flow.faults(
        [
            {
                "match": {"method": "PUT", "path": "/v1/notes/*"},
                "action": {"type": "status", "status": 503},
            }
        ]
    )
    states = []
    for _ in range(8):  # attempts are bounded at 8 (doc 06 section 6)
        flow.advance(1000)
        states += run_once(flow.dispatcher())
    assert states == ["pending"] * 7 + ["failed"]
    assert flow.sql("SELECT state, error_class, attempts FROM outbox") == [
        ("failed", "attempts_exhausted", 8)
    ]
    flow.advance(10_000)
    assert run_once(flow.dispatcher()) == []  # a failed item is not retried by itself
    assert flow.remote_notes() == {}

    got = flow.api.get("rep-north", f"/v1/decisions/{d['decision_id']}").json()["delivery"]
    assert got["state"] == "failed" and got["error_class"] == "attempts_exhausted"
    path = f"/v1/outbox/{got['outbox_id']}/retry"
    assert flow.api.post("rep-north", path).status_code == 403  # operators only
    assert (
        flow.api.post("op-north", path.replace(got["outbox_id"], d["decision_id"])).status_code
        == 404
    )
    flow.crm_app.delete("/_faults", headers={"X-Control-Token": "ctl"})
    r = flow.api.post("op-north", path)
    assert (r.status_code, r.json()) == (200, {"state": "pending"})
    assert flow.api.post("op-north", path).status_code == 409  # no longer failed
    assert run_once(flow.dispatcher()) == ["synced"]
    assert len(flow.remote_notes()) == 1
    assert flow.audits("outbox.retry") == 1
    assert flow.one("SELECT count(*) FROM delivery_attempts") == 9  # attempt numbers keep growing
