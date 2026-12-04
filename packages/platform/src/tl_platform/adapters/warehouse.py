# ruff: noqa: E501 - SQL text
"""events(tenant_id, event_id, revision, payload): MERGE target of the warehouse_upsert outbox op (doc 07 §5)."""

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from sqlalchemy import Engine, create_engine, text

# warehouse.events (RLS, grants) is owned by Alembic migration 0001.


class PostgresWarehouse:
    def __init__(self, url: str, engine: Engine | None = None) -> None:
        self._url, self._engine = url, engine

    def _eng(self) -> Engine:
        if self._engine is None:  # create_engine does not connect
            self._engine = create_engine(self._url)
        return self._engine

    def upsert_events(self, rows: Sequence[Mapping[str, Any]]) -> None:
        for tenant in {r["tenant_id"] for r in rows}:  # one transaction per tenant, RLS set first
            with self._eng().begin() as c:
                c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
                c.execute(
                    text(
                        "INSERT INTO warehouse.events (tenant_id, event_id, revision, payload) "
                        "VALUES (:tenant_id, :event_id, :revision, CAST(:payload AS jsonb)) "
                        "ON CONFLICT (tenant_id, event_id, revision) DO UPDATE SET payload = EXCLUDED.payload"
                    ),
                    [
                        {
                            **{k: r[k] for k in ("tenant_id", "event_id", "revision")},
                            "payload": json.dumps(r["payload"]),
                        }
                        for r in rows
                        if r["tenant_id"] == tenant
                    ],
                )

    def events(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._eng().begin() as c:
            c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})
            q = "SELECT tenant_id, event_id, revision, payload FROM warehouse.events WHERE tenant_id = :t ORDER BY event_id, revision"
            return [dict(r) for r in c.execute(text(q), {"t": tenant_id}).mappings()]


class SnowflakeWarehouse:
    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect, self._conn = connect, None

    def _c(self) -> Any:
        if self._conn is None:  # lazy: connecting is network I/O
            self._conn = self._connect()
        return self._conn

    def upsert_events(self, rows: Sequence[Mapping[str, Any]]) -> None:
        cur = self._c().cursor()
        try:
            for r in rows:
                cur.execute(
                    "MERGE INTO warehouse.events t USING (SELECT %s AS tenant_id, %s AS event_id, %s AS revision, "
                    "PARSE_JSON(%s) AS payload) s ON t.tenant_id = s.tenant_id AND t.event_id = s.event_id "
                    "AND t.revision = s.revision WHEN MATCHED THEN UPDATE SET payload = s.payload "
                    "WHEN NOT MATCHED THEN INSERT (tenant_id, event_id, revision, payload) "
                    "VALUES (s.tenant_id, s.event_id, s.revision, s.payload)",
                    (r["tenant_id"], r["event_id"], r["revision"], json.dumps(r["payload"])),
                )
        finally:
            cur.close()

    def events(self, tenant_id: str) -> list[dict[str, Any]]:
        cur = self._c().cursor()
        try:
            cur.execute(
                "SELECT tenant_id, event_id, revision, payload FROM warehouse.events "
                "WHERE tenant_id = %s ORDER BY event_id, revision",
                (tenant_id,),
            )
            return [
                {"tenant_id": t, "event_id": e, "revision": v, "payload": json.loads(p)}
                for t, e, v, p in cur.fetchall()
            ]
        finally:
            cur.close()


def snowflake_connector(
    account: str, user: str, password: str | None, database: str | None, warehouse: str | None
) -> Callable[[], Any]:
    def connect() -> Any:
        import snowflake.connector

        return snowflake.connector.connect(
            account=account,
            user=user,
            password=password,
            database=database,
            warehouse=warehouse,
            schema="warehouse",
        )

    return connect
