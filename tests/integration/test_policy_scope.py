import pytest

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-15")]


def code(r):
    return r.status_code, r.json()["error"]["code"]


def test_a_south_operator_cannot_see_or_change_north_policies_or_simulations(sim):
    sim.thursday()
    d = sim.draft(72)
    rid = sim.submit(d).json()["result_id"]
    sim.run()
    api = sim.api

    mine = api.get("op-south", "/v1/policies").json()
    assert mine["policy_id"] == "br-south" and mine["drafts"] == []
    # north's brand id and north's draft id, each under both brand paths: always 404
    assert code(
        api.post("op-south", "/v1/policies/br-north/drafts", json={"cooldown_hours": 1})
    ) == (404, "not_found")
    assert code(sim.submit(d, key="op-south", brand="br-north")) == (404, "not_found")
    assert code(sim.submit(d, key="op-south", brand="br-south")) == (404, "not_found")
    assert code(sim.publish(d, key="op-south")) == (404, "not_found")
    put = api.call(
        "PUT",
        "op-south",
        f"/v1/policies/br-south/drafts/{d['draft_id']}",
        json={"cooldown_hours": 1, "draft_version": 1},
    )
    assert code(put) == (404, "not_found")
    assert code(sim.view(rid, key="op-south")) == (404, "not_found")
    assert code(sim.view("garbage", key="op-south")) == (404, "not_found")

    assert api.sql(
        "t-north", "SELECT policy_version FROM policy_pointer WHERE tenant_id = 't-north'"
    ) == [("v4",)]
    assert api.sql(
        "t-north", "SELECT draft_version FROM policy_drafts WHERE tenant_id = 't-north'"
    ) == [(1,)]


def test_a_rep_is_forbidden_everywhere(sim):
    sim.thursday()
    d = sim.draft(72)
    rid = sim.submit(d).json()["result_id"]
    api = sim.api
    calls = [
        api.get("rep-north", "/v1/policies"),
        api.post("rep-north", "/v1/policies/br-north/drafts", json={"cooldown_hours": 72}),
        sim.submit(d, key="rep-north"),
        sim.publish(d, key="rep-north"),
        sim.view(rid, key="rep-north"),
    ]
    assert [code(r) for r in calls] == [(403, "forbidden")] * 5
    assert api.sql(
        "t-north", "SELECT policy_version FROM policy_pointer WHERE tenant_id = 't-north'"
    ) == [("v4",)]
