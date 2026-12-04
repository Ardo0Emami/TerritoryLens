"""HTTP fixtures: the real app over TestClient, connected to PostgreSQL as tl_app."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from tl_api.app import create_app
from tl_api.seed import seed
from tl_platform.config import Settings
from tl_platform.db import make_engine, tenant_tx

KEYS = "k1:test-secret"


class Api:
    def __init__(self, app: Any, admin: Any) -> None:
        self.app, self.admin, self.client = app, admin, TestClient(app)

    def call(self, method: str, key: str | None, path: str, **kw: Any) -> Any:
        headers = dict(kw.pop("headers", {}))
        if key:
            headers["X-Demo-Principal"] = key
        return self.client.request(method, path, headers=headers, **kw)

    def get(self, key: str | None, path: str, **kw: Any) -> Any:
        return self.call("GET", key, path, **kw)

    def post(self, key: str | None, path: str, **kw: Any) -> Any:
        return self.call("POST", key, path, **kw)

    def snapshot_ref(self, key: str, territory: str) -> str:
        me = self.get(key, "/v1/me").json()
        return next(t["snapshot"]["ref"] for t in me["territories"] if t["id"] == territory)

    def preview(self, key: str, provider: int, territory: str, at: str | None = None, ref=None):
        body = {"territory_id": territory, "snapshot_ref": ref or self.snapshot_ref(key, territory)}
        headers = {"X-Eval-Time": at} if at else {}
        return self.post(
            key, f"/v1/providers/{provider}/decision-preview", json=body, headers=headers
        )

    def sql(self, tenant: str, sql: str, **p: Any) -> Any:
        """Owner-role statement inside the tenant context (setup and assertions only)."""
        with tenant_tx(self.admin, tenant) as c:
            r = c.execute(text(sql), p)
            return r.all() if r.returns_rows else None


@pytest.fixture
def make_api(pg):
    engines = []
    admin = make_engine(pg.url("migrator", pg.main))
    engines.append(admin)

    def build(**over: Any) -> Api:
        seed(admin, reset=True)
        app_engine = make_engine(pg.url("app", pg.main), pool_size=2, max_overflow=0)
        engines.append(app_engine)
        cfg: dict[str, Any] = {
            "app_env": "test",
            "demo_auth": "enabled",
            "demo_controls": True,
            "cursor_hmac_keys": KEYS,
            "database_url": "postgresql+psycopg://unused",
        }
        settings = Settings(_env_file=None, **{**cfg, **over})
        return Api(create_app(settings, engine=app_engine, admin_engine=admin), admin)

    yield build
    for e in engines:
        e.dispose()


@pytest.fixture
def api(make_api) -> Api:
    return make_api()
