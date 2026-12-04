"""AC-08 (doc 06 section 10): one decision per idempotency key, whatever the concurrency."""

from concurrent.futures import ThreadPoolExecutor

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-08")]


def test_identical_concurrent_commits_one_decision(flow):
    pv = flow.ready()
    with ThreadPoolExecutor(16) as ex:
        rs = list(ex.map(lambda _: flow.decide("same-key-0001", pv), range(16)))
    assert sorted(r.status_code for r in rs) == [200] * 15 + [201]
    assert len({r.json()["decision_id"] for r in rs}) == 1
    assert flow.counts() == (1, 1, 1)
    assert [r.headers.get("Idempotent-Replayed") for r in rs].count("true") == 15


def test_different_payload_conflict(flow):
    pv = flow.ready()
    first = flow.decide("key-one-0001", pv)
    assert first.status_code == 201
    clash = flow.decide("key-one-0001", None, action="defer", reason="later")
    assert clash.status_code == 409
    assert clash.json()["error"]["code"] == "idempotency_key_reuse"
    assert "decision_id" not in clash.text  # the original is not disclosed
    assert flow.counts() == (1, 1, 1)


def test_parallel_different_payloads_one_winner(flow):
    pv = flow.ready()
    jobs = [
        lambda: flow.decide("race-key-0001", pv),
        lambda: flow.decide("race-key-0001", None, action="defer"),
    ]
    with ThreadPoolExecutor(2) as ex:
        rs = [f.result() for f in [ex.submit(j) for j in jobs]]
    assert sorted(r.status_code for r in rs) == [201, 409]
    assert flow.one("SELECT count(*) FROM decisions") == 1


def test_idempotency_key_is_required_and_bounded(flow):
    flow.set_clock(flow.FRI_10, sync=True)
    body = {
        "action": "defer",
        "provider_id": 1042,
        "territory_id": "north-1",
        "snapshot_ref": flow.api.snapshot_ref("rep-north", "north-1"),
    }
    assert flow.api.post("rep-north", "/v1/decisions", json=body).status_code == 422
    short = flow.api.post("rep-north", "/v1/decisions", json=body, headers={"Idempotency-Key": "x"})
    assert short.status_code == 422
