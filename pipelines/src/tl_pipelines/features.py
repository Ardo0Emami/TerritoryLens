# ruff: noqa: E501 - SQL text
"""DuckDB engine: revision resolution, per-provider aggregates, and staged ranks via tl_decision."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import duckdb
from tl_decision.evaluate import evaluate
from tl_decision.policy import validate_rules
from tl_decision.ranking import rank_rows
from tl_decision.types import (
    Completeness,
    EvaluationInput,
    EventRevision,
    FeedState,
    PlanAssignment,
    ProviderFacts,
    RankedRow,
    Restriction,
)

from tl_pipelines.common import iso, parse
from tl_pipelines.manifest import ValidatedRun


@dataclass(frozen=True)
class DuckResult:
    agg: dict[
        int, tuple[int, datetime | None]
    ]  # provider -> (eligible_event_count, latest_touch_at)
    null_group_events: int
    null_time_events: int
    resolved: list[
        tuple[Any, ...]
    ]  # event_id, revision, provider_id, occurred_at, known_at, kind, plan_ref
    explain: str


@dataclass(frozen=True)
class StagedRow:
    territory_id: str
    provider_id: int
    specialty: str | None
    score: int | None
    status: str
    reasons: list[str]
    rank: int | None
    evidence: dict[str, Any]


def _ts(t: datetime) -> str:
    return f"TIMESTAMPTZ '{iso(t)}'"


def run_duckdb(v: ValidatedRun, fault: str | None = None) -> DuckResult:
    m = v.manifest
    as_of, cut = parse(m.as_of), parse(m.known_through)
    start = as_of - timedelta(days=m.parameters.window_days)
    qual = ", ".join(f"'{t}'" for t in m.parameters.qualifying_event_types)  # Name-validated
    # TL_PARITY_FAULT=drop_tombstone (demo/test only) makes this engine keep tombstones
    tomb = "" if fault == "drop_tombstone" else "AND NOT is_tombstone"
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.register("events_raw", v.events)
    con.register("population", v.population)
    con.execute(
        f"""CREATE TABLE resolved AS
        SELECT event_id, source_revision, provider_id, occurred_at, event_type, plan_ref,
               min(known_at) AS known_at
        FROM (SELECT e.*, max(source_revision) OVER (PARTITION BY tenant_id, event_id) AS top_rev
              FROM events_raw e WHERE known_at <= {_ts(cut)})
        WHERE source_revision = top_rev {tomb}
        GROUP BY ALL"""
    )
    con.execute(
        f"""CREATE TABLE windowed AS SELECT * FROM resolved
        WHERE provider_id IS NOT NULL AND occurred_at >= {_ts(start)} AND occurred_at < {_ts(as_of)}"""
    )
    agg_sql = f"""SELECT p.provider_id, count(w.event_id) AS eligible_event_count,
        max(w.occurred_at) FILTER (WHERE w.event_type IN ({qual})) AS latest_touch_at
        FROM (SELECT DISTINCT provider_id FROM population) p
        LEFT JOIN windowed w USING (provider_id) GROUP BY p.provider_id"""
    agg = {int(r[0]): (int(r[1]), r[2]) for r in con.execute(agg_sql).fetchall()}
    groups, times = con.execute(
        "SELECT count(*) FILTER (WHERE provider_id IS NULL), "
        "count(*) FILTER (WHERE occurred_at IS NULL) FROM resolved"
    ).fetchone() or (0, 0)
    explain = "\n".join(str(r[1]) for r in con.execute(f"EXPLAIN ANALYZE {agg_sql}").fetchall())
    resolved = con.execute(
        "SELECT event_id, source_revision, provider_id, occurred_at, known_at, event_type, plan_ref "
        "FROM resolved WHERE provider_id IS NOT NULL AND occurred_at IS NOT NULL "
        "ORDER BY event_id, source_revision"
    ).fetchall()
    con.close()
    return DuckResult(agg, int(groups), int(times), resolved, explain)


def rank_population(v: ValidatedRun, duck: DuckResult) -> list[StagedRow]:
    """Evaluate every population row with tl_decision (readiness at as_of), rank per territory."""
    m = v.manifest
    as_of, cut = parse(m.as_of), parse(m.known_through)
    p = m.parameters
    policy = validate_rules(p.policy_rules)
    sync = parse(p.last_validated_sync_at) if p.last_validated_sync_at else None
    feed = FeedState(Completeness(p.feed_completeness), sync if sync and sync <= cut else None)
    revs: dict[int, list[EventRevision]] = {}
    for eid, rev, prov, occ, known, kind, plan_ref in duck.resolved:
        revs.setdefault(prov, []).append(
            EventRevision(eid, rev, prov, kind, 1, occ, known, False, plan_ref)
        )
    window = (iso(as_of - timedelta(days=p.window_days)), iso(as_of))
    by_terr: dict[str, list[tuple[Any, Any]]] = {}
    for r in v.population.to_pylist():
        plan = (
            PlanAssignment(
                r["plan_id"], r["target_contacts"], r["plan_valid_from"], r["plan_valid_to"]
            )
            if r["plan_id"]
            else None
        )
        restr = tuple(
            Restriction(
                x["id"], parse(x["starts_at"]), parse(x["ends_at"]) if x["ends_at"] else None
            )
            for x in json.loads(r["restrictions"])
        )
        facts = ProviderFacts(
            r["provider_id"], tuple(revs.get(r["provider_id"], ())), restr, plan, feed
        )
        ev = evaluate(EvaluationInput(m.tenant_id, p.brand_id, facts, as_of, cut, as_of, policy))
        by_terr.setdefault(r["territory_id"], []).append((r, ev))
    out: list[StagedRow] = []
    for terr in sorted(by_terr):
        pairs = {r["provider_id"]: (r, e) for r, e in by_terr[terr]}
        ranked = rank_rows(
            RankedRow(i, e.readiness.status, e.breakdown.index if e.breakdown else None)
            for i, (_, e) in pairs.items()
        )
        for rr in ranked:
            r, e = pairs[rr.provider_id]
            evidence = {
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
                    "window_start": window[0],
                    "window_end": window[1],
                    "complete": feed.completeness == Completeness.complete,
                },
            }
            out.append(
                StagedRow(
                    terr,
                    rr.provider_id,
                    r["specialty"],
                    rr.index,
                    rr.status.value,
                    [c.value for c in e.readiness.reason_codes],
                    rr.rank,
                    evidence,
                )
            )
    return out
