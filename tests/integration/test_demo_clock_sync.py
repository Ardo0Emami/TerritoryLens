import pytest

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-02")]

THU_1000, THU_1100 = "2026-01-08T10:00:00Z", "2026-01-08T11:00:00Z"


def _set_clock(api, now, sync):
    return api.post(None, "/_demo/clock", json={"now": now, "sync": sync})


def _status(api):
    return api.preview("rep-north", 1042, "north-1").json()


def test_synced_clock_at_the_cooldown_boundary_is_eligible_under_v4(api):
    assert _set_clock(api, THU_1000, True).status_code == 200
    b = _status(api)
    assert (b["status"], b["reasons"], b["can_prioritize"]) == ("eligible", [], True)


def test_unsynced_clock_after_the_monday_sync_is_stale(api):
    assert _set_clock(api, THU_1000, False).status_code == 200
    b = _status(api)
    assert (b["status"], b["reasons"]) == ("needs_review", ["FEED_STALE"])


def test_sync_is_unavailable_without_demo_controls(make_api):
    api = make_api(demo_controls=False)
    assert _set_clock(api, THU_1000, True).status_code in (400, 404)
