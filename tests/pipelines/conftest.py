# ruff: noqa: E501
"""Pipeline fixtures: a fake WarehousePort over the parity fixture, an fs object store, and a
helper that exports a run and validates it (no database needed except the *_db fixtures)."""

import io
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml
from tl_pipelines.common import iso, parse
from tl_pipelines.export import export_run
from tl_pipelines.manifest import manifest_key, validate
from tl_platform.adapters.objectstore import FsObjectStore, put_once
from tl_platform.adapters.warehouse import event_schema

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "analytics_parity.yaml"
RULES = {"schema_version": 1, "cooldown_hours": 48, "freshness_max_age_minutes": 1440}


class FakeWarehouse:
    """Unloads its rows like a real adapter (known_at filter). `filtered=False` models an
    export defect that leaks rows past the cut."""

    def __init__(self, rows: list[dict[str, Any]], filtered: bool = True) -> None:
        self.rows, self.filtered = rows, filtered

    def export_events(
        self, tenant_id: str, known_through: datetime, prefix: str, store: Any
    ) -> None:
        rows = [r for r in self.rows if not self.filtered or r["known_at"] <= known_through]
        if self.filtered:
            rows = [r for r in rows if r["tenant_id"] == tenant_id]
        schema = event_schema()
        t = pa.Table.from_pylist(rows, schema=schema)
        buf = io.BytesIO()
        pq.write_table(t, buf)
        put_once(store, f"{prefix}events/part-0000.parquet", buf.getvalue())


def event_rows(doc: dict[str, Any], tenant: str) -> list[dict[str, Any]]:
    def ts(s: str | None) -> datetime | None:
        return None if s is None else parse(s)

    return [
        {
            "tenant_id": tenant,
            "event_id": e["id"],
            "source_revision": e["rev"],
            "known_at": ts(e["known_at"]),
            "occurred_at": ts(e["occurred_at"]),
            "provider_id": e["provider"],
            "event_type": e["type"],
            "is_tombstone": e.get("tombstone", False),
            "plan_ref": None,
        }
        for e in doc["events"]
    ]


@pytest.fixture
def parity_doc() -> dict[str, Any]:
    return yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def rows(parity_doc: dict[str, Any]):  # type: ignore[no-untyped-def]
    return lambda tenant: event_rows(parity_doc, tenant)


@pytest.fixture
def store(tmp_path: Path) -> FsObjectStore:
    return FsObjectStore(str(tmp_path / "store"))


@pytest.fixture
def run_export(parity_doc: dict[str, Any], store: FsObjectStore):  # type: ignore[no-untyped-def]
    """run_export(rows=None, known_through=None, run_id='run-1', filtered=True) -> SimpleNamespace"""

    def go(
        rows: list[dict[str, Any]] | None = None,
        known_through: str | None = None,
        run_id: str = "run-1",
        filtered: bool = True,
    ) -> SimpleNamespace:
        d = parity_doc
        wh = FakeWarehouse(rows if rows is not None else event_rows(d, d["tenant"]), filtered)
        pop = [
            {
                "provider_id": p,
                "brand_id": d["brand"],
                "territory_id": d["territory"],
                "specialty": None,
                "plan_id": None,
                "target_contacts": None,
                "plan_valid_from": None,
                "plan_valid_to": None,
                "restrictions": "[]",
            }
            for p in d["population"]
        ]
        params = {
            "window_days": 14,
            "qualifying_event_types": d["qualifying"],
            "policy_version": "v4",
            "brand_id": d["brand"],
            "policy_rules": RULES,
            "feed_completeness": "complete",
            "last_validated_sync_at": "2026-01-05T11:30:00Z",
        }
        as_of = parse(d["as_of"])
        m = export_run(
            warehouse=wh,
            store=store,
            tenant_id=d["tenant"],
            run_id=run_id,
            created_at=datetime(2026, 1, 5, 12, 30, tzinfo=UTC),
            as_of=as_of,
            known_through=parse(known_through or d["known_through"]),
            population=pop,
            parameters=params,
            adapter="postgres",
        )
        key = manifest_key(d["tenant"], run_id)
        return SimpleNamespace(
            manifest=m,
            key=key,
            as_of=iso(as_of),
            tenant=d["tenant"],
            store=store,
            validate=lambda: validate(store, key, tenant_id=d["tenant"], as_of=iso(as_of)),
        )

    return go


MON = "2026-01-05T12:00:00Z"
LATER = "2026-01-05T18:00:00Z"  # same day: the Monday feed sync (11:30) is still fresh
NEW_EVENTS = [  # three inbound for 1120 move it from rank 6 to rank 2 at LATER
    {
        "tenant_id": "t-north",
        "event_id": f"e-1120-n{i}",
        "revision": 1,
        "payload": {
            "provider_id": 1120,
            "event_type": "inbound_response",
            "is_tombstone": False,
            "occurred_at": f"2026-01-05T{12 + i}:00:00Z",
            "known_at": f"2026-01-05T{12 + i}:05:00Z",
            "plan_ref": None,
        },
    }
    for i in (1, 2, 3)
]


@pytest.fixture
def seeded(pg, tmp_path):  # type: ignore[no-untyped-def]
    """The golden scenario seeded THROUGH the pipeline, plus a worker-role release helper."""
    from tl_api.seed import seed
    from tl_pipelines.run import run_pipeline
    from tl_platform.adapters.warehouse import PostgresWarehouse
    from tl_platform.db import make_engine

    admin = make_engine(pg.url("migrator", pg.main))
    store = FsObjectStore(str(tmp_path / "objects"))
    seed(admin, reset=True, store=store)
    worker = make_engine(pg.url("worker", pg.main))
    wh = PostgresWarehouse("", engine=worker)

    def release(as_of: str = LATER, publish: bool = True, run_id: str | None = None, fault=None):  # type: ignore[no-untyped-def]
        t = parse(as_of)
        return run_pipeline(
            engine=worker,
            warehouse=wh,
            store=store,
            tenant_id="t-north",
            brand_id="br-north",
            as_of=t,
            known_through=t,
            now=t,
            publish=publish,
            run_id=run_id,
            fault=fault,
        )

    def pointer(territory: str = "north-1"):  # type: ignore[no-untyped-def]
        return sql(
            "SELECT generation, snapshot_id::text, source_cut, manifest_digest FROM snapshot_pointer "
            "WHERE territory_id = :r",
            r=territory,
        )[0]

    def sql(q: str, **p: Any):  # type: ignore[no-untyped-def]
        from sqlalchemy import text
        from tl_platform.db import tenant_tx

        with tenant_tx(admin, "t-north") as c:
            return c.execute(text(q), p).all()

    def ranks(snapshot_id: str):  # type: ignore[no-untyped-def]
        rows = sql(
            "SELECT provider_id, rank, score FROM snapshot_rows WHERE snapshot_id = CAST(:s AS uuid)",
            s=snapshot_id,
        )
        return {r[0]: (r[1], r[2]) for r in rows}

    wh.upsert_events(NEW_EVENTS)
    ns = SimpleNamespace(
        admin=admin,
        worker=worker,
        store=store,
        release=release,
        pointer=pointer,
        sql=sql,
        ranks=ranks,
        wh=wh,
    )
    yield ns
    admin.dispose()
    worker.dispose()
