import pytest
from tl_worker import simulator

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-14")]


def test_the_same_pins_give_the_same_result_twice(sim):
    sim.thursday()
    d = sim.draft(72)
    a, b = (sim.submit(d).json()["result_id"] for _ in range(2))
    assert sim.run() == ["complete", "complete"]
    va, vb = sim.view(a).json(), sim.view(b).json()
    assert a != b
    assert va["result"] == vb["result"] and va["result_digest"] == vb["result_digest"]
    assert va["result_digest"].startswith("sha256:")


def test_a_draft_edited_while_the_job_runs_does_not_change_the_result(sim):
    sim.thursday()
    d = sim.draft(72)
    rid = sim.submit(d).json()["result_id"]
    job = simulator.claim(sim.runner, "t-north")
    assert job is not None and sim.view(rid).json()["state"] == "running"

    edit = sim.api.call("PUT", "op-north", f"/v1/policies/br-north/drafts/{d['draft_id']}",
                        json={"cooldown_hours": 0, "draft_version": 1})  # fmt: skip
    assert edit.json()["draft_version"] == 2
    assert simulator.finish(sim.runner, job, simulator.compute(sim.runner, job))

    v = sim.view(rid).json()
    assert v["state"] == "complete" and v["draft_version"] == 1
    assert v["result"]["candidate"]["draft_version"] == 1
    assert v["result"]["candidate"]["cooldown_hours"] == 72
    assert v["result"]["candidate"]["counts"]["eligible"] == 7


def test_a_worker_that_lost_its_lease_cannot_write_and_a_complete_result_is_immutable(sim):
    sim.thursday()
    rid = sim.submit(sim.draft(72)).json()["result_id"]
    stale = simulator.claim(sim.runner, "t-north")
    sim.api.sql("t-north", "UPDATE simulations SET leased_until = now() - interval '1 minute'")
    fresh = simulator.claim(sim.runner, "t-north")  # attempt 2 takes over
    assert fresh is not None and fresh.token != stale.token
    assert not simulator.finish(sim.runner, stale, simulator.compute(sim.runner, stale))
    assert simulator.finish(sim.runner, fresh, simulator.compute(sim.runner, fresh))
    assert sim.view(rid).json()["state"] == "complete"
    with pytest.raises(Exception, match="immutable|not allowed|permission"):
        sim.api.sql("t-north", "UPDATE simulation_results SET result_digest = 'x'")


def test_a_job_out_of_attempts_fails_with_timeout(sim):
    sim.thursday()
    rid = sim.submit(sim.draft(72)).json()["result_id"]
    for _ in range(2):
        assert simulator.claim(sim.runner, "t-north") is not None
        sim.api.sql("t-north", "UPDATE simulations SET leased_until = now() - interval '1 minute'")
    assert simulator.claim(sim.runner, "t-north") is None
    v = sim.view(rid).json()
    assert v["state"] == "failed" and v["error"]["code"] == "timeout" and v["result"] is None
