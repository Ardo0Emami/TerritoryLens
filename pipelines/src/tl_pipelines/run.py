# ruff: noqa: E501 - SQL text
"""Orchestration: export -> manifest validation -> two engines -> parity -> stage -> validate -> publish."""

import json
import os
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text
from tl_platform.adapters.objectstore import put_once
from tl_platform.db import tenant_tx
from tl_platform.ports import ObjectExists, ObjectStorePort, WarehousePort

from tl_pipelines import publish as pub
from tl_pipelines.audit import run_datafusion
from tl_pipelines.common import iso, parse, prefix_of, sha256
from tl_pipelines.export import export_run
from tl_pipelines.features import rank_population, run_duckdb
from tl_pipelines.manifest import ManifestRejected, manifest_key, validate
from tl_pipelines.parity import compare, report_digest


class ParityFailed(Exception):
    def __init__(self, report: dict[str, Any]) -> None:
        super().__init__(f"parity {report['status']}: {report['mismatch_count']} mismatches")
        self.report = report


@dataclass
class RunResult:
    run_id: str
    manifest_digest: str
    snapshots: dict[str, str]
    parity: dict[str, Any]
    published: dict[str, str] = field(default_factory=dict)


def uuid7(now: datetime) -> str:
    """UUIDv7 minted from the explicit `now` (no clock read)."""
    ms = int(now.timestamp() * 1000)
    n = (
        (ms << 80)
        | (0x7 << 76)
        | (secrets.randbits(12) << 64)
        | (0b10 << 62)
        | secrets.randbits(62)
    )
    h = f"{n:032x}"
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def load_scope(
    engine: Engine, tenant: str, brand: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Population rows (provider, territory, plan, restrictions) and manifest parameters from the
    operational database (read-only, as the worker role)."""
    with tenant_tx(engine, tenant) as c:
        pop = [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT pt.provider_id, t.brand_id, pt.territory_id, p.specialty, pa.plan_id, "
                    "pa.target_contacts, pa.valid_from AS plan_valid_from, pa.valid_to AS plan_valid_to, "
                    "CAST(coalesce(ps.restrictions, '[]'::jsonb) AS text) AS restrictions "
                    "FROM provider_territories pt "
                    "JOIN territories t ON t.tenant_id = pt.tenant_id AND t.territory_id = pt.territory_id "
                    "JOIN providers p ON p.tenant_id = pt.tenant_id AND p.provider_id = pt.provider_id "
                    "LEFT JOIN LATERAL (SELECT plan_id, target_contacts, valid_from, valid_to FROM plan_assignments a "
                    "  WHERE a.tenant_id = pt.tenant_id AND a.brand_id = t.brand_id AND a.provider_id = pt.provider_id "
                    "  AND a.territory_id = pt.territory_id ORDER BY valid_from DESC LIMIT 1) pa ON true "
                    "LEFT JOIN provider_state ps ON ps.tenant_id = pt.tenant_id AND ps.brand_id = t.brand_id "
                    "  AND ps.provider_id = pt.provider_id "
                    "WHERE pt.tenant_id = :t AND t.brand_id = :b ORDER BY pt.territory_id, pt.provider_id"
                ),
                {"t": tenant, "b": brand},
            ).mappings()
        ]
        pol = c.execute(
            text(
                "SELECT v.policy_version, v.rules FROM policy_pointer p JOIN policy_versions v "
                "ON v.tenant_id = p.tenant_id AND v.brand_id = p.brand_id AND v.policy_version = p.policy_version "
                "WHERE p.tenant_id = :t AND p.brand_id = :b"
            ),
            {"t": tenant, "b": brand},
        ).one()
        feed = c.execute(
            text(
                "SELECT completeness, last_validated_sync_at FROM feed_checkpoints WHERE tenant_id = :t AND brand_id = :b AND feed_id = 'crm_events'"
            ),
            {"t": tenant, "b": brand},
        ).first()
    params = {
        "window_days": 14,
        "qualifying_event_types": ["digital_touch"],
        "policy_version": pol[0],
        "brand_id": brand,
        "policy_rules": pol[1],
        "feed_completeness": feed[0] if feed else "unknown",
        "last_validated_sync_at": iso(feed[1]) if feed and feed[1] else None,
    }
    return pop, params


def _evidence(store: ObjectStorePort, prefix: str, files: dict[str, bytes]) -> dict[str, str]:
    """Retained evidence under `_evidence/` (not part of the manifest); first write wins."""
    for name, data in files.items():
        try:
            put_once(store, f"{prefix}_evidence/{name}", data)
        except ObjectExists:
            pass  # resume: EXPLAIN timings differ, the first run's evidence stays
    return {n: sha256(d) for n, d in files.items()}


def run_pipeline(
    *,
    engine: Engine,
    warehouse: WarehousePort,
    store: ObjectStorePort,
    tenant_id: str,
    brand_id: str,
    as_of: datetime,
    known_through: datetime,
    now: datetime,
    adapter: str = "postgres",
    run_id: str | None = None,
    publish: bool = False,
    fault: str | None = None,
) -> RunResult:
    run_id = run_id or uuid7(now)
    prefix = prefix_of(tenant_id, run_id)
    base = pub.pointers(engine, tenant_id, brand_id)  # CAS baseline: read when the run starts
    population, params = load_scope(engine, tenant_id, brand_id)
    try:
        export_run(
            warehouse=warehouse,
            store=store,
            tenant_id=tenant_id,
            run_id=run_id,
            created_at=now,
            as_of=as_of,
            known_through=known_through,
            population=population,
            parameters=params,
            adapter=adapter,
        )
        v = validate(store, manifest_key(tenant_id, run_id), tenant_id=tenant_id, as_of=iso(as_of))
    except ManifestRejected as e:
        pub.audit_rejected(
            engine,
            tenant_id,
            None,
            {"code": e.code, "keys": e.keys, "detail": e.detail, "run_id": run_id},
        )
        raise
    m = v.manifest
    duck = run_duckdb(v, fault)
    df = run_datafusion(
        v.events,
        v.population,
        as_of=parse(m.as_of),
        known_through=parse(m.known_through),
        window_days=m.parameters.window_days,
        qualifying=m.parameters.qualifying_event_types,
    )
    report = compare(run_id, duck, df)
    evidence = _evidence(
        store,
        prefix,
        {
            "duckdb_explain_analyze.txt": duck.explain.encode(),
            "datafusion_plans.txt": df.plans.encode(),
            "row_counts.json": json.dumps(
                {
                    "events_in": v.events.num_rows,
                    "population_in": v.population.num_rows,
                    "duckdb_out": len(duck.agg),
                    "datafusion_out": len(df.agg),
                },
                sort_keys=True,
            ).encode(),
            "parity_report.json": json.dumps(report, sort_keys=True).encode(),
            "engines.json": json.dumps(
                {
                    "duckdb": _ver("duckdb"),
                    "datafusion": _ver("datafusion"),
                    "pyarrow": _ver("pyarrow"),
                }
            ).encode(),
        },
    )
    if report["status"] != "pass":
        pub.audit_rejected(
            engine,
            tenant_id,
            None,
            {"code": "PARITY", "run_id": run_id, "mismatches": report["mismatches"]},
        )
        raise ParityFailed(report)
    rows = rank_population(v, duck)
    snapshots = pub.stage(
        engine, m, rows, base, {"parity_digest": report_digest(report), "evidence": evidence}
    )
    pop: dict[str, set[int]] = {}
    for r in v.population.to_pylist():
        pop.setdefault(r["territory_id"], set()).add(r["provider_id"])
    pub.validate_staged(engine, m, snapshots, pop)
    res = RunResult(run_id, m.manifest_digest, snapshots, report)
    if publish:
        res.published = pub.publish(
            engine,
            tenant_id=tenant_id,
            brand_id=brand_id,
            snapshots=snapshots,
            expected=base,
            now=now,
            details={"parity_digest": report_digest(report)},
        )
    return res


def _ver(mod: str) -> str:
    import importlib

    return str(importlib.import_module(mod).__version__)


def parity_fault(app_env: str) -> str | None:
    """TL_PARITY_FAULT exists only when APP_ENV is demo or test."""
    return os.environ.get("TL_PARITY_FAULT") if app_env in ("demo", "test") else None
