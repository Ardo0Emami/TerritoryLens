# mypy: disable-error-code="import-untyped"
"""Tenant/date-scoped export from WarehousePort to an immutable run prefix (doc 08)."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
from tl_platform.adapters.objectstore import put_once
from tl_platform.ports import ObjectExists, ObjectStorePort, WarehousePort

from tl_pipelines.common import (
    POPULATION_SCHEMA,
    footer_rows,
    iso,
    parquet_bytes,
    prefix_of,
    read_parquet,
    sha256,
)
from tl_pipelines.manifest import (
    Manifest,
    ManifestRejected,
    Obj,
    manifest_key,
    seal,
    write_manifest,
)


def _put(store: ObjectStorePort, key: str, data: bytes) -> None:
    try:
        put_once(store, key, data)
    except ObjectExists as e:  # same key, different bytes: never replaced
        raise ManifestRejected("TAMPERED", [key], "existing object differs") from e


def export_run(
    *,
    warehouse: WarehousePort,
    store: ObjectStorePort,
    tenant_id: str,
    run_id: str,
    created_at: datetime,
    as_of: datetime,
    known_through: datetime,
    population: Sequence[Mapping[str, Any]],
    parameters: Mapping[str, Any],
    adapter: str,
) -> Manifest:
    """Write population + events + manifest.json (last). Resumable by run_id: an existing
    manifest is final and returned as is; existing objects are kept when identical."""
    prefix = prefix_of(tenant_id, run_id)
    key = manifest_key(tenant_id, run_id)
    try:
        return Manifest.model_validate_json(store.get(key))
    except KeyError:
        pass
    pop = pa.Table.from_pylist(list(population), schema=POPULATION_SCHEMA)
    pop_key = f"{prefix}population/part-0000.parquet"
    pop_bytes = parquet_bytes(pop)
    _put(store, pop_key, pop_bytes)
    try:
        warehouse.export_events(tenant_id, known_through, prefix, store)
    except ObjectExists as e:
        raise ManifestRejected("TAMPERED", [str(e)], "existing object differs") from e
    objs, rows, tomb, max_known = [], 0, 0, None
    for k in sorted(k for k in store.list(f"{prefix}events/") if k.endswith(".parquet")):
        data = store.get(k)
        t = read_parquet(data)
        objs.append(Obj(key=k, sha256=sha256(data), bytes=len(data), rows=footer_rows(data)))
        rows += t.num_rows
        tomb += pc.sum(pc.cast(t["is_tombstone"], pa.int64())).as_py() or 0
        if t.num_rows:
            m = pc.max(t["known_at"]).as_py()
            max_known = m if max_known is None else max(max_known, m)
    manifest = seal(
        {
            "schema_version": "m1",
            "tenant_id": tenant_id,
            "run_id": run_id,
            "created_at": iso(created_at),
            "adapter": adapter,
            "encryption": "local-none" if adapter == "postgres" else "sse-kms",
            "feature_version": "f1",
            "as_of": iso(as_of),
            "known_through": iso(known_through),
            "parameters": dict(parameters),
            "population": Obj(
                key=pop_key, sha256=sha256(pop_bytes), bytes=len(pop_bytes), rows=pop.num_rows
            ).model_dump(),
            "objects": [o.model_dump() for o in objs],
            "expected": {
                "event_rows": rows,
                "population_rows": pop.num_rows,
                "tombstone_rows": tomb,
            },
            "source_watermarks": {
                "events_max_known_at": None if max_known is None else iso(max_known)
            },
        }
    )
    write_manifest(store, manifest)
    return manifest
