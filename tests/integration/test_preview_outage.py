import time

import pytest
from tl_platform.ports import ScorerUnavailable

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-06")]

MON = "2026-01-05T12:00:00Z"


def count_previews(api) -> int:
    return api.sql("t-north", "SELECT count(*) FROM previews")[0][0]


@pytest.mark.parametrize(
    ("fault", "code"), [("timeout", "SCORER_TIMEOUT"), ("unavailable", "SCORER_UNAVAILABLE")]
)
def test_scorer_fault_returns_typed_unavailable_with_snapshot_context(make_api, fault, code):
    api = make_api(scorer_fault=fault)
    r = api.preview("rep-north", 1042, "north-1", MON)
    b = r.json()
    assert r.status_code == 200
    assert (b["status"], b["reasons"], b["preview_ref"], b["can_prioritize"]) == (
        "score_unavailable",
        [code],
        None,
        False,
    )
    ctx = b["historical_context"]
    assert (ctx["snapshot_as_of"], ctx["rank"], ctx["score"]) == (MON, 3, 73)
    assert ctx["latest_readiness"]["status"] == "eligible" and b["evaluated_at"]
    assert count_previews(api) == 0  # nothing exists that could authorize a prioritize


def test_a_scorer_slower_than_its_deadline_is_a_timeout(make_api):
    class Slow:
        def score(self, request):
            time.sleep(0.5)
            return {}

    api = make_api(scorer_timeout_ms=50)
    api.app.state.scorer = Slow()
    b = api.preview("rep-north", 1042, "north-1", MON).json()
    assert (b["status"], b["reasons"]) == ("score_unavailable", ["SCORER_TIMEOUT"])


def test_a_response_that_fails_schema_validation_is_unavailable(make_api):
    class Wrong:
        def score(self, request):
            return {"schema_version": 2, "index": 99}

    class Broken:
        def score(self, request):
            raise ScorerUnavailable("boom")

    for scorer in (Wrong(), Broken()):
        api = make_api()
        api.app.state.scorer = scorer
        b = api.preview("rep-north", 1042, "north-1", MON).json()
        assert (b["status"], b["reasons"]) == ("score_unavailable", ["SCORER_UNAVAILABLE"])
        assert b["preview_ref"] is None and count_previews(api) == 0


def test_valid_preview_is_persisted_scoped_and_short_lived(api):
    api.post(None, "/_demo/clock", json={"now": "2026-01-06T10:05:00Z"})
    b = api.preview("rep-north", 1042, "north-1").json()  # eval_time defaults to the clock
    assert b["status"] == "eligible" and b["eval_time"] == "2026-01-06T10:05:00Z"
    assert b["expires_at"] == "2026-01-06T10:07:00Z"  # PREVIEW_TTL_SECONDS = 120
    [row] = api.sql(
        "t-north",
        "SELECT provider_id, territory_id, status, policy_version, expires_at, actor_id::text "
        "FROM previews",
    )
    me = api.get("rep-north", "/v1/me").json()["principal"]["id"]
    assert (row[0], row[1], row[2], row[3]) == (1042, "north-1", "eligible", "v4")
    assert row[4].isoformat().startswith("2026-01-06T10:07:00") and row[5] == me
    tok = api.app.state.keys.verify(b["preview_ref"])
    assert tok and (tok["t"], tok["p"], tok["r"], tok["d"]) == ("t-north", me, "north-1", 1042)


def test_blocked_preview_cannot_authorize(api):
    b = api.preview("rep-north", 1042, "north-1", "2026-01-06T10:15:00Z").json()
    assert b["status"] == "blocked" and b["can_prioritize"] is False and b["preview_ref"]


# AC-06 (commit side): an outage or a stale preview can never turn into a prioritize decision


def test_outage_gives_no_preview_so_prioritize_cannot_commit(make_flow):
    flow = make_flow(api_over={"scorer_fault": "timeout"})
    flow.set_clock(flow.FRI_10, sync=True)
    flow.set_clock(flow.FRI_1005)
    pv = flow.preview()
    assert pv["status"] == "score_unavailable" and pv["preview_ref"] is None
    missing = flow.decide("outage-key-001", pv)  # no preview_ref at all
    assert missing.status_code == 422
    forged = flow.decide("outage-key-002", {"preview_ref": "not.a.token"})
    assert (forged.status_code, forged.json()["error"]["code"]) == (400, "preview_invalid")
    assert flow.counts() == (0, 0, 0)


def test_a_preview_stale_after_an_outage_is_rejected_with_no_mutation(flow):
    pv = flow.ready()
    flow.set_clock("2026-01-09T10:20:00Z")  # the user came back after the TTL
    r = flow.decide("stale-key-0009", pv)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "preview_expired")
    assert flow.counts() == (0, 0, 0)
    assert flow.one("SELECT count(*) FROM previews WHERE consumed_by_key IS NOT NULL") == 0
