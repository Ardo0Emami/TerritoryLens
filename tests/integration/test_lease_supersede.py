"""AC-09: only the current lease holder can write a receipt (doc 06 section 6)."""

import pytest
from tl_worker.outbox import claim, deliver_one, run_once

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-09")]


def test_superseded_lease_cannot_finalize_receipt(flow):
    d = flow.friday_decision()
    a = flow.dispatcher()
    (lease_a,) = claim(a, "t-north")  # worker A leases, then stalls past the lease
    assert run_once(flow.dispatcher()) == []  # still leased: B finds nothing
    flow.advance(61)
    assert run_once(flow.dispatcher()) == ["synced"]  # B re-claims under a new token
    stored = flow.sql("SELECT remote_receipt, lease_token, attempts FROM outbox")[0]

    assert deliver_one(a, lease_a) == "superseded"  # A's late result is discarded
    assert flow.sql("SELECT remote_receipt, lease_token, attempts FROM outbox")[0] == stored
    attempts = flow.sql("SELECT lease_token, outcome FROM delivery_attempts")
    assert [o for _, o in attempts] == ["synced"] and attempts[0][0] != lease_a.token
    assert list(flow.remote_notes()) == [d["decision_id"]]  # one remote note either way
