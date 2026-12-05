"""App factory: Settings + tl_platform factories. Nothing here reads the environment itself."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import FastAPI, Request
from sqlalchemy import Engine, text
from tl_platform.config import Settings
from tl_platform.db import make_engine
from tl_platform.factory import make_clock, make_identity, make_scorer

from tl_api import decisions, demo, errors, policies, routes, schemas
from tl_api.tokens import TokenKeys


def create_app(
    settings: Settings | None = None,
    *,
    engine: Engine | None = None,
    admin_engine: Engine | None = None,
) -> FastAPI:
    s = settings or Settings()
    if s.cursor_hmac_keys is None:
        raise ValueError("CURSOR_HMAC_KEYS is required")
    if engine is None:
        if s.database_url is None:
            raise ValueError("DATABASE_URL is required")
        engine = make_engine(s.database_url, pool_pre_ping=True)
    if admin_engine is None and s.migration_database_url and s.app_env != "production":
        admin_engine = make_engine(s.migration_database_url)  # demo seed/reset only
    app = FastAPI(title="TerritoryLens API", version="1", openapi_url="/openapi.json")
    st = app.state
    st.settings, st.engine, st.admin_engine = s, engine, admin_engine
    st.keys = TokenKeys(s.cursor_hmac_keys.get_secret_value())
    st.verifier, st.scorer, st.clock = make_identity(s), make_scorer(s), make_clock(s)
    st.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="scorer")
    st.controls = s.app_env in ("demo", "test") and s.demo_controls
    errors.install(app)
    app.include_router(routes.router)
    app.include_router(decisions.router)
    app.include_router(policies.router)
    if st.controls:  # the only place demo routes exist: absent (404) otherwise
        app.include_router(demo.router)

    @app.get("/healthz", operation_id="healthz", response_model=schemas.Health)
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "degraded": []}

    # shortcut: DB reachability only; migration-head and snapshot_pointer checks need a
    # cross-tenant read that RLS forbids for tl_app, add with the worker's readiness probe
    @app.get("/readyz", operation_id="readyz", response_model=schemas.Health)
    def readyz(request: Request) -> dict[str, Any]:
        with request.app.state.engine.connect() as c:
            c.execute(text("SELECT 1"))
        return {"status": "ok", "degraded": []}

    return app
