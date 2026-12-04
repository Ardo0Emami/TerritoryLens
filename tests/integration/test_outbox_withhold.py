"""AC-09: a state change between commit and dispatch withholds the note, never the decision."""

import pytest
from tl_worker.outbox import run_once

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-09")]

RESTRICTION = (
    '[{"id": "r-1", "starts_at": "2026-01-09T09:00:00Z", "ends_at": "2026-01-12T09:00:00Z"}]'
)


def test_dispatch_withheld_after_state_change(flow):
    d = flow.friday_decision()
    before = flow.sql("SELECT * FROM decisions")
    flow.sql(
        "UPDATE provider_state SET restrictions = CAST(:r AS jsonb), "
        "state_version = state_version + 1 WHERE provider_id = 1042",
        r=RESTRICTION,
    )
    assert run_once(flow.dispatcher()) == ["deferred"]
    assert flow.remote_notes() == {}  # no external call was made
    assert (
        flow.crm_app.get("/_fixtures/state", headers={"X-Control-Token": "ctl"})
        .json()["calls"]
        .get("PUT /v1/notes/" + d["decision_id"])
        is None
    )
    assert flow.sql("SELECT * FROM decisions") == before  # the historical decision is untouched
    state, err = flow.sql("SELECT state, error_class FROM outbox")[0]
    assert (state, err) == ("deferred", "blocked_before_dispatch")
    assert flow.audits("outbox.deferred") == 1
    got = flow.api.get("rep-north", f"/v1/decisions/{d['decision_id']}").json()
    assert got["delivery"]["state"] == "deferred" and "Withheld" in got["delivery"]["message"]
    assert run_once(flow.dispatcher()) == []  # terminal: never picked up again


def test_unchanged_state_delivers(flow):
    d = flow.friday_decision()
    assert run_once(flow.dispatcher()) == ["synced"]
    note = flow.remote_notes()[d["decision_id"]]["body"]
    assert note["external_ref"] == d["decision_id"]
    assert note["decision"]["policy_version"] == "v4" and note["informational"] is True
    assert "2026-01-09T10:05:00Z under policy v4" in note["text"]
