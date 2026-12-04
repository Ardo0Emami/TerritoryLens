# ruff: noqa: E501 - SQL text
"""events(tenant_id, event_id, revision, payload): MERGE target of the warehouse_upsert outbox op (doc 07 §5)."""

import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, create_engine, text

from tl_platform.adapters.objectstore import put_once
from tl_platform.ports import ObjectStorePort

# warehouse.events (RLS, grants) is owned by Alembic migration 0001.

# Event payload shape (doc 08): {provider_id, event_type, occurred_at, known_at, is_tombstone, plan_ref}
EVENT_COLUMNS = (
    "tenant_id",
    "event_id",
    "source_revision",
    "known_at",
    "occurred_at",
    "provider_id",
    "event_type",
    "is_tombstone",
    "plan_ref",
)


def event_schema() -> Any:
    """Arrow schema of the exported `events/part-*.parquet` objects (doc 08 export contract)."""
    import pyarrow as pa  # shortcut: pyarrow comes via tl-pipelines; declare it here at the next lock refresh

    ts = pa.timestamp("us", tz="UTC")
    types = [pa.string(), pa.string(), pa.int32(), ts, ts, pa.int64(), pa.string(), pa.bool_()]
    return pa.schema(list(zip(EVENT_COLUMNS, [*types, pa.string()], strict=True)))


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

    def export_events(
        self, tenant_id: str, known_through: datetime, prefix: str, store: ObjectStorePort
    ) -> None:
        import io

        import pyarrow as pa
        import pyarrow.parquet as pq

        q = (
            "SELECT tenant_id, event_id, revision, (payload->>'known_at')::timestamptz, "
            "(payload->>'occurred_at')::timestamptz, (payload->>'provider_id')::bigint, "
            "payload->>'event_type', COALESCE((payload->>'is_tombstone')::boolean, false), "
            "payload->>'plan_ref' FROM warehouse.events WHERE tenant_id = :t "
            "AND (payload->>'known_at')::timestamptz <= :cut ORDER BY event_id, revision"
        )
        with self._eng().begin() as c:
            c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})
            rows = c.execute(text(q), {"t": tenant_id, "cut": known_through}).all()
        cols = list(zip(*rows, strict=True)) if rows else [()] * len(EVENT_COLUMNS)
        schema = event_schema()
        table = pa.Table.from_arrays(
            [pa.array(c, type=f.type) for c, f in zip(cols, schema, strict=True)], schema=schema
        )
        buf = io.BytesIO()
        pq.write_table(table, buf, row_group_size=128_000)
        put_once(store, f"{prefix}events/part-0000.parquet", buf.getvalue())

    def events(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._eng().begin() as c:
            c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})
            q = "SELECT tenant_id, event_id, revision, payload FROM warehouse.events WHERE tenant_id = :t ORDER BY event_id, revision"
            return [dict(r) for r in c.execute(text(q), {"t": tenant_id}).mappings()]


_IDENT = re.compile(r"^[A-Za-z0-9_.$]+$")
_PREFIX = re.compile(r"^tenant=[A-Za-z0-9_.-]+/run=[A-Za-z0-9-]+/$")


class SnowflakeWarehouse:
    """`stage` is an external stage on the artifact bucket created with a storage integration
    (no static keys, 00 Q1); the unload role of a tenant may write only under `tenant=<id>/`."""

    def __init__(
        self,
        connect: Callable[[], Any],
        stage: str | None = None,
        storage_integration: str | None = None,
        stage_url: str | None = None,
    ) -> None:
        self._connect, self._conn = connect, None
        self._stage, self._integration, self._url = stage, storage_integration, stage_url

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

    def export_events(
        self, tenant_id: str, known_through: datetime, prefix: str, store: ObjectStorePort
    ) -> None:
        if not self._stage or not _IDENT.match(self._stage):
            raise ValueError("SNOWFLAKE_STAGE required (valid identifier) for the unload")
        if not _PREFIX.match(prefix) or not prefix.startswith(f"tenant={tenant_id}/"):
            raise ValueError("unload prefix must be tenant=<id>/run=<run_id>/ of this tenant")
        if any(k.endswith(".parquet") for k in store.list(f"{prefix}events/")):
            return  # resume: an unloaded prefix is write-once, never unload twice
        cur = self._c().cursor()
        try:
            if self._integration and self._url and _IDENT.match(self._integration):
                cur.execute(
                    f"CREATE STAGE IF NOT EXISTS {self._stage} URL = %s "
                    f"STORAGE_INTEGRATION = {self._integration} FILE_FORMAT = (TYPE = PARQUET)",
                    (self._url,),
                )
            cut = known_through.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
            cur.execute(
                f"COPY INTO @{self._stage}/{prefix}events/ FROM ("
                'SELECT tenant_id AS "tenant_id", event_id AS "event_id", '
                'revision AS "source_revision", '
                'payload:known_at::TIMESTAMP_NTZ AS "known_at", '
                'payload:occurred_at::TIMESTAMP_NTZ AS "occurred_at", '
                'payload:provider_id::NUMBER AS "provider_id", '
                'payload:event_type::STRING AS "event_type", '
                'COALESCE(payload:is_tombstone::BOOLEAN, FALSE) AS "is_tombstone", '
                'payload:plan_ref::STRING AS "plan_ref" '
                "FROM warehouse.events WHERE tenant_id = %s "
                "AND payload:known_at::TIMESTAMP_NTZ <= %s::TIMESTAMP_NTZ) "
                "FILE_FORMAT = (TYPE = PARQUET) HEADER = TRUE MAX_FILE_SIZE = 134217728",
                (tenant_id, cut),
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
