# ruff: noqa: E501 - SQL text
"""Stage, validate, publish (pointer CAS) and roll back snapshots (doc 08). Runs as tl_worker.
No network I/O inside any transaction; the only clock is the `now` argument."""

import json
import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError
from tl_platform.db import tenant_tx

from tl_pipelines.common import parse
from tl_pipelines.features import StagedRow
from tl_pipelines.manifest import Manifest


class StaleRelease(Exception):
    """The pointer moved (generation) or the release is older (source cut)."""


class GenerationConflict(Exception):
    """Rollback with a stale expected generation (HTTP 409 generation_conflict)."""


class ValidationFailed(Exception): ...


def audit(
    c: Connection, tenant: str, action: str, subject: str | None, details: dict[str, Any]
) -> None:
    c.execute(
        text(
            "INSERT INTO audit_log (tenant_id, actor, action, subject_type, subject_id, details) "
            "VALUES (:t, NULL, :a, 'snapshot', :s, CAST(:d AS jsonb))"
        ),
        {"t": tenant, "a": action, "s": subject, "d": json.dumps(details, default=str)},
    )


def audit_rejected(
    engine: Engine, tenant: str, subject: str | None, details: dict[str, Any]
) -> None:
    with tenant_tx(engine, tenant) as c:
        audit(c, tenant, "pipeline.run_rejected", subject, details)


def pointers(engine: Engine, tenant: str, brand: str) -> dict[str, int]:
    """Current generation per territory (0 = no pointer yet); read when a run starts."""
    with tenant_tx(engine, tenant) as c:
        got: dict[str, int] = dict(
            c.execute(
                text(
                    "SELECT territory_id, generation FROM snapshot_pointer WHERE tenant_id = :t AND brand_id = :b"
                ),
                {"t": tenant, "b": brand},
            ).all()
        )
    return {k: int(v) for k, v in got.items()}


def stage(
    engine: Engine,
    m: Manifest,
    rows: list[StagedRow],
    base: dict[str, int],
    extra: dict[str, Any],
) -> dict[str, str]:
    """Insert staged snapshots + rows, one per territory, keyed by (tenant, territory, manifest
    digest): re-staging the same manifest returns the existing snapshot ids."""
    by_terr: dict[str, list[StagedRow]] = defaultdict(list)
    for r in rows:
        by_terr[r.territory_id].append(r)
    for attempt in range(5):  # concurrent stagers may race on the generation unique key
        try:
            with tenant_tx(engine, m.tenant_id) as c:
                return _stage(c, m, by_terr, base, extra)
        except IntegrityError:
            if attempt == 4:
                raise
    raise AssertionError("unreachable")


def _stage(
    c: Connection,
    m: Manifest,
    by_terr: dict[str, list[StagedRow]],
    base: dict[str, int],
    extra: dict[str, Any],
) -> dict[str, str]:
    out: dict[str, str] = {}
    brand = m.parameters.brand_id
    for terr, rows in sorted(by_terr.items()):
        found = c.execute(
            text(
                "SELECT snapshot_id::text, status FROM snapshots WHERE tenant_id = :t AND brand_id = :b AND territory_id = :r AND manifest_digest = :d"
            ),
            {"t": m.tenant_id, "b": brand, "r": terr, "d": m.manifest_digest},
        ).first()
        if found:
            if found[1] == "failed":
                raise ValidationFailed(
                    f"snapshot {found[0]} of this manifest already failed validation"
                )
            out[terr] = found[0]
            continue
        sid = str(uuid.uuid4())
        unranked: dict[str, int] = defaultdict(int)
        for r in rows:
            if r.rank is None:
                unranked[r.status] += 1
        coverage = {
            "population": len(rows),
            "ranked": sum(r.rank is not None for r in rows),
            "unranked_by_status": unranked,
            "base_generation": base.get(terr, 0),
            **extra,
        }
        c.execute(
            text(
                "INSERT INTO snapshots (tenant_id, snapshot_id, brand_id, territory_id, source_cut, as_of, status, "
                "manifest_digest, feature_version, decision_version, policy_version, model_version, generation, coverage) "
                "SELECT :t, CAST(:s AS uuid), :b, :r, :cut, :a, 'staged', :d, 'f1', 'd1', :pv, 'baseline-1', "
                "coalesce(max(generation), 0) + 1, CAST(:cov AS jsonb) FROM snapshots "
                "WHERE tenant_id = :t AND brand_id = :b AND territory_id = :r"
            ),
            {
                "t": m.tenant_id,
                "s": sid,
                "b": brand,
                "r": terr,
                "cut": parse(m.known_through),
                "a": parse(m.as_of),
                "d": m.manifest_digest,
                "pv": m.parameters.policy_version,
                "cov": json.dumps(coverage),
            },
        )
        c.execute(
            text(
                "INSERT INTO snapshot_rows (tenant_id, snapshot_id, provider_id, territory_id, specialty, score, "
                "status, reasons, rank, evidence) VALUES (:t, :s, :p, :r, :sp, :sc, :st, CAST(:re AS jsonb), :rk, CAST(:ev AS jsonb))"
            ),
            [
                {
                    "t": m.tenant_id,
                    "s": sid,
                    "p": r.provider_id,
                    "r": terr,
                    "sp": r.specialty,
                    "sc": r.score,
                    "st": r.status,
                    "re": json.dumps(r.reasons),
                    "rk": r.rank,
                    "ev": json.dumps(r.evidence),
                }
                for r in rows
            ],
        )
        out[terr] = sid
    return out


