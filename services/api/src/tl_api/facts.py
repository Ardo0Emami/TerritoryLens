"""Test helper: builds and publishes a snapshot with the decision core (the demo seed goes
through the analytics pipeline instead)."""

import json
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Connection, text
from tl_decision.ranking import rank_rows
from tl_decision.types import Completeness, RankedRow
from tl_platform.facts import evaluate_at, iso, load_context, load_facts, parse, utc  # noqa: F401


def publish_snapshot(
    conn: Connection, tenant: str, brand: str, territory: str, as_of: datetime
) -> str:
    """Evaluate every provider of the territory at `as_of`, rank, and publish as the next
    generation (immutable rows, then the pointer). Returns the snapshot id."""
    ctx = load_context(conn, tenant, brand)
    ids = [
        r[0]
        for r in conn.execute(
            text(
                "SELECT provider_id FROM provider_territories "
                "WHERE tenant_id = :t AND territory_id = :r ORDER BY provider_id"
            ),
            {"t": tenant, "r": territory},
        )
    ]
    facts = load_facts(conn, tenant, ctx, territory, ids, as_of)
    evals = {i: evaluate_at(tenant, ctx, facts[i], as_of, as_of) for i in ids}
    ranked = rank_rows(
        [
            RankedRow(i, e.readiness.status, e.breakdown.index if e.breakdown else None)
            for i, e in evals.items()
        ]
    )
    gen = conn.execute(
        text(
            "SELECT coalesce(max(generation), 0) + 1 FROM snapshots "
            "WHERE tenant_id = :t AND brand_id = :b AND territory_id = :r"
        ),
        {"t": tenant, "b": brand, "r": territory},
    ).scalar_one()
    sid = str(uuid.uuid4())
    by_status: dict[str, int] = defaultdict(int)
    for r in ranked:
        if r.rank is None:
            by_status[r.status.value] += 1
    conn.execute(
        text(
            "INSERT INTO snapshots (tenant_id, snapshot_id, brand_id, territory_id, source_cut, "
            "as_of, status, manifest_digest, feature_version, decision_version, policy_version, "
            "model_version, generation, coverage) VALUES (:t, :s, :b, :r, :a, :a, 'published', "
            "'sha256:local-seed', 'f1', 'd1', :pv, 'baseline-1', :g, CAST(:cov AS jsonb))"
        ),
        {
            "t": tenant,
            "s": sid,
            "b": brand,
            "r": territory,
            "a": as_of,
            "pv": ctx.policy_version,
            "g": gen,
            "cov": json.dumps(
                {
                    "population": len(ids),
                    "ranked": sum(r.rank is not None for r in ranked),
                    "unranked_by_status": by_status,
                }
            ),
        },
    )
    spec = {
        r[0]: r[1]
        for r in conn.execute(
            text("SELECT provider_id, specialty FROM providers WHERE tenant_id = :t"), {"t": tenant}
        )
    }
    for r in ranked:
        e = evals[r.provider_id]
        evidence: dict[str, Any] = {
            "features": {
                "interest": e.features.interest_bp,
                "follow_up_due": e.features.follow_up_due_bp,
                "coverage_gap": e.features.coverage_gap_bp,
            },
            "contributions": [
                {
                    "feature": c.feature,
                    "feature_bp": c.value_bp,
                    "weight_bp": c.weight_bp,
                    "weighted": c.micro,
                }
                for c in (e.breakdown.contributions if e.breakdown else ())
            ],
            "refs": [
                {
                    "id": x.event_id,
                    "kind": x.kind,
                    "occurred_at": iso(x.occurred_at),
                    "known_at": iso(x.known_at),
                }
                for x in e.readiness.evidence_refs
            ],
            "coverage": {
                "window_start": iso(as_of - timedelta(days=14)),
                "window_end": iso(as_of),
                "complete": ctx.completeness == Completeness.complete,
            },
        }
        conn.execute(
            text(
                "INSERT INTO snapshot_rows (tenant_id, snapshot_id, provider_id, territory_id, "
                "specialty, score, status, reasons, rank, evidence) VALUES (:t, :s, :p, :r, :sp, "
                ":sc, :st, CAST(:re AS jsonb), :rk, CAST(:ev AS jsonb))"
            ),
            {
                "t": tenant,
                "s": sid,
                "p": r.provider_id,
                "r": territory,
                "sp": spec[r.provider_id],
                "sc": r.index,
                "st": r.status.value,
                "rk": r.rank,
                "ev": json.dumps(evidence),
                "re": json.dumps([c.value for c in e.readiness.reason_codes]),
            },
        )
    conn.execute(
        text(
            "INSERT INTO snapshot_pointer (tenant_id, brand_id, territory_id, snapshot_id, "
            "generation, source_cut, manifest_digest, updated_at) VALUES (:t, :b, :r, :s, :g, :a, "
            "'sha256:local-seed', :a) ON CONFLICT (tenant_id, brand_id, territory_id) DO UPDATE "
            "SET snapshot_id = :s, generation = :g, source_cut = :a, updated_at = :a"
        ),
        {"t": tenant, "b": brand, "r": territory, "s": sid, "g": gen, "a": as_of},
    )
    return sid
