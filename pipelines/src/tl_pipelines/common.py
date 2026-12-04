# mypy: disable-error-code="import-untyped"
"""Shared Arrow schemas, instants and hashing (doc 08)."""

import hashlib
import io
from datetime import UTC, datetime, timedelta

import pyarrow as pa
import pyarrow.parquet as pq
from tl_platform.adapters.warehouse import event_schema

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
TS = pa.timestamp("us", tz="UTC")
EVENT_SCHEMA = event_schema()
POPULATION_SCHEMA = pa.schema(
    [
        ("provider_id", pa.int64()),
        ("brand_id", pa.string()),
        ("territory_id", pa.string()),
        ("specialty", pa.string()),
        ("plan_id", pa.string()),
        ("target_contacts", pa.int32()),
        ("plan_valid_from", TS),
        ("plan_valid_to", TS),
        ("restrictions", pa.string()),  # JSON [{id, starts_at, ends_at}]
    ]
)


def iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(UTC)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parquet_bytes(table: pa.Table) -> bytes:
    buf = io.BytesIO()
    pq.write_table(table, buf, row_group_size=128_000)
    return buf.getvalue()


def read_parquet(data: bytes) -> pa.Table:
    return pq.read_table(pa.BufferReader(data))


def footer_rows(data: bytes) -> int:
    return int(pq.ParquetFile(pa.BufferReader(data)).metadata.num_rows)


def prefix_of(tenant_id: str, run_id: str) -> str:
    return f"tenant={tenant_id}/run={run_id}/"


def canon_us(t: datetime | None) -> int | None:
    """Canonical instant: int64 microseconds since epoch UTC, or None (doc 08)."""
    return None if t is None else (t - EPOCH) // timedelta(microseconds=1)
