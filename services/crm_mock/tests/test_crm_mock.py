import pytest
from fastapi.testclient import TestClient
from tl_crm_mock.app import create_app

CTL = {"X-Control-Token": "ctl"}
NORTH_EVENTS = 30  # hand-counted from tests/fixtures/golden.yaml


@pytest.fixture
def c() -> TestClient:
    return TestClient(
        create_app(app_env="test", controls=True, control_token="ctl", client_secret="s")
    )


def auth(c: TestClient, tenant: str = "t-north") -> dict[str, str]:
    r = c.post("/oauth/token", json={"client_id": tenant, "client_secret": "s"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def script(c: TestClient, *rules: dict) -> None:
    assert c.put("/_faults", json={"rules": list(rules)}, headers=CTL).status_code == 200


def rule(method: str, path: str, nth: int, **action) -> dict:
    return {"match": {"method": method, "path": path, "nth": [nth]}, "action": action}


def put(c: TestClient, h: dict, ref: str = "d-1", body: dict | None = None):
    return c.put(f"/v1/notes/{ref}", json=body or {"text": "hi"}, headers=h)


def notes(c: TestClient) -> dict:
    return c.get("/_fixtures/state", headers=CTL).json()["notes"]


def test_token_needs_valid_secret_and_known_tenant(c):
    assert (
        c.post("/oauth/token", json={"client_id": "t-north", "client_secret": "x"}).status_code
        == 401
    )
    assert (
        c.post("/oauth/token", json={"client_id": "nope", "client_secret": "s"}).status_code == 401
    )
    assert c.get("/v1/events").status_code == 401


def test_token_expires(c):
    h = auth(c)
    assert c.get("/v1/events", headers=h).status_code == 200
    c.post("/_fixtures/clock", json={"advance_seconds": 301}, headers=CTL)
    assert c.get("/v1/events", headers=h).status_code == 401


def test_paging_is_complete_stable_and_bounded(c):
    h = auth(c)
    r = c.get("/v1/events?limit=1000", headers=h).json()
    assert len(r["events"]) == NORTH_EVENTS and not r["has_more"] and r["next_cursor"] is None
    seen, cur, pages = [], None, 0
    while True:
        r = c.get("/v1/events?limit=7" + (f"&cursor={cur}" if cur else ""), headers=h).json()
        seen += [e["event_id"] + str(e["revision"]) for e in r["events"]]
        pages += 1
        cur = r["next_cursor"]
        if not cur:
            break
    assert pages == 5 and len(seen) == NORTH_EVENTS and len(set(seen)) == NORTH_EVENTS
    e = {
        x["event_id"] + str(x["revision"]): x
        for x in c.get("/v1/events?limit=200", headers=h).json()["events"]
    }
    assert e["e-1120-a2"]["tombstone"] is True and e["e-1120-a1"]["tombstone"] is False
    assert e["e-1042-dt11"]["known_at"] == "2026-01-06T10:10:00Z"
    assert e["e-1042-11"]["known_at"] == "2025-12-29T09:05:00Z"  # default occurred_at + 5 min


def test_tenants_see_only_their_events(c):
    assert len(c.get("/v1/events?limit=200", headers=auth(c, "t-south")).json()["events"]) == 6


def test_cross_tenant_and_tampered_cursor_rejected(c):
    cur = c.get("/v1/events?limit=2", headers=auth(c)).json()["next_cursor"]
    south = auth(c, "t-south")
    assert c.get(f"/v1/events?cursor={cur}", headers=south).status_code == 400
    assert c.get(f"/v1/events?cursor={cur}x", headers=auth(c)).status_code == 400
    assert c.get("/v1/events?cursor=garbage", headers=auth(c)).status_code == 400


def test_repeated_external_ref_is_one_note(c):
    h = auth(c)
    a, b = put(c, h), put(c, h)
    assert (a.status_code, b.status_code) == (201, 200)
    assert a.json()["receipt_id"] == b.json()["receipt_id"]
    assert a.json()["updated_at"] == b.json()["updated_at"]
    assert len(notes(c)["t-north"]) == 1
    assert put(c, h, body={"text": "other"}).status_code == 409
    assert c.get("/v1/notes/d-1", headers=h).json()["receipt_id"] == a.json()["receipt_id"]
    assert c.get("/v1/notes/zzz", headers=h).status_code == 404
    assert (
        "t-south" not in notes(c)
        and c.get("/v1/notes/d-1", headers=auth(c, "t-south")).status_code == 404
    )


def test_fault_429_with_retry_after(c):
    script(
        c, rule("PUT", "/v1/notes/*", 1, type="status", status=429, headers={"Retry-After": "2"})
    )
    h = auth(c)
    r = put(c, h)
    assert (r.status_code, r.headers["retry-after"]) == (429, "2")
    assert notes(c) == {}
    assert put(c, h).status_code == 201


def test_fault_503_on_nth_events_call(c):
    script(c, rule("GET", "/v1/events", 2, type="status", status=503))
    h = auth(c)
    codes = [c.get("/v1/events", headers=h).status_code for _ in range(3)]
    assert codes == [200, 503, 200]


def test_fault_expire_auth_invalidates_token(c):
    script(c, rule("*", "*", 2, type="expire_auth"))
    h = auth(c)
    assert c.get("/v1/events", headers=h).status_code == 200
    assert c.get("/v1/events", headers=h).status_code == 401
    assert c.get("/v1/events", headers=h).status_code == 401  # the token is gone
    assert c.get("/v1/events", headers=auth(c)).status_code == 200


def test_fault_repeat_and_reorder_events(c):
    script(
        c,
        rule("GET", "/v1/events", 1, type="repeat_events", count=2),
        rule("GET", "/v1/events", 2, type="reorder_events"),
    )
    h = auth(c)
    ids = lambda: [e["known_seq"] for e in c.get("/v1/events?limit=3", headers=h).json()["events"]]  # noqa: E731
    assert ids() == [1, 1, 2, 2, 3, 3]
    assert ids() == [3, 2, 1]
    assert ids() == [1, 2, 3]


def test_fault_delay_then_normal_answer(c):
    script(c, rule("GET", "/v1/events", 1, type="delay", delay_ms=50))
    assert c.get("/v1/events", headers=auth(c)).status_code == 200


def test_timeout_after_commit_commits_but_caller_sees_failure(c):
    script(c, rule("PUT", "/v1/notes/*", 1, type="timeout_after_commit", hold_ms=10))
    h = auth(c)
    assert put(c, h).status_code == 504
    assert list(notes(c)["t-north"]) == ["d-1"]
    r = put(c, h)  # the retry with the same ref
    assert r.status_code == 200 and len(notes(c)["t-north"]) == 1


def test_faults_can_be_read_cleared_and_reset_wipes_notes(c):
    script(c, rule("GET", "/v1/events", 1, type="status", status=503))
    assert c.get("/_faults", headers=CTL).json()["script"]["rules"]
    c.delete("/_faults", headers=CTL)
    h = auth(c)
    assert c.get("/v1/events", headers=h).status_code == 200
    put(c, h)
    c.post("/_fixtures/reset", headers=CTL)
    assert notes(c) == {} and c.get("/_faults", headers=CTL).json()["script"] is None
    assert (
        c.put(
            "/_faults", json={"rules": [rule("*", "*", 1, type="bogus")]}, headers=CTL
        ).status_code
        == 422
    )


def test_controls_require_control_token(c):
    assert c.get("/_fixtures/state").status_code == 401
    assert c.get("/_faults", headers={"X-Control-Token": "no"}).status_code == 401


def test_controls_absent_in_production():
    p = TestClient(create_app(app_env="production", controls=False, client_secret="s"))
    for path in ("/_fixtures/state", "/_faults", "/_fixtures/reset"):
        assert p.get(path, headers=CTL).status_code == 404
    assert p.post("/_fixtures/reset", headers=CTL).status_code == 404
    with pytest.raises(RuntimeError):
        create_app(app_env="production", controls=True, control_token="ctl")


def test_controls_absent_when_flag_off_in_demo():
    d = TestClient(create_app(app_env="demo", controls=False))
    assert d.get("/_faults", headers=CTL).status_code == 404


def test_non_idempotent_post_creates_a_note_per_call():
    c = TestClient(
        create_app(
            app_env="test",
            controls=True,
            control_token="ctl",
            client_secret="s",
            note_mode="non_idempotent",
        )
    )
    h = auth(c)
    assert [c.post("/v1/notes", json={"text": "x"}, headers=h).status_code for _ in range(2)] == [
        201,
        201,
    ]
    assert len(notes(c)["t-north"]) == 2
    plain = TestClient(create_app(app_env="test", client_secret="s"))
    assert plain.post("/v1/notes", json={}, headers=auth(plain)).status_code == 404
