# mypy: disable-error-code="import-untyped"
"""Manifest m1: model, writer and validator (doc 08)."""

import json
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import pyarrow as pa
import pyarrow.compute as pc
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError
from tl_platform.adapters.objectstore import put_once
from tl_platform.ports import ObjectExists, ObjectStorePort

from tl_pipelines.common import (
    EVENT_SCHEMA,
    POPULATION_SCHEMA,
    footer_rows,
    iso,
    parse,
    prefix_of,
    read_parquet,
    sha256,
)

Instant = Annotated[
    str, StringConstraints(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z$")
]
Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]+$")]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Obj(_M):
    key: str
    version_id: str | None = None  # the ObjectStorePort exposes none; S3 versioning is UNRUN
    sha256: str
    bytes: int
    rows: int


class Parameters(_M):
    window_days: int
    qualifying_event_types: list[Name]
    policy_version: Name
    brand_id: Name
    policy_rules: dict[str, int]
    feed_completeness: Literal["complete", "incomplete", "unknown"]
    last_validated_sync_at: Instant | None


class Expected(_M):
    event_rows: int
    population_rows: int
    tombstone_rows: int


class Watermarks(_M):
    events_max_known_at: Instant | None
    snowflake_query_id: str | None = None


class Manifest(_M):
    schema_version: Literal["m1"]
    tenant_id: Name
    run_id: Name
    created_at: Instant
    adapter: Literal["postgres", "snowflake"]
    encryption: Literal["local-none", "sse-kms"]
    feature_version: Literal["f1"]
    as_of: Instant
    known_through: Instant
    parameters: Parameters
    population: Obj
    objects: list[Obj]
    expected: Expected
    source_watermarks: Watermarks
    manifest_digest: str


def digest(body: dict[str, Any]) -> str:
    d = {k: v for k, v in body.items() if k != "manifest_digest"}
    return "sha256:" + sha256(json.dumps(d, sort_keys=True, separators=(",", ":")).encode())


def seal(body: dict[str, Any]) -> Manifest:
    m = Manifest.model_validate({**body, "manifest_digest": "sha256:"})
    return m.model_copy(update={"manifest_digest": digest(m.model_dump(mode="json"))})


def manifest_bytes(m: Manifest) -> bytes:
    return json.dumps(m.model_dump(mode="json"), sort_keys=True, indent=1).encode()


def manifest_key(tenant_id: str, run_id: str) -> str:
    return prefix_of(tenant_id, run_id) + "manifest.json"


class ManifestRejected(Exception):
    def __init__(self, code: str, keys: list[str], detail: str = "") -> None:
        super().__init__(f"{code}: {keys} {detail}".strip())
        self.code, self.keys, self.detail = code, keys, detail


def write_manifest(store: ObjectStorePort, m: Manifest) -> None:
    try:
        put_once(store, manifest_key(m.tenant_id, m.run_id), manifest_bytes(m))
    except ObjectExists as e:  # an accepted manifest is final
        raise ManifestRejected("TAMPERED", [str(e)], "manifest already accepted") from e


@dataclass(frozen=True)
class ValidatedRun:
    manifest: Manifest
    events: pa.Table
    population: pa.Table


_PAYLOAD = ["occurred_at", "provider_id", "event_type", "is_tombstone", "plan_ref"]


def _load(store: ObjectStorePort, o: Obj, schema: pa.Schema) -> pa.Table:
    data = store.get(o.key)
    if sha256(data) != o.sha256 or len(data) != o.bytes:
        raise ManifestRejected("TAMPERED", [o.key], "hash or size differs")
    try:
        if footer_rows(data) != o.rows:
            raise ManifestRejected("TAMPERED", [o.key], "footer row count differs")
        t = read_parquet(data)
        # compatible, not identical: Snowflake unloads NTZ timestamps and wider ints
        return t.select(schema.names).cast(schema)
    except ManifestRejected:
        raise
    except (pa.ArrowException, KeyError) as e:
        raise ManifestRejected("MALFORMED", [o.key], f"parquet schema: {e}") from e