def validate_staged(
    engine: Engine, m: Manifest, snapshots: dict[str, str], population: dict[str, set[int]]
) -> None:
    """Completeness, versions, scope and rank order recomputed from the stored rows. A failure
    marks the staged snapshot `failed`, audits it and raises; the pointer is never touched."""
    problems: dict[str, str] = {}
    with tenant_tx(engine, m.tenant_id) as c:
        for terr, sid in snapshots.items():
            snap = c.execute(
                text(
                    "SELECT status, feature_version, decision_version, model_version, policy_version, manifest_digest FROM snapshots WHERE tenant_id = :t AND snapshot_id = CAST(:s AS uuid)"
                ),
                {"t": m.tenant_id, "s": sid},
            ).one()
            if snap[0] == "published":
                continue  # already accepted earlier
            rows = c.execute(
                text(
                    "SELECT provider_id, territory_id, score, status, rank FROM snapshot_rows WHERE tenant_id = :t AND snapshot_id = CAST(:s AS uuid)"
                ),
                {"t": m.tenant_id, "s": sid},
            ).all()
            ranked = sorted(
                (r for r in rows if r.status == "eligible"), key=lambda r: (-r.score, r.provider_id)
            )
            if {r.provider_id for r in rows} != population[terr] or len(rows) != len(
                population[terr]
            ):
                problems[terr] = "row set differs from the population"
            elif any(r.territory_id != terr for r in rows):
                problems[terr] = "row outside territory scope"
            elif (
                tuple(snap[1:5]) != ("f1", "d1", "baseline-1", m.parameters.policy_version)
                or snap[5] != m.manifest_digest
            ):
                problems[terr] = "version columns differ from the manifest"
            elif [r.rank for r in ranked] != list(range(1, len(ranked) + 1)) or any(
                r.rank is not None for r in rows if r.status != "eligible"
            ):
                problems[terr] = "rank order is not score DESC, provider_id ASC dense 1..N"
    if problems:
        with tenant_tx(engine, m.tenant_id) as c:
            for terr in problems:
                c.execute(
                    text(
                        "UPDATE snapshots SET status = 'failed' WHERE tenant_id = :t AND snapshot_id = CAST(:s AS uuid) AND status = 'staged'"
                    ),
                    {"t": m.tenant_id, "s": snapshots[terr]},
                )
            audit(
                c,
                m.tenant_id,
                "pipeline.run_rejected",
                None,
                {"code": "VALIDATION", "run_id": m.run_id, "problems": problems},
            )
        raise ValidationFailed(str(problems))


def publish(
    engine: Engine,
    *,
    tenant_id: str,
    brand_id: str,
    snapshots: dict[str, str],
    expected: dict[str, int],
    now: datetime,
    details: dict[str, Any] | None = None,
) -> dict[str, str]:
    """One transaction: pointer CAS on the prior generation and source cut for every territory,
    snapshot -> published, audit. Returns territory -> 'published' | 'already_current'.
    Raises StaleRelease (audited, pointer untouched)."""
    try:
        with tenant_tx(engine, tenant_id) as c:
            return {
                terr: _publish_one(
                    c,
                    tenant_id,
                    brand_id,
                    terr,
                    snapshots[terr],
                    expected.get(terr, 0),
                    now,
                    details or {},
                )
                for terr in sorted(snapshots)
            }
    except StaleRelease as e:
        audit_rejected(
            engine,
            tenant_id,
            None,
            {"code": "STALE_RELEASE", "reason": str(e), "snapshots": snapshots},
        )
        raise


