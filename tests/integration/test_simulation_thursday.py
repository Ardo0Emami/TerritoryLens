# ruff: noqa: E501
import pytest

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-14")]

ZERO = {"RESTRICTION_ACTIVE": 0, "FEED_STALE": 0, "FEED_INCOMPLETE": 0, "EVIDENCE_MISSING": 0,
        "COOLDOWN_ACTIVE": 0, "SCORER_UNAVAILABLE": 0, "SCORER_TIMEOUT": 0}  # fmt: skip


def test_thursday_11_cooldown_72h_blocks_one_more_provider_on_the_same_denominator(sim):
    sim.thursday()
    r = sim.submit(sim.draft(72))
    assert r.status_code == 202
    body = r.json()
    assert body["state"] == "queued" and body["pinned"]["draft_version"] == 1
    assert r.headers["location"] == f"/v1/simulations/{body['result_id']}"
    assert sim.view(body["result_id"]).json()["state"] == "queued"

    assert sim.run() == ["complete"]
    v = sim.view(body["result_id"]).json()
    assert v["state"] == "complete" and v["error"] is None
    res = v["result"]

    assert res["denominator"] == 11
    assert (
        res["baseline"]["policy_version"] == "v4" and res["candidate"]["policy_version"] == "draft"
    )
    assert res["baseline"]["counts"] == {
        "eligible": 8,
        "blocked": 2,
        "needs_review": 1,
        "score_unavailable": 0,
    }
    assert res["candidate"]["counts"] == {"eligible": 7, "blocked": 3, "needs_review": 1, "score_unavailable": 0}  # fmt: skip
    assert res["delta"]["counts"] == {
        "eligible": -1,
        "blocked": 1,
        "needs_review": 0,
        "score_unavailable": 0,
    }
    assert res["baseline"]["reasons"] == {**ZERO, "RESTRICTION_ACTIVE": 2, "EVIDENCE_MISSING": 1}
    assert res["candidate"]["reasons"] == {**ZERO, "RESTRICTION_ACTIVE": 2, "EVIDENCE_MISSING": 1, "COOLDOWN_ACTIVE": 1}  # fmt: skip
    assert res["delta"]["reasons"] == {**ZERO, "COOLDOWN_ACTIVE": 1}

    pairs = lambda rows: [(x["rank"], x["provider_id"], x["score"]) for x in rows]  # noqa: E731
    assert pairs(res["top20"]["baseline"]) == [
        (1, 1008, 90), (2, 1015, 80), (3, 1042, 73), (4, 1077, 73),
        (5, 1090, 70), (6, 1120, 60), (7, 2001, 50), (8, 1099, 0),
    ]  # fmt: skip
    assert pairs(res["top20"]["candidate"]) == [
        (1, 1008, 90), (2, 1015, 80), (3, 1077, 73), (4, 1090, 70),
        (5, 1120, 60), (6, 2001, 50), (7, 1099, 0),
    ]  # fmt: skip
    assert res["overlap"] == {"intersection": 7, "union": 8, "baseline_size": 8, "candidate_size": 7, "jaccard_bp": 8750}  # fmt: skip
    assert res["changed_providers"] == [
        {"provider_id": 1042, "from_status": "eligible", "to_status": "blocked",
         "reason": "COOLDOWN_ACTIVE", "reevaluate_at": "2026-01-09T10:00:00Z"}
    ]  # fmt: skip
    assert res["candidate"]["checksum"] == "sha256:c1717a5220cf9a4576e74de3f3b9b8c5bff10438d0d70dd38d01f27f826380f8"  # fmt: skip
    assert res["baseline"]["checksum"] == "sha256:db44e5de3e97a3c5fbc6db61ef8b62e979556b76fe46c5fb29ea5ba081492acb"  # fmt: skip


def test_jaccard_edge_cases():
    from tl_worker.simulator import jaccard_bp

    assert jaccard_bp(set(), set()) == 10000
    assert jaccard_bp({1}, set()) == 0
    assert jaccard_bp({1, 2}, {1, 2}) == 10000
    assert jaccard_bp({1, 2}, {2, 3}) == 3333


def test_submit_pins_the_draft_version_and_rejects_a_moved_one(sim):
    sim.thursday()
    d = sim.draft(72)
    api = sim.api
    r = api.call("PUT", "op-north", f"/v1/policies/br-north/drafts/{d['draft_id']}",
                 json={"cooldown_hours": 96, "draft_version": 1})  # fmt: skip
    assert r.json()["draft_version"] == 2
    stale = sim.submit(d)  # still names version 1
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "draft_version_conflict")
    assert stale.json()["error"]["details"] == {"current_draft_version": 2}
    assert sim.submit({**d, "draft_version": 2}).status_code == 202


def test_a_fourth_active_simulation_is_refused_and_bad_cooldown_is_422(sim):
    sim.thursday()
    d = sim.draft(72)
    assert [sim.submit(d).status_code for _ in range(3)] == [202, 202, 202]
    assert sim.submit(d).status_code == 429
    r = sim.api.post("op-north", "/v1/policies/br-north/drafts", json={"cooldown_hours": 9999})
    assert r.status_code == 422
