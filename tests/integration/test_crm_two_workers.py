"""AC-11: two dispatchers, lease expiry mid-delivery, still exactly one remote note."""

import pytest
from tl_worker.outbox import claim

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-11")]

ONCE = {"method": "PUT", "path": "/v1/notes/*", "nth": [1]}


def test_two_workers_one_note_lease_expiry_survived(flow):
    d = flow.friday_decision()
    flow.faults(
        [
            {
                "match": ONCE,
                "action": {"type": "status", "status": 429, "headers": {"Retry-After": "5"}},
            },
            {"match": ONCE, "action": {"type": "timeout_after_commit", "hold_ms": 1}},
        ]
    )
    (crashed,) = claim(flow.dispatcher(), "t-north")  # worker A dies holding the lease
    assert flow.drain(2) == []  # leased: neither worker may take it
    flow.advance(61)  # the lease expires
    assert flow.drain(2) == ["pending"]  # exactly one of the two wins; 429
    flow.advance(1000)
    assert flow.drain(2) == ["pending"]  # committed remotely, response lost
    assert len(flow.remote_notes()) == 1
    flow.advance(1000)
    assert flow.drain(2) == ["synced"]
    assert flow.drain(2) == []

    (note,) = flow.remote_notes().values()
    assert note["external_ref"] == d["decision_id"] and flow.counts() == (1, 1, 1)
    rows = flow.sql("SELECT outcome, lease_token FROM delivery_attempts ORDER BY attempt_no")
    assert [o for o, _ in rows] == ["transient", "ambiguous", "synced"]
    assert crashed.token not in [t for _, t in rows]  # the dead worker never wrote an attempt
    assert flow.one("SELECT attempts FROM outbox") == 4  # its claim still counted
    got = flow.api.get("op-north", f"/v1/decisions/{d['decision_id']}").json()["delivery"]
    assert got["state"] == "synced" and got["receipt_id"] == note["receipt_id"]