def validate(store: ObjectStorePort, key: str, *, tenant_id: str, as_of: str) -> ValidatedRun:
    """Check a run in doc 08 order; the first failing class raises ManifestRejected."""
    try:
        m = Manifest.model_validate_json(store.get(key))
    except KeyError as e:
        raise ManifestRejected("MISSING", [key]) from e
    except (ValidationError, ValueError) as e:
        raise ManifestRejected("MALFORMED", [key], str(e)[:300]) from e
    if m.manifest_digest != digest(m.model_dump(mode="json")):
        raise ManifestRejected("MALFORMED", [key], "digest mismatch")
    if m.encryption == "local-none" and m.adapter != "postgres":
        raise ManifestRejected("MALFORMED", [key], "local-none encryption only for postgres")

    prefix = prefix_of(m.tenant_id, m.run_id)
    declared = [m.population, *m.objects]
    bad = [k for k in [key, *(o.key for o in declared)] if not k.startswith(prefix) or ".." in k]
    if bad or key != prefix + "manifest.json":
        raise ManifestRejected("DISALLOWED_PREFIX", bad or [key])
    if m.tenant_id != tenant_id or iso(parse(m.as_of)) != iso(parse(as_of)):
        raise ManifestRejected("CROSS_SCOPE", [key], "tenant or as_of is not the requested one")

    have = set(store.list(prefix))
    if missing := [o.key for o in declared if o.key not in have]:
        raise ManifestRejected("MISSING", missing)
    names = {o.key for o in declared}
    if extra := [k for k in have if k.endswith(".parquet") and k not in names]:
        raise ManifestRejected("UNEXPECTED", sorted(extra))

    pop = _load(store, m.population, POPULATION_SCHEMA)
    parts = [_load(store, o, EVENT_SCHEMA) for o in m.objects]
    events = pa.concat_tables(parts) if parts else EVENT_SCHEMA.empty_table()
    tomb = pc.sum(pc.cast(events["is_tombstone"], pa.int64())).as_py() or 0
    exp = m.expected
    if (events.num_rows, pop.num_rows, tomb) != (
        exp.event_rows,
        exp.population_rows,
        exp.tombstone_rows,
    ) or (m.population.rows != exp.population_rows):
        raise ManifestRejected("TAMPERED", [key], "row counts differ from `expected`")

    if (
        events["tenant_id"].null_count
        or pc.any(pc.not_equal(events["tenant_id"], m.tenant_id)).as_py()
    ):
        raise ManifestRejected("CROSS_SCOPE", [o.key for o in m.objects], "foreign tenant rows")
    if pc.any(pc.not_equal(pop["brand_id"], m.parameters.brand_id)).as_py():
        raise ManifestRejected("CROSS_SCOPE", [m.population.key], "population outside brand")
    if events.num_rows and pc.max(events["known_at"]).as_py() > parse(m.known_through):
        raise ManifestRejected("CUT_VIOLATION", [o.key for o in m.objects])

    rev = events["source_revision"]
    if (
        events["event_id"].null_count
        or rev.null_count
        or (events.num_rows and pc.min(rev).as_py() < 1)
    ):
        raise ManifestRejected(
            "INVALID_RECORD", [o.key for o in m.objects], "missing id or revision"
        )
    opt = pc.CountOptions(mode="all")
    g = events.group_by(["event_id", "source_revision"]).aggregate(
        [(c, "count_distinct", opt) for c in _PAYLOAD]
    )
    if any(pc.any(pc.greater(g[f"{c}_count_distinct"], 1)).as_py() for c in _PAYLOAD):
        raise ManifestRejected("INVALID_RECORD", [o.key for o in m.objects], "REVISION_CONFLICT")
    return ValidatedRun(m, events, pop)
