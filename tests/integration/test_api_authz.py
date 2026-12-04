import pytest

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-04")]

LIST = "/v1/territories/north-1/recommendations"


def code(r):
    return r.status_code, r.json()["error"]["code"]


def test_missing_or_unknown_identity_is_401_with_a_bearer_challenge(api):
    for key in (None, "nobody-by-that-name"):
        r = api.get(key, "/v1/me")
        assert code(r) == (401, "unauthenticated")
        assert r.headers["www-authenticate"] == "Bearer"
    assert code(api.get(None, LIST)) == (401, "unauthenticated")


def test_wrong_role_is_403_and_names_the_required_role(api):
    ref = api.snapshot_ref("op-north", "north-1")
    r = api.preview("op-north", 1042, "north-1", ref=ref)
    assert code(r) == (403, "forbidden") and r.json()["error"]["details"] == {
        "required_role": "rep"
    }
    assert api.get("op-north", LIST).status_code == 200  # operators may read


def test_principal_without_membership_is_403(api):
    assert code(api.get("no-membership", "/v1/me")) == (403, "forbidden")
    assert code(api.get("no-membership", LIST)) == (403, "forbidden")


def test_revoking_a_membership_is_effective_on_the_next_request(api):
    assert api.get("rep-north", LIST).status_code == 200
    api.sql("t-north", "UPDATE memberships SET revoked_at = now() WHERE role = 'rep'")
    assert code(api.get("rep-north", LIST)) == (403, "forbidden")


def test_out_of_scope_and_absent_resources_look_identical_404(api):
    unassigned = api.get("rep-north", "/v1/territories/north-2/recommendations")
    absent = api.get("rep-north", "/v1/territories/does-not-exist/recommendations")
    foreign = api.get("rep-north", "/v1/territories/south-1/recommendations")
    nothing = api.get("rep-unassigned", LIST)
    strip = lambda r: {**r.json()["error"], "trace_id": ""}  # noqa: E731
    assert all(code(r) == (404, "not_found") for r in (unassigned, absent, foreign, nothing))
    assert strip(unassigned) == strip(absent) == strip(foreign) == strip(nothing)
    assert api.get("rep-unassigned", "/v1/me").json()["territories"] == []


def test_south_user_cannot_see_north_provider_1042(api):
    north_ref = api.snapshot_ref("rep-north", "north-1")
    south_ref = api.snapshot_ref("rep-south", "south-1")
    # north territory by id: 404; north snapshot_ref in the south tenant: 400, never data
    assert code(api.preview("rep-south", 1042, "north-1", ref=north_ref)) == (404, "not_found")
    r = api.get(
        "rep-south", "/v1/providers/1042/recommendation-detail", params={"snapshot_ref": north_ref}
    )
    assert code(r) == (400, "invalid_request")
    assert code(api.preview("rep-south", 1042, "south-1", ref=north_ref)) == (
        400,
        "invalid_request",
    )
    # the same provider id through their own scope is their own, different provider (score 66)
    own = api.get(
        "rep-south", "/v1/providers/1042/recommendation-detail", params={"snapshot_ref": south_ref}
    )
    assert own.json()["score"] == 66
    # a provider outside the snapshot is 404
    assert code(
        api.get(
            "rep-south",
            "/v1/providers/9999/recommendation-detail",
            params={"snapshot_ref": south_ref},
        )
    ) == (404, "not_found")


def test_snapshot_ref_failures(api):
    ref = api.snapshot_ref("rep-north", "north-1")
    bad = api.get(
        "rep-north", "/v1/providers/1042/recommendation-detail", params={"snapshot_ref": ref + "x"}
    )
    assert code(bad) == (400, "invalid_request")
    # a verified ref whose territory the actor is not assigned to is 404 (op sees north-2, rep not)
    other = api.snapshot_ref("op-north", "north-2")
    r = api.get(
        "rep-north", "/v1/providers/2001/recommendation-detail", params={"snapshot_ref": other}
    )
    assert code(r) == (404, "not_found")


def test_envelope_validation_and_request_id_propagation(api):
    r = api.post(
        "rep-north",
        "/v1/providers/1042/decision-preview",
        json={"territory_id": "north-1", "x": 1},
        headers={
            "X-Request-ID": "req-12345678",
            "traceparent": "00-" + "ab" * 16 + "-" + "cd" * 8 + "-01",
        },
    )
    e = r.json()["error"]
    assert code(r) == (422, "validation_error") and e["trace_id"] == "ab" * 16
    assert {tuple(f["loc"]) for f in e["details"]["fields"]} == {
        ("body", "snapshot_ref"),
        ("body", "x"),
    }
    assert r.headers["x-request-id"] == "req-12345678"
    assert r.headers["traceparent"].split("-")[1] == "ab" * 16
    junk = api.get("rep-north", "/v1/me", headers={"X-Request-ID": "no"})
    assert (
        junk.headers["x-request-id"] not in ("no", "") and len(junk.headers["x-request-id"]) == 36
    )
    assert code(api.get(None, "/nope")) == (404, "route_not_found")


def test_oversized_body_is_413(api):
    r = api.post("rep-north", "/v1/providers/1042/decision-preview", content=b"x" * 20000)
    assert code(r) == (413, "payload_too_large")


def test_health_probes_need_no_auth(api):
    assert api.get(None, "/healthz").json() == {"status": "ok", "degraded": []}
    assert api.get(None, "/readyz").status_code == 200


def test_demo_controls_exist_only_when_enabled(make_api):
    off = make_api(demo_controls=False)
    for path in ("/_demo/seed", "/_demo/reset", "/_demo/clock"):
        assert code(off.post(None, path, json={})) == (404, "route_not_found")
    r = off.get("rep-north", LIST, headers={"X-Eval-Time": "2026-01-06T10:15:00Z"})
    assert code(r) == (400, "invalid_request")


def test_demo_seed_is_idempotent_and_reset_restores_the_golden_state(api):
    assert api.post(None, "/_demo/seed").json() == {"seeded": False}
    api.sql("t-north", "UPDATE memberships SET revoked_at = now()")
    assert api.post(None, "/_demo/reset").json() == {"seeded": True}
    assert api.get("rep-north", LIST).status_code == 200
