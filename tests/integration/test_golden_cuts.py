import pytest

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-02")]

TUE_BEFORE, TUE_AFTER = "2026-01-06T10:05:00Z", "2026-01-06T10:15:00Z"


def test_preview_before_the_touch_is_known_is_eligible_rank_3_score_73(api):
    r = api.preview("rep-north", 1042, "north-1", TUE_BEFORE)
    b = r.json()
    assert r.status_code == 200
    assert (b["status"], b["reasons"], b["reevaluate_at"], b["can_prioritize"]) == (
        "eligible",
        [],
        None,
        True,
    )
    assert b["historical_context"]["rank"] == 3 and b["historical_context"]["score"] == 73
    assert b["historical_context"]["snapshot_as_of"] == "2026-01-05T12:00:00Z"
    assert b["contributions"] == [
        {"feature": "interest", "feature_bp": 8000, "weight_bp": 5000, "weighted": 40_000_000},
        {"feature": "follow_up_due", "feature_bp": 5000, "weight_bp": 3500, "weighted": 17_500_000},
        {"feature": "coverage_gap", "feature_bp": 10000, "weight_bp": 1500, "weighted": 15_000_000},
    ]
    assert b["versions"] == {
        "policy_version": "v4",
        "model_version": "baseline-1",
        "feature_version": "f1",
        "decision_version": "d1",
    }
    assert b["scorer"] == {"mode": "local"} and b["preview_ref"]


def test_preview_after_the_touch_is_blocked_with_evidence_and_reevaluation_time(api):
    b = api.preview("rep-north", 1042, "north-1", TUE_AFTER).json()
    assert b["status"] == "blocked" and b["reasons"] == ["COOLDOWN_ACTIVE"]
    assert [e["id"] for e in b["evidence"]] == ["e-1042-dt1"]
    assert b["evidence"][0]["occurred_at"] == "2026-01-06T10:00:00Z"
    assert b["reevaluate_at"] == "2026-01-08T10:00:00Z"
    assert b["can_prioritize"] is False and b["contributions"] == []
    assert b["historical_context"]["rank"] == 3 and b["historical_context"]["score"] == 73


def test_list_keeps_snapshot_rank_and_score_and_shows_a_blocked_badge(api):
    def row_1042(at):
        r = api.get(
            "rep-north", "/v1/territories/north-1/recommendations", headers={"X-Eval-Time": at}
        )
        return next(i for i in r.json()["items"] if i["provider_id"] == 1042)

    before, after = row_1042(TUE_BEFORE), row_1042(TUE_AFTER)
    assert (before["rank"], before["score"]) == (3, 73) == (after["rank"], after["score"])
    assert before["current_readiness"]["status"] == "eligible"
    assert after["current_readiness"] == {
        "status": "blocked",
        "reasons": ["COOLDOWN_ACTIVE"],
        "source": "recorded",
        "evaluated_at": TUE_AFTER,
        "until": "2026-01-08T10:00:00Z",
    }


def test_monday_list_is_the_hand_calculated_ranking(api):
    r = api.get("rep-north", "/v1/territories/north-1/recommendations", params={"limit": 50})
    body = r.json()
    assert [(i["rank"], i["provider_id"], i["score"]) for i in body["items"]] == [
        (1, 1008, 90),
        (2, 1015, 80),
        (3, 1042, 73),
        (4, 1077, 73),
        (5, 1090, 70),
        (6, 1120, 60),
        (7, 1099, 0),
    ]
    assert body["next_cursor"] is None and body["limit"] == 50
    assert body["snapshot"]["as_of"] == "2026-01-05T12:00:00Z"
    assert (body["snapshot"]["policy_version"], body["snapshot"]["generation"]) == ("v4", 1)
    assert r.headers["cache-control"] == "private, no-store"


def test_detail_shows_the_stored_snapshot_and_never_a_live_score(api):
    ref = api.snapshot_ref("rep-north", "north-1")
    r = api.get(
        "rep-north",
        "/v1/providers/1042/recommendation-detail",
        params={"snapshot_ref": ref},
        headers={"X-Eval-Time": TUE_AFTER},
    )
    b = r.json()
    assert (b["rank"], b["score"], b["as_of_notice"]) == (3, 73, "historical")
    assert [c["weighted"] for c in b["contributions"]] == [40_000_000, 17_500_000, 15_000_000]
    assert b["coverage"] == {
        "window_start": "2025-12-22T12:00:00Z",
        "window_end": "2026-01-05T12:00:00Z",
        "complete": True,
    }
    assert b["latest_readiness"]["status"] == "blocked"
    assert b["snapshot"]["decision_version"] == "d1" and b["delivery"] is None


def test_other_tenants_1042_is_a_different_provider_unaffected_by_the_touch(api):
    b = api.preview("rep-south", 1042, "south-1", TUE_AFTER).json()
    assert b["status"] == "eligible" and b["historical_context"]["score"] == 66
    assert b["contributions"][1]["feature_bp"] == 1429


def test_me_lists_only_assigned_territories_with_their_snapshot(api):
    b = api.get("rep-north", "/v1/me").json()
    assert (b["auth_mode"], b["roles"], b["active_policy_version"]) == ("demo", ["rep"], "v4")
    assert b["tenant"] == {"id": "t-north", "name": "t-north", "brand": "br-north"}
    assert [t["id"] for t in b["territories"]] == ["north-1"]
    assert b["territories"][0]["snapshot"]["generation"] == 1
    assert b["features"] == {"preview_cache": "off", "challenger": "off", "briefing": "off"}


def test_seeded_snapshot_stores_unranked_rows_with_status_and_reasons(api):
    rows = api.sql(
        "t-north",
        "SELECT provider_id, status, reasons, rank, score FROM snapshot_rows "
        "WHERE tenant_id = 't-north' AND rank IS NULL ORDER BY provider_id",
    )
    assert [tuple(r) for r in rows] == [
        (1051, "blocked", ["RESTRICTION_ACTIVE"], None, None),
        (1063, "needs_review", ["EVIDENCE_MISSING"], None, None),
        (2002, "blocked", ["RESTRICTION_ACTIVE"], None, None),
    ]
