# ruff: noqa: E501
"""Real-PostgreSQL fixtures: a throwaway migrated database per session (doc 12)."""

import os
import uuid
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from tl_platform.db import make_engine

ALEMBIC_INI = os.path.join(os.path.dirname(__file__), "..", "packages", "platform", "alembic.ini")


def _url(var: str, db: str):
    return make_url(os.environ[var]).set(database=db)


@pytest.fixture(scope="session")
def pg():
    """create_db(migrate=True) -> database name; .url(role, db); .main = migrated database."""
    admin = create_engine(_url("MIGRATION_DATABASE_URL", "postgres"), isolation_level="AUTOCOMMIT")
    created: list[str] = []

    def create_db(migrate: bool = True) -> str:
        name = f"tl_test_{uuid.uuid4().hex[:8]}"
        with admin.connect() as c:
            c.execute(text(f"CREATE DATABASE {name}"))
        created.append(name)
        if migrate:
            upgrade(name)
        return name

    def upgrade(name: str) -> None:
        cfg = Config(ALEMBIC_INI)
        cfg.attributes["url"] = _url("MIGRATION_DATABASE_URL", name)
        command.upgrade(cfg, "head")

    var = {
        "migrator": "MIGRATION_DATABASE_URL",
        "app": "DATABASE_URL",
        "worker": "WORKER_DATABASE_URL",
    }
    ns = SimpleNamespace(
        create_db=create_db,
        upgrade=upgrade,
        url=lambda role, db: _url(var[role], db),
        main=create_db(),
    )
    yield ns
    with admin.connect() as c:
        for name in created:
            c.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    admin.dispose()


@pytest.fixture
def engines(pg):
    """Per-test engines on the migrated db with two seeded tenants (overlapping provider 1042)."""
    migrator = create_engine(pg.url("migrator", pg.main))
    with migrator.begin() as c:
        c.execute(text("TRUNCATE tenants CASCADE"))
        c.execute(text("TRUNCATE warehouse.events"))  # the demo seed loads it
        for t, b, terr, snap in (
            ("t-north", "br-north", "north-1", "00000000-0000-0000-0000-00000000000a"),
            ("t-south", "br-south", "south-1", "00000000-0000-0000-0000-00000000000b"),
        ):
            c.execute(text("INSERT INTO tenants VALUES (:t, :t)"), {"t": t})
            c.execute(text("INSERT INTO brands VALUES (:t, :b, :b)"), {"t": t, "b": b})
            c.execute(
                text("INSERT INTO territories VALUES (:t, :r, :b, :r)"), {"t": t, "b": b, "r": terr}
            )
            c.execute(
                text(
                    "INSERT INTO providers (tenant_id, provider_id, display_name) "
                    "VALUES (:t, 1042, :t), (:t, 1043, :t)"
                ),
                {"t": t},
            )
            c.execute(
                text(
                    "INSERT INTO snapshots (tenant_id, snapshot_id, brand_id, territory_id, as_of, generation) "
                    "VALUES (:t, :s, :b, :r, now(), 1)"
                ),
                {"t": t, "b": b, "r": terr, "s": snap},
            )
            c.execute(
                text(
                    "INSERT INTO snapshot_rows (tenant_id, snapshot_id, provider_id, territory_id, "
                    "status, rank, score) VALUES (:t, :s, 1042, :r, 'eligible', 1, 73)"
                ),
                {"t": t, "r": terr, "s": snap},
            )
    app = make_engine(pg.url("app", pg.main), pool_size=1, max_overflow=0)
    worker = make_engine(pg.url("worker", pg.main))
    yield SimpleNamespace(migrator=migrator, app=app, worker=worker)
    for e in (app, worker, migrator):
        e.dispose()
