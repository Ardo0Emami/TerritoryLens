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


# ---- import worker (C2): real PostgreSQL + the crm_mock app in process ----

from datetime import UTC, datetime, timedelta  # noqa: E402

import httpx  # noqa: E402
from tl_crm_mock.app import create_app as create_crm  # noqa: E402
from tl_platform.adapters.crm import CrmHttpClient  # noqa: E402
from tl_platform.adapters.objectstore import FsObjectStore  # noqa: E402
from tl_platform.adapters.queue import MemoryQueue  # noqa: E402
from tl_platform.adapters.warehouse import PostgresWarehouse  # noqa: E402
from tl_worker.importer import ImportDeps  # noqa: E402

CTL = {"X-Control-Token": "ctl"}
NORTH_PROVIDERS = (1008, 1015, 1051, 1063, 1077, 1090, 1099, 1120, 2001, 2002)


class _CrmTransport(httpx.BaseTransport):
    def __init__(self, tc: TestClient) -> None:
        self.tc = tc

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        r = self.tc.request(
            request.method, str(request.url), headers=request.headers, content=request.read()
        )
        return httpx.Response(r.status_code, headers=r.headers, content=r.content)


class ImportRig:
    """Worker dependencies wired to a tenant-seeded database and the in-process CRM."""

    def __init__(self, engines: Any, tmp: Any, queue: Any = None) -> None:
        self.engines, self.t = (
            engines,
            datetime.now(UTC) + timedelta(hours=1),
        )  # after the DB-clock outbox defaults
        self.crm_app = TestClient(
            create_crm(app_env="test", controls=True, control_token="ctl", client_secret="s")
        )
        tokens: dict[str, str] = {}

        def token(tenant: str, refresh: bool) -> str:
            if refresh or tenant not in tokens:
                body = {"client_id": tenant, "client_secret": "s"}
                tokens[tenant] = self.crm_app.post("/oauth/token", json=body).json()["access_token"]
            return tokens[tenant]

        crm = CrmHttpClient(
            "http://testserver", token, transport=_CrmTransport(self.crm_app), sleep=lambda s: None
        )
        self.deps = ImportDeps(
            engines.worker,
            crm,
            FsObjectStore(str(tmp)),
            queue or MemoryQueue(),
            lambda: self.t,
            page_limit=10,
        )
        self.warehouse = PostgresWarehouse("unused", engine=engines.worker)
        with tenant_tx(engines.migrator, "t-north") as c:
            for p in NORTH_PROVIDERS:
                c.execute(
                    text(
                        "INSERT INTO providers (tenant_id, provider_id, display_name) "
                        "VALUES ('t-north', :p, 'x')"
                    ),
                    {"p": p},
                )

    def faults(self, rules: list[dict[str, Any]]) -> None:
        self.crm_app.put("/_faults", json={"rules": rules}, headers=CTL).raise_for_status()

    def clear_faults(self) -> None:
        self.crm_app.delete("/_faults", headers=CTL)

    def advance(self, seconds: int) -> None:
        self.t += timedelta(seconds=seconds)

    def sql(self, sql: str, tenant: str = "t-north", **p: Any) -> list[Any]:
        """Owner-role statement inside the tenant context (setup and assertions)."""
        with tenant_tx(self.engines.migrator, tenant) as c:
            r = c.execute(text(sql), p)
            return list(r.all()) if r.returns_rows else []

    def one(self, sql: str, **p: Any) -> Any:
        return self.sql(sql, **p)[0][0]


@pytest.fixture
def rig(engines, tmp_path):
    return ImportRig(engines, tmp_path)
