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

    def __init__(
        self, engines: Any, tmp: Any, queue: Any = None, seed_providers: bool = True
    ) -> None:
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
        if seed_providers:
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


@pytest.fixture
def seeded_rig(make_api, pg, tmp_path):
    """The import worker wired to the demo-seeded database (not the bare `engines` fixture)."""
    from types import SimpleNamespace

    worker = make_engine(pg.url("worker", pg.main))
    yield ImportRig(
        SimpleNamespace(worker=worker, migrator=make_api().admin), tmp_path, seed_providers=False
    )
    worker.dispose()


# ---- decisions and outbox delivery (C3): seeded API + in-process CRM + dispatcher deps ----

import threading  # noqa: E402

from tl_worker.outbox import Dispatcher, run_once  # noqa: E402


class _TimeoutAfterCommit(_CrmTransport):
    """The mock's `timeout_after_commit` answers 504 after storing the note; a real client would
    have given up first, so surface it as the read timeout it stands for."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        r = super().handle_request(request)
        if r.status_code == 504 and b"timeout_after_commit" in r.content:
            raise httpx.ReadTimeout("injected", request=request)
        return r


class Flow:
    """Seeded golden data, the API (demo clock), the crm_mock app and dispatcher deps."""

    FRI_10 = "2026-01-09T10:00:00Z"
    FRI_1005 = "2026-01-09T10:05:00Z"

    def __init__(
        self,
        make_api: Any,
        pg: Any,
        note_mode: str = "idempotent",
        retries: int = 0,
        api_over: dict[str, Any] | None = None,
    ):
        self.api = make_api(**(api_over or {}))
        self.worker = make_engine(pg.url("worker", pg.main))
        self.t = datetime.now(UTC) + timedelta(hours=1)  # scheduling clock, after DB defaults
        self.crm_app = TestClient(
            create_crm(
                app_env="test",
                controls=True,
                control_token="ctl",
                client_secret="s",
                note_mode=note_mode,
            )
        )
        tokens: dict[str, str] = {}

        def token(tenant: str, refresh: bool) -> str:
            if refresh or tenant not in tokens:
                body = {"client_id": tenant, "client_secret": "s"}
                tokens[tenant] = self.crm_app.post("/oauth/token", json=body).json()["access_token"]
            return tokens[tenant]

        self.crm = CrmHttpClient(
            "http://testserver",
            token,
            transport=_TimeoutAfterCommit(self.crm_app),
            sleep=lambda s: None,
            idempotent=note_mode == "idempotent",
            retries=retries,
        )
        self.clock = self.api.app.state.clock

    def dispatcher(self) -> Dispatcher:
        return Dispatcher(self.worker, self.crm, lambda: self.t, self.clock.now, lambda: 1.0)

    def advance(self, seconds: int) -> None:
        self.t += timedelta(seconds=seconds)

    def set_clock(self, at: str, sync: bool = False) -> None:
        r = self.api.post(None, "/_demo/clock", json={"now": at, "sync": sync})
        assert r.status_code == 200, r.text

    def faults(self, rules: list[dict[str, Any]]) -> None:
        self.crm_app.put("/_faults", json={"rules": rules}, headers=CTL).raise_for_status()

    def remote_notes(self, tenant: str = "t-north") -> dict[str, Any]:
        r = self.crm_app.get("/_fixtures/state", headers=CTL).json()
        return r["notes"].get(tenant, {})

    def preview(self, provider: int = 1042) -> dict[str, Any]:
        return self.api.preview("rep-north", provider, "north-1").json()

    def ref(self) -> str:
        return self.api.snapshot_ref("rep-north", "north-1")

    def decide(self, key: str, preview: dict[str, Any] | None, **over: Any) -> Any:
        body = {
            "action": "prioritize",
            "provider_id": 1042,
            "territory_id": "north-1",
            "snapshot_ref": over.pop("snapshot_ref", None) or self.ref(),
            "preview_ref": preview["preview_ref"] if preview else None,
            **over,
        }
        body = {k: v for k, v in body.items() if v is not None}
        return self.api.post(
            "rep-north", "/v1/decisions", json=body, headers={"Idempotency-Key": key}
        )

    def friday_decision(self, key: str = "friday-key-0001") -> dict[str, Any]:
        """Fri 10:00 sync, 10:05 preview, prioritize 1042 (v4 timeline). Returns the 201 body."""
        self.set_clock(self.FRI_10, sync=True)
        self.set_clock(self.FRI_1005)
        r = self.decide(key, self.preview())
        assert r.status_code == 201, r.text
        return r.json()

    def sql(self, sql: str, tenant: str = "t-north", **p: Any) -> list[Any]:
        return self.api.sql(tenant, sql, **p) or []

    def one(self, sql: str, **p: Any) -> Any:
        return self.sql(sql, **p)[0][0]

    def audits(self, *actions: str) -> int:
        """Audit entries of this test's decisions and outbox rows (audit_log has no FK to
        tenants, so rows from earlier tests survive the reseed)."""
        return self.one(
            "SELECT count(*) FROM audit_log WHERE action = ANY(:a) AND subject_id IN "
            "(SELECT outbox_id::text FROM outbox UNION SELECT decision_id::text FROM decisions)",
            a=list(actions),
        )

    def counts(self) -> tuple[int, int, int]:
        """decisions, decision audit entries, crm_note outbox rows."""
        return (
            self.one("SELECT count(*) FROM decisions"),
            self.audits("decision.prioritize", "decision.defer"),
            self.one("SELECT count(*) FROM outbox WHERE operation_type = 'crm_note'"),
        )

    def drain(self, workers: int = 2) -> list[str]:
        """One dispatch round on `workers` concurrent dispatchers; returns resulting states."""
        out: list[str] = []
        lock = threading.Lock()

        def go() -> None:
            r = run_once(self.dispatcher())
            with lock:
                out.extend(r)

        ts = [threading.Thread(target=go) for _ in range(workers)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        return out

    def close(self) -> None:
        self.worker.dispose()

    def publish_v5(self, engine: Any = None) -> None:
        """Test helper: publish policy v5 (72 h cooldown); the pointer moves last, in `engine`."""
        rules = '{"schema_version": 1, "cooldown_hours": 72, "freshness_max_age_minutes": 1440}'
        self.sql(
            "INSERT INTO policy_versions (tenant_id, brand_id, policy_version, rules, checksum, "
            "published_at) VALUES ('t-north', 'br-north', 'v5', CAST(:r AS jsonb), 'sha256:v5', "
            "now())",
            r=rules,
        )
        with tenant_tx(engine or self.api.admin, "t-north") as c:
            c.execute(
                text(
                    "UPDATE policy_pointer SET policy_version = 'v5', "
                    "pointer_version = pointer_version + 1 WHERE brand_id = 'br-north'"
                )
            )

    def ready(self) -> dict[str, Any]:
        """Fri 10:00 sync, then a live preview of 1042 at 10:05."""
        self.set_clock(self.FRI_10, sync=True)
        self.set_clock(self.FRI_1005)
        return self.preview()


@pytest.fixture
def make_flow(make_api, pg):
    made: list[Flow] = []

    def build(**kw: Any) -> Flow:
        made.append(Flow(make_api, pg, **kw))
        return made[-1]

    yield build
    for f in made:
        f.close()


@pytest.fixture
def flow(make_flow) -> Flow:
    return make_flow()


@pytest.fixture
def hooks():
    """Commit-transaction pause/fault points (tl_api.testing); cleared after the test."""
    from tl_api import testing

    yield testing.HOOKS
    testing.HOOKS.clear()


# ---- policy simulation and publish (D1) ----

from tl_worker.simulator import Simulator  # noqa: E402
from tl_worker.simulator import run_once as run_simulations  # noqa: E402

THU_11 = "2026-01-08T11:00:00Z"


class Sim:
    """Operator-side helpers over a seeded API plus the simulation runner on the worker role."""

    def __init__(self, api: Api, worker: Any) -> None:
        self.api = api
        self.runner = Simulator(worker, lambda: datetime.now(UTC))

    def thursday(self) -> None:
        r = self.api.post(None, "/_demo/clock", json={"now": THU_11, "sync": True})
        assert r.status_code == 200, r.text

    def draft(
        self, cooldown: int = 72, key: str = "op-north", brand: str = "br-north"
    ) -> dict[str, Any]:
        r = self.api.post(key, f"/v1/policies/{brand}/drafts", json={"cooldown_hours": cooldown})
        assert r.status_code == 201, r.text
        return r.json()

    def submit(self, draft: dict[str, Any], key: str = "op-north", brand: str = "br-north") -> Any:
        body = {"draft_id": draft["draft_id"], "draft_version": draft["draft_version"]}
        return self.api.post(key, f"/v1/policies/{brand}/simulation", json=body)

    def run(self) -> list[str]:
        return run_simulations(self.runner)

    def view(self, result_id: str, key: str = "op-north") -> Any:
        return self.api.get(key, f"/v1/simulations/{result_id}")

    def simulate(self, draft: dict[str, Any]) -> dict[str, Any]:
        rid = self.submit(draft).json()["result_id"]
        assert self.run() == ["complete"]
        return self.view(rid).json()

    def publish(
        self, draft: dict[str, Any], prior: str = "v4", key: str = "op-north", **over: Any
    ) -> Any:
        body = {
            "draft_id": draft["draft_id"],
            "candidate_draft_version": draft["draft_version"],
            "checksum": draft["checksum"],
            "expected_prior_version": prior,
            "reason": "Longer cooldown after digital touches",
            **over,
        }
        return self.api.post(key, "/v1/policies/br-north/publish", json=body)


@pytest.fixture
def sim(api, pg):
    worker = make_engine(pg.url("worker", pg.main))
    yield Sim(api, worker)
    worker.dispose()


@pytest.fixture
def sim_on():
    """Sim helpers over a Flow's API (runner shares the flow's worker engine)."""
    return lambda flow: Sim(flow.api, flow.worker)
