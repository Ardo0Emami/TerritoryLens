# ruff: noqa: E501
import pytest

THU_11 = "2026-01-08T11:00:00Z"
pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-15")]


def test_publish_moves_new_previews_to_v5_and_leaves_history_and_old_previews_alone(flow, sim_on):
    flow.set_clock(THU_11, sync=True)
    old = flow.preview()  # v4 preview, eligible at Thu 11:00
    assert old["status"] == "eligible" and old["versions"]["policy_version"] == "v4"
    sim = sim_on(flow)
    assert sim.publish(sim.draft(72)).status_code == 200

    # the v4 preview can no longer commit a prioritize
    r = flow.decide("thursday-key-0001", old)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "dependency_changed")
    assert "policy_version" in r.json()["error"]["details"]["changed"]
    assert flow.counts() == (0, 0, 0)

    # a new preview at the same instant uses v5: blocked until Friday 10:00
    new = flow.preview()
    assert new["versions"]["policy_version"] == "v5"
    assert (new["status"], new["reasons"], new["reevaluate_at"]) == (
        "blocked", ["COOLDOWN_ACTIVE"], "2026-01-09T10:00:00Z",
    )  # fmt: skip
    assert new["historical_context"]["rank"] == 3 and new["historical_context"]["score"] == 73

    # the snapshot is unchanged: still v4, 1042 still rank 3, score 73
    lst = flow.api.get("rep-north", "/v1/territories/north-1/recommendations").json()
    assert lst["snapshot"]["policy_version"] == "v4"
    row = next(i for i in lst["items"] if i["provider_id"] == 1042)
    assert (row["rank"], row["score"]) == (3, 73)
    assert flow.sql("SELECT DISTINCT policy_version FROM snapshots") == [("v4",)]
    assert flow.sql("SELECT rank, score FROM snapshot_rows WHERE provider_id = 1042 AND territory_id = 'north-1'") == [(3, 73)]  # fmt: skip


def test_after_publish_friday_10_is_eligible_under_v5(flow, sim_on):
    flow.set_clock(THU_11, sync=True)
    sim = sim_on(flow)
    assert sim.publish(sim.draft(72)).status_code == 200
    flow.set_clock("2026-01-09T09:59:59Z", sync=True)
    assert flow.preview()["status"] == "blocked"
    flow.set_clock(flow.FRI_10, sync=True)
    assert flow.preview()["status"] == "eligible"
