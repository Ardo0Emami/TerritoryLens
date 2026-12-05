"""Policy simulation runner (doc 09): claim (lease) -> compute (pure, no transaction open) ->
fenced finish (result row + state in one transaction). A worker that lost its lease cannot write."""

import hashlib
import json
import logging
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, text
from tl_decision.policy import validate_rules
from tl_decision.ranking import rank_rows
from tl_decision.rounding import round_half_up
from tl_decision.types import Completeness, RankedRow, ReadinessStatus, ReasonCode
from tl_platform.db import tenant_tx
from tl_platform.facts import Context, evaluate_at, iso, load_facts, parse

log = logging.getLogger("tl_worker.simulator")
LEASE_S = 60  # wall time per attempt
MAX_ATTEMPTS = 2


@dataclass
class Simulator:
    engine: Engine  # tl_worker role
    now: Callable[[], datetime]  # lease clock only; results never read a clock


@dataclass(frozen=True)
class Job:
    tenant: str
    sim_id: str
    token: uuid.UUID
    row: Any  # the pinned simulations row


def _tenants(sim: Simulator) -> list[str]:
    with sim.engine.begin() as c:  # `tenants` is the one cross-tenant read, as in outbox.py
        return [r[0] for r in c.execute(text("SELECT id FROM tenants ORDER BY id"))]


def claim(sim: Simulator, tenant: str) -> Job | None:
    """Lease one queued job (or one whose lease expired); expired jobs out of attempts fail."""
    now = sim.now()
    p = {"t": tenant, "n": now, "l": LEASE_S, "m": MAX_ATTEMPTS}
    with tenant_tx(sim.engine, tenant) as c:
        c.execute(
            text(
                "UPDATE simulations SET state = 'failed', error_class = 'timeout' WHERE "
                "tenant_id = :t AND state = 'running' AND leased_until < :n AND attempts >= :m"
            ),
            p,
        )
        row = c.execute(
            text(
                "UPDATE simulations s SET state = 'running', lease_token = gen_random_uuid(), "
                "leased_until = :n + make_interval(secs => :l), attempts = s.attempts + 1 "
                "FROM (SELECT simulation_id FROM simulations WHERE tenant_id = :t AND "
                "(state = 'queued' OR (state = 'running' AND leased_until < :n)) "
                "ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) q WHERE s.tenant_id = :t "
                "AND s.simulation_id = q.simulation_id RETURNING s.simulation_id::text AS sid, "
                "s.lease_token, s.brand_id, s.draft_id::text AS draft_id, s.draft_version, "
                "s.draft_rules, s.candidate_checksum, s.baseline_policy_version, "
                "s.baseline_checksum, s.eval_time, s.known_cut, s.population, s.pins"
            ),
            p,
        ).first()
    return None if row is None else Job(tenant, row.sid, row.lease_token, row)


def _summarise(rows: dict[int, Any]) -> dict[str, Any]:
    """rows: provider -> (status, reasons, index, reevaluate_at)."""
    counts = Counter(v[0] for v in rows.values())
    reasons = Counter(r for v in rows.values() for r in v[1])
    return {
        "counts": {s.value: counts[s.value] for s in ReadinessStatus},
        "reasons": {r.value: reasons[r.value] for r in ReasonCode},
    }


def _top(rows: dict[int, Any], k: int) -> list[dict[str, int]]:
    ranked = rank_rows(
        RankedRow(pid, ReadinessStatus(v[0]), v[2]) for pid, v in rows.items() if v[0] == "eligible"
    )[:k]
    return [
        {"rank": r.rank or 0, "provider_id": r.provider_id, "score": r.index or 0} for r in ranked
    ]


def jaccard_bp(a: set[int], b: set[int]) -> int:
    """|A and B| / |A or B| in basis points, integers only; empty/empty is identical (10000)."""
    return 10000 if not a | b else round_half_up(len(a & b) * 10000, len(a | b))


def _delta(a: dict[str, int], b: dict[str, int]) -> dict[str, int]:
    return {k: b[k] - a[k] for k in a}


