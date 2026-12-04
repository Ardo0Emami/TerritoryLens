"""AC-09: a decision is a durable replay reference; its key repeats from the record."""

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-09")]


def test_replayable_prior_decision_keeps_original_versions(flow):
    pv = flow.ready()
    first = flow.decide("replay-key-001", pv)
    assert first.status_code == 201
    d = first.json()
    flow.publish_v5()  # later policy publication must not rewrite history
    flow.set_clock("2026-01-12T09:00:00Z", sync=True)

    got = flow.api.get("rep-north", f"/v1/decisions/{d['decision_id']}").json()
    assert got["versions"] == {
        "policy_version": "v4",
        "model_version": "baseline-1",
        "feature_version": "f1",
        "decision_version": "d1",
    }
    assert (got["state_version"], got["snapshot_as_of"]) == (1, "2026-01-05T12:00:00Z")
    assert got["evidence_ids"] == [e["id"] for e in pv["evidence"]]
    assert got["created_at"] == "2026-01-09T10:05:00Z"

    again = flow.decide("replay-key-001", pv)  # replay: original result, no new rows
    assert again.status_code == 200 and again.headers["Idempotent-Replayed"] == "true"
    assert again.json() == d
    assert flow.counts() == (1, 1, 1)


def test_replay_is_served_only_to_an_actor_who_is_still_authorized(flow):
    pv = flow.ready()
    ref = flow.ref()
    first = flow.decide("replay-key-002", pv)
    flow.sql(
        "UPDATE memberships SET revoked_at = now() WHERE principal_id = "
        "(SELECT principal_id FROM principals WHERE subject = 'rep-north')"
    )
    r = flow.decide("replay-key-002", pv, snapshot_ref=ref)
    assert r.status_code in (403, 404)
    assert first.json()["decision_id"] not in r.text


def test_decision_reads_are_scoped_and_expose_delivery(flow):
    d = flow.friday_decision()
    assert d["delivery"]["state"] == "pending" and d["delivery"]["attempts"] == 0
    path = f"/v1/decisions/{d['decision_id']}"
    assert flow.api.get("op-north", path).status_code == 200
    assert flow.api.get("rep-south", path).status_code == 404  # another tenant
    assert flow.api.get("rep-unassigned", path).status_code == 404  # no territory
    assert flow.api.get("rep-north", "/v1/decisions/not-a-uuid").status_code == 422
    detail = flow.api.get(
        "rep-north",
        "/v1/providers/1042/recommendation-detail",
        params={"snapshot_ref": flow.api.snapshot_ref("rep-north", "north-1")},
    ).json()
    assert detail["delivery"]["decision_id"] == d["decision_id"]
    assert detail["delivery"]["state"] == "pending"
