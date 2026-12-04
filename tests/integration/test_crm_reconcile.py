"""AC-11 (doc 07 sections 7-8): a CRM that ignores external_ref is never resent blindly."""

import pytest
from tl_worker.outbox import reconcile, run_once

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-11")]

POST = {"method": "POST", "path": "/v1/notes", "nth": [1]}


def test_non_idempotent_adapter_marks_unknown_and_reconciles(make_flow):
    flow = make_flow(note_mode="non_idempotent")
    d = flow.friday_decision()
    flow.faults([{"match": POST, "action": {"type": "timeout_after_commit", "hold_ms": 1}}])
    assert run_once(flow.dispatcher()) == ["unknown"]
    flow.advance(10_000)
    assert run_once(flow.dispatcher()) == []  # no automatic resend
    assert len(flow.remote_notes()) == 1  # but the CRM did store it

    assert reconcile(flow.dispatcher()) == {"synced": 1, "pending": 0, "failed": 0, "unknown": 0}
    state, receipt = flow.sql("SELECT state, remote_receipt FROM outbox")[0]
    (note,) = flow.remote_notes().values()
    assert state == "synced" and receipt["receipt_id"] == note["receipt_id"]
    assert len(flow.remote_notes()) == 1 and flow.counts() == (1, 1, 1)
    got = flow.api.get("rep-north", f"/v1/decisions/{d['decision_id']}").json()["delivery"]
    assert got["state"] == "synced"


def test_unknown_and_not_found_waits_for_an_explicit_choice(make_flow):
    flow = make_flow(note_mode="non_idempotent")
    flow.friday_decision()
    flow.faults([{"match": POST, "action": {"type": "status", "status": 500}}])  # not stored
    assert run_once(flow.dispatcher()) == ["unknown"]
    assert reconcile(flow.dispatcher())["unknown"] == 1  # nothing found: left for the operator
    assert flow.one("SELECT state FROM outbox") == "unknown"
    assert reconcile(flow.dispatcher(), "resend")["pending"] == 1
    assert run_once(flow.dispatcher()) == ["synced"]  # the explicit resend, one note
    assert len(flow.remote_notes()) == 1
    assert flow.audits("outbox.reconciled") == 1
