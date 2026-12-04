"""Reads the typed facts the decision core needs, and builds snapshots with that same core."""

import json
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, text
from tl_decision.evaluate import evaluate
from tl_decision.policy import PolicyRules, validate_rules
from tl_decision.ranking import rank_rows
from tl_decision.types import (
    Completeness,
    Evaluation,
    EvaluationInput,
    EventRevision,
    FeedState,
    PlanAssignment,
    ProviderFacts,
    RankedRow,
    Restriction,
)


def utc(t: datetime | None) -> datetime | None:
    return None if t is None else t.astimezone(UTC)


def parse(s: str | None) -> datetime | None:
    return None if s is None else datetime.fromisoformat(s).astimezone(UTC)


def iso(t: datetime | None) -> str | None:
    return None if t is None else t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True, slots=True)
class Context:
    """Everything an evaluation reads besides per-provider facts (pinned by a preview)."""

    brand_id: str
    policy_version: str
    policy: PolicyRules
    feed_checkpoint_id: str | None
    completeness: Completeness
    last_sync: datetime | None


def load_context(conn: Connection, tenant: str, brand: str) -> Context:
    pol = conn.execute(
        text(
            "SELECT v.policy_version, v.rules FROM policy_pointer p JOIN policy_versions v "
            "ON v.tenant_id = p.tenant_id AND v.brand_id = p.brand_id "
            "AND v.policy_version = p.policy_version WHERE p.tenant_id = :t AND p.brand_id = :b"
        ),
        {"t": tenant, "b": brand},
    ).one()
    feed = conn.execute(
        text(
            "SELECT feed_checkpoint_id::text, completeness, last_validated_sync_at "
            "FROM feed_checkpoints WHERE tenant_id = :t AND brand_id = :b "
            "AND feed_id = 'crm_events'"
        ),
        {"t": tenant, "b": brand},
    ).first()
    rules = validate_rules(pol.rules)
    if feed is None:
        return Context(brand, pol.policy_version, rules, None, Completeness.unknown, None)
    return Context(brand, pol.policy_version, rules, feed[0], Completeness(feed[1]), utc(feed[2]))


def load_facts(
    conn: Connection, tenant: str, ctx: Context, territory: str, ids: list[int], known_cut: datetime
) -> dict[int, ProviderFacts]:
    p = {"t": tenant, "b": ctx.brand_id, "r": territory, "ids": ids}
    revs: dict[int, list[EventRevision]] = defaultdict(list)
    for r in conn.execute(
        text(
            "SELECT provider_id, source_event_id, source_revision, source_event_kind, "
            "source_schema_version, occurred_at, known_at, is_tombstone, payload->>'plan_ref' "
            "FROM event_revisions WHERE tenant_id = :t AND provider_id = ANY(:ids)"
        ),
        p,
    ):
        revs[r[0]].append(
            EventRevision(r[1], r[2], r[0], r[3], r[4], utc(r[5]), utc(r[6]), r[7], r[8])  # type: ignore[arg-type]
        )
    restr: dict[int, tuple[Restriction, ...]] = {}
    for r in conn.execute(
        text(
            "SELECT provider_id, restrictions FROM provider_state "
            "WHERE tenant_id = :t AND brand_id = :b AND provider_id = ANY(:ids)"
        ),
        p,
    ):
        restr[r[0]] = tuple(
            Restriction(x["id"], parse(x["starts_at"]), parse(x["ends_at"]))  # type: ignore[arg-type]
            for x in r[1]
        )
    plans: dict[int, PlanAssignment] = {}
    for r in conn.execute(
        text(
            "SELECT provider_id, plan_id, target_contacts, valid_from, valid_to "
            "FROM plan_assignments WHERE tenant_id = :t AND brand_id = :b "
            "AND territory_id = :r AND provider_id = ANY(:ids) "
            "ORDER BY valid_from"
        ),
        p,
    ):
        plans[r[0]] = PlanAssignment(r[1], r[2], utc(r[3]), utc(r[4]))  # type: ignore[arg-type]
    sync = ctx.last_sync if ctx.last_sync and ctx.last_sync <= known_cut else None
    feed = FeedState(ctx.completeness, sync)
    return {i: ProviderFacts(i, tuple(revs[i]), restr.get(i, ()), plans.get(i), feed) for i in ids}


def evaluate_at(
    tenant: str, ctx: Context, facts: ProviderFacts, as_of: datetime, eval_time: datetime
) -> Evaluation:
    """Features at `as_of`, readiness at `eval_time` (known_cut == eval_time), doc 00."""
    return evaluate(
        EvaluationInput(tenant, ctx.brand_id, facts, eval_time, eval_time, as_of, ctx.policy)
    )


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
    ranked = rank_rows(  # a list: rank_rows walks its input twice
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
