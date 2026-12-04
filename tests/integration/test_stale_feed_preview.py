import pytest

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-02")]

WED = "2026-01-07T12:00:00Z"


def test_stale_source_needs_review_and_cannot_prioritize_but_keeps_the_stored_rank(api):
    b = api.preview("rep-north", 1042, "north-1", WED).json()
    assert (b["status"], b["reasons"], b["reevaluate_at"]) == ("needs_review", ["FEED_STALE"], None)
    assert b["can_prioritize"] is False and b["contributions"] == []
    assert (b["historical_context"]["rank"], b["historical_context"]["score"]) == (3, 73)


def test_restriction_blocks_before_the_feed_is_considered(api):
    b = api.preview("rep-north", 1051, "north-1", WED).json()
    assert (b["status"], b["reasons"]) == ("blocked", ["RESTRICTION_ACTIVE"])
    assert b["historical_context"]["rank"] is None


def test_missing_plan_needs_review_evidence_missing(api):
    b = api.preview("rep-north", 1063, "north-1", "2026-01-05T12:00:00Z").json()
    assert (b["status"], b["reasons"]) == ("needs_review", ["EVIDENCE_MISSING"])
