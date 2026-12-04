from fastapi.testclient import TestClient
from tl_api.app import create_app
from tl_api.tokens import TokenKeys
from tl_platform.config import Settings

DB = "postgresql+psycopg://x:x@localhost/x"


def test_token_roundtrip_rotation_and_tamper():
    old, new = TokenKeys("k1:aaa"), TokenKeys("k2:bbb,k1:aaa")
    tok = old.sign({"v": 1, "t": "t-north"})
    assert new.verify(tok) == {"v": 1, "t": "t-north", "kid": "k1"}  # newest signs, all verify
    assert old.verify(new.sign({"v": 1})) is None  # k2 unknown to the old key set
    body, sig = tok.split(".")
    assert old.verify(f"{body}.{sig[::-1]}") is None
    assert old.verify(f"{body[::-1]}.{sig}") is None
    assert TokenKeys("k9:zzz").verify(tok) is None


def test_production_app_has_no_demo_routes_and_ignores_the_demo_identity(monkeypatch):
    for k in ("DEMO_AUTH", "DEMO_CONTROLS", "SCORER_FAULT"):  # a copied .env sets these
        monkeypatch.delenv(k, raising=False)
    s = Settings(
        _env_file=None,
        app_env="production",
        auth_mode="oidc",
        oidc_issuers="https://idp.example",
        oidc_audience="api",
        database_url=DB,
        cursor_hmac_keys="k:x",
    )
    c = TestClient(create_app(s))
    for path in ("/_demo/seed", "/_demo/reset", "/_demo/clock"):
        r = c.post(path)
        assert (r.status_code, r.json()["error"]["code"]) == (404, "route_not_found")
    r = c.get("/v1/me", headers={"X-Demo-Principal": "rep-north"})
    assert (r.status_code, r.json()["error"]["code"]) == (401, "unauthenticated")
    assert c.get("/healthz").status_code == 200