def _publish_one(
    c: Connection,
    t: str,
    b: str,
    terr: str,
    sid: str,
    expected: int,
    now: datetime,
    details: dict[str, Any],
) -> str:
    snap = c.execute(
        text(
            "SELECT status, source_cut, manifest_digest FROM snapshots WHERE tenant_id = :t AND snapshot_id = CAST(:s AS uuid)"
        ),
        {"t": t, "s": sid},
    ).one()
    cur = c.execute(
        text(
            "SELECT generation, snapshot_id::text, source_cut, manifest_digest FROM snapshot_pointer WHERE tenant_id = :t AND brand_id = :b AND territory_id = :r FOR UPDATE"
        ),
        {"t": t, "b": b, "r": terr},
    ).first()
    if cur and cur[1] == sid and cur[3] == snap[2]:
        return "already_current"
    if snap[0] != "staged":
        raise StaleRelease(f"{terr}: snapshot is {snap[0]}, not staged")
    if cur is None:
        if expected != 0:
            raise StaleRelease(f"{terr}: expected generation {expected}, no pointer")
        new = 1
        made = c.execute(
            text(
                "INSERT INTO snapshot_pointer (tenant_id, brand_id, territory_id, snapshot_id, generation, source_cut, manifest_digest, updated_at) VALUES (:t, :b, :r, CAST(:s AS uuid), 1, :cut, :d, :n) ON CONFLICT DO NOTHING"
            ),
            {"t": t, "b": b, "r": terr, "s": sid, "cut": snap[1], "d": snap[2], "n": now},
        ).rowcount
        if made == 0:
            raise StaleRelease(f"{terr}: pointer created concurrently")
    else:
        if cur[0] != expected or (cur[2] is not None and snap[1] < cur[2]):
            raise StaleRelease(
                f"{terr}: generation {cur[0]} (expected {expected}) or source cut {snap[1]} < {cur[2]}"
            )
        new = cur[0] + 1
        c.execute(
            text(
                "UPDATE snapshot_pointer SET snapshot_id = CAST(:s AS uuid), source_cut = :cut, manifest_digest = :d, generation = generation + 1, updated_at = :n WHERE tenant_id = :t AND brand_id = :b AND territory_id = :r AND generation = :g"
            ),
            {
                "t": t,
                "b": b,
                "r": terr,
                "s": sid,
                "cut": snap[1],
                "d": snap[2],
                "n": now,
                "g": expected,
            },
        )
    c.execute(
        text(
            "UPDATE snapshots SET status = 'published' WHERE tenant_id = :t AND snapshot_id = CAST(:s AS uuid)"
        ),
        {"t": t, "s": sid},
    )
    audit(
        c,
        t,
        "snapshot.publish",
        sid,
        {
            "territory_id": terr,
            "prior_generation": expected if cur else 0,
            "new_generation": new,
            "manifest_digest": snap[2],
            **details,
        },
    )
    return "published"


def rollback(
    engine: Engine,
    *,
    tenant_id: str,
    brand_id: str,
    territory_id: str,
    target_snapshot_id: str,
    expected_generation: int,
    reason: str,
    now: datetime,
) -> str:
    """Move the pointer to an earlier published snapshot of the same scope as a NEW generation
    (current + 1). Re-applying the identical rollback is a no-op ('already_current')."""
    with tenant_tx(engine, tenant_id) as c:
        cur = c.execute(
            text(
                "SELECT generation, snapshot_id::text FROM snapshot_pointer WHERE tenant_id = :t AND brand_id = :b AND territory_id = :r FOR UPDATE"
            ),
            {"t": tenant_id, "b": brand_id, "r": territory_id},
        ).first()
        if cur is None:
            raise GenerationConflict("no pointer for this scope")
        if cur[1] == target_snapshot_id and cur[0] == expected_generation + 1:
            return "already_current"
        if cur[0] != expected_generation:
            raise GenerationConflict(f"generation is {cur[0]}, expected {expected_generation}")
        tgt = c.execute(
            text(
                "SELECT source_cut, manifest_digest FROM snapshots WHERE tenant_id = :t AND brand_id = :b AND territory_id = :r AND snapshot_id = CAST(:s AS uuid) AND status = 'published'"
            ),
            {"t": tenant_id, "b": brand_id, "r": territory_id, "s": target_snapshot_id},
        ).first()
        if tgt is None:
            raise ValueError("rollback target must be a published snapshot of the same scope")
        c.execute(
            text(
                "UPDATE snapshot_pointer SET snapshot_id = CAST(:s AS uuid), source_cut = :cut, manifest_digest = :d, generation = generation + 1, updated_at = :n WHERE tenant_id = :t AND brand_id = :b AND territory_id = :r"
            ),
            {
                "t": tenant_id,
                "b": brand_id,
                "r": territory_id,
                "s": target_snapshot_id,
                "cut": tgt[0],
                "d": tgt[1],
                "n": now,
            },
        )
        audit(
            c,
            tenant_id,
            "snapshot.rollback",
            target_snapshot_id,
            {
                "territory_id": territory_id,
                "from_snapshot": cur[1],
                "to_snapshot": target_snapshot_id,
                "prior_generation": cur[0],
                "new_generation": cur[0] + 1,
                "reason": reason,
            },
        )
    return "rolled_back"