def compute(sim: Simulator, job: Job) -> dict[str, Any]:
    """Pure function of the pinned row plus the immutable snapshot rows and event revisions."""
    r, pins = job.row, job.row.pins
    base = validate_rules(pins["baseline_rules"])
    cand = validate_rules(r.draft_rules)
    cut = r.known_cut.astimezone(UTC)
    ctx = Context(
        r.brand_id, r.baseline_policy_version, base, pins["feed_checkpoint_id"],
        Completeness(pins["completeness"]), parse(pins["last_sync"]),
    )  # fmt: skip
    out: dict[str, dict[int, Any]] = {"baseline": {}, "candidate": {}}
    all_ids: list[int] = []
    with tenant_tx(sim.engine, job.tenant) as c:
        for terr in pins["territories"]:
            ids = [
                x[0]
                for x in c.execute(
                    text(
                        "SELECT provider_id FROM snapshot_rows WHERE tenant_id = :t "
                        "AND snapshot_id = CAST(:s AS uuid) ORDER BY provider_id"
                    ),
                    {"t": job.tenant, "s": terr["snapshot_id"]},
                )
            ]
            all_ids += ids
            facts = load_facts(c, job.tenant, ctx, terr["territory_id"], ids, cut)
            as_of = parse(terr["as_of"])
            assert as_of is not None
            for side, rules in (("baseline", base), ("candidate", cand)):
                for pid in ids:
                    ev = evaluate_at(job.tenant, replace(ctx, policy=rules), facts[pid], as_of, cut)
                    rd = ev.readiness
                    out[side][pid] = (
                        rd.status.value,
                        [x.value for x in rd.reason_codes],
                        ev.breakdown.index if ev.breakdown else None,
                        rd.reevaluate_at,
                    )
    digest = "sha256:" + hashlib.sha256(json.dumps(sorted(all_ids)).encode()).hexdigest()
    if len(all_ids) != r.population["count"] or digest != r.population["digest"]:
        raise RuntimeError("population does not match the pinned digest")
    b, d = out["baseline"], out["candidate"]
    sb, sc = _summarise(b), _summarise(d)
    k = pins["top_k"]
    top_b, top_c = _top(b, k), _top(d, k)
    ia, ib = {x["provider_id"] for x in top_b}, {x["provider_id"] for x in top_c}
    inter, union = len(ia & ib), len(ia | ib)
    changed = []
    for pid in sorted(b):
        if b[pid][:2] != d[pid][:2]:
            changed.append(
                {
                    "provider_id": pid,
                    "from_status": b[pid][0],
                    "to_status": d[pid][0],
                    "reason": d[pid][1][0] if d[pid][1] else None,
                    "reevaluate_at": iso(d[pid][3]),
                }
            )
    return {
        "denominator": len(all_ids),
        "baseline": {
            "policy_version": r.baseline_policy_version,
            "checksum": r.baseline_checksum,
            "cooldown_hours": base.cooldown_hours,
            **sb,
        },
        "candidate": {
            "policy_version": "draft",
            "draft_version": r.draft_version,
            "checksum": r.candidate_checksum,
            "cooldown_hours": cand.cooldown_hours,
            **sc,
        },
        "delta": {
            "counts": _delta(sb["counts"], sc["counts"]),
            "reasons": _delta(sb["reasons"], sc["reasons"]),
        },
        "top20": {"baseline": top_b, "candidate": top_c},
        "overlap": {
            "intersection": inter,
            "union": union,
            "baseline_size": len(ia),
            "candidate_size": len(ib),
            "jaccard_bp": jaccard_bp(ia, ib),
        },
        "changed_providers": changed,
    }


def finish(sim: Simulator, job: Job, payload: dict[str, Any]) -> bool:
    """Result row and `complete` in one transaction, only while we still hold the lease."""
    assert sum(payload["baseline"]["counts"].values()) == payload["denominator"]
    assert sum(payload["candidate"]["counts"].values()) == payload["denominator"]
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    p = {"t": job.tenant, "i": job.sim_id, "k": job.token}
    with tenant_tx(sim.engine, job.tenant) as c:
        n = c.execute(
            text(
                "UPDATE simulations SET state = 'complete' WHERE tenant_id = :t AND "
                "simulation_id = CAST(:i AS uuid) AND state = 'running' AND lease_token = :k"
            ),
            p,
        ).rowcount
        if n:
            c.execute(
                text(
                    "INSERT INTO simulation_results (tenant_id, simulation_id, payload, "
                    "result_digest) VALUES (:t, CAST(:i AS uuid), CAST(:b AS jsonb), :d)"
                ),
                {**p, "b": body, "d": "sha256:" + hashlib.sha256(body.encode()).hexdigest()},
            )
    return bool(n)


def fail(sim: Simulator, job: Job, error_class: str) -> None:
    with tenant_tx(sim.engine, job.tenant) as c:
        c.execute(
            text(
                "UPDATE simulations SET state = 'failed', error_class = :e WHERE tenant_id = :t "
                "AND simulation_id = CAST(:i AS uuid) AND state = 'running' AND lease_token = :k"
            ),
            {"t": job.tenant, "i": job.sim_id, "k": job.token, "e": error_class},
        )


def run_job(sim: Simulator, job: Job) -> str:
    try:
        done = finish(sim, job, compute(sim, job))
    except Exception:
        log.exception("simulation %s failed", job.sim_id)
        fail(sim, job, "evaluator_error")
        return "failed"
    return "complete" if done else "superseded"


def run_once(sim: Simulator) -> list[str]:
    """Run every claimable job, every tenant; returns the resulting states."""
    out: list[str] = []
    for t in _tenants(sim):
        while job := claim(sim, t):
            out.append(run_job(sim, job))
    return out
