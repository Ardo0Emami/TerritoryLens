"""SQLAlchemy Core engine factory and the tenant transaction helper (doc 02 section 5)."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DisconnectionError


def make_engine(url: str | URL, **kwargs: object) -> Engine:
    """Engine whose pooled connections are checked to carry no tenant context."""
    engine = create_engine(url, **kwargs)  # type: ignore[arg-type]

    @event.listens_for(engine, "checkout")
    def _assert_no_tenant(dbapi_conn, record, proxy):  # type: ignore[no-untyped-def]
        row = dbapi_conn.execute("SELECT current_setting('app.tenant_id', true)").fetchone()
        dbapi_conn.rollback()
        if row[0]:  # discard the connection rather than serve a tenant-tagged one
            raise DisconnectionError("pooled connection carries a tenant context")

    return engine


@contextmanager
def tenant_tx(engine: Engine, tenant_id: str) -> Iterator[Connection]:
    """One transaction with app.tenant_id set (transaction-local); commits or rolls back."""
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})
        yield conn
