"""crm_note outbox dispatcher, doc 06 sections 6-8 and doc 07 section 7.

claim (leased, SKIP LOCKED, short txn) -> pre-dispatch recheck (short read txn) -> CRM call (no
transaction open) -> fenced finalize + delivery_attempts (short txn). Every state write is
conditioned on the lease token, so a worker whose lease was re-claimed cannot land a result."""

import json
import logging
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, text
from tl_platform.db import tenant_tx
from tl_platform.facts import evaluate_at, load_context, load_facts
from tl_platform.ports import (
    AmbiguousOutcome,
    AuthExpired,
    CrmClientPort,
    PermanentError,
    TransientError,
)

log = logging.getLogger("tl_worker.outbox")
LEASE_S = 60  # doc 00 timing defaults
MAX_ATTEMPTS = 8
BATCH = 10
BACKOFF_CAP_S = 900


@dataclass
class Dispatcher:
    engine: Engine  # tl_worker role
    crm: CrmClientPort
    now: Callable[[], datetime]  # scheduling clock: leases and backoff (wall clock)
    eval_now: Callable[[], datetime]  # business clock for the recheck (demo clock in demo)
    rand: Callable[[], float] = field(default=random.random)


@dataclass(frozen=True)
class Lease:
    tenant: str
    outbox_id: str
    decision_id: str
    token: uuid.UUID
    attempt: int
    started: datetime


def claim(d: Dispatcher, tenant: str, limit: int = BATCH) -> list[Lease]:
    """Lease due crm_note rows. SKIP LOCKED means concurrent workers never claim the same row."""
    now = d.now()
    with tenant_tx(d.engine, tenant) as c:
        rows = c.execute(
            text(
                "UPDATE outbox o SET lease_token = gen_random_uuid(), "
                "leased_until = :n + make_interval(secs => :l), attempts = o.attempts + 1, "
                "updated_at = :n FROM (SELECT outbox_id FROM outbox WHERE tenant_id = :t AND "
                "operation_type = 'crm_note' AND state = 'pending' AND next_attempt_at <= :n AND "
                "(leased_until IS NULL OR leased_until < :n) ORDER BY next_attempt_at, seq "
                "LIMIT :b FOR UPDATE SKIP LOCKED) c WHERE o.tenant_id = :t AND "
                "o.outbox_id = c.outbox_id RETURNING o.outbox_id::text, o.decision_id::text, "
                "o.lease_token, o.attempts"
            ),
            {"t": tenant, "n": now, "l": LEASE_S, "b": limit},
        ).all()
    return [Lease(tenant, r[0], r[1], r[2], r[3], now) for r in rows]


def _recheck(d: Dispatcher, lease: Lease) -> tuple[Any, list[str]]:
    """Decision row plus any reasons the provider may no longer be contacted (empty = go)."""
    with tenant_tx(d.engine, lease.tenant) as c:
        r = c.execute(
            text(
                "SELECT d.decision_id::text, d.recorded_at, d.action, d.provider_id, "
                "d.territory_id, d.policy_version, d.model_version, d.feature_version, "
                "d.decision_version, d.state_version, d.snapshot_id::text, d.snapshot_row, "
                "d.evidence_ids, s.as_of, s.brand_id FROM decisions d JOIN snapshots s ON "
                "s.tenant_id = d.tenant_id AND s.snapshot_id = d.snapshot_id WHERE "
                "d.tenant_id = :t AND d.decision_id = CAST(:d AS uuid)"
            ),
            {"t": lease.tenant, "d": lease.decision_id},
        ).one()
        # plain reads: the worker role cannot take the API's row locks, and a read needs none
        ctx = load_context(c, lease.tenant, r.brand_id)
        at = d.eval_now()
        facts = load_facts(c, lease.tenant, ctx, r.territory_id, [r.provider_id], at)
        ev = evaluate_at(lease.tenant, ctx, facts[r.provider_id], r.as_of.astimezone(UTC), at)
    ok = ev.readiness.status.value == "eligible"
    return r, [] if ok else [
        ev.readiness.status.value,
        *(x.value for x in ev.readiness.reason_codes),
    ]


def _note(r: Any) -> dict[str, Any]:
    """Only stored decision values, so a delayed or retried send is byte-identical (doc 06 s9)."""
    at = r.recorded_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "external_ref": r.decision_id,
        "kind": "territorylens.prioritize.note",
        "informational": True,
        "decision": {
            "decision_id": r.decision_id,
            "recorded_at": at,
            "action": r.action,
            "provider_id": r.provider_id,
            "policy_version": r.policy_version,
            "model_version": r.model_version,
            "feature_version": r.feature_version,
            "decision_version": r.decision_version,
            "state_version": r.state_version,
            "snapshot_id": r.snapshot_id,
            "snapshot_row": r.snapshot_row,
            "evidence_ids": list(r.evidence_ids or []),
        },
        "text": f"TerritoryLens recommended prioritizing this provider on {at} under policy "
        f"{r.policy_version}. Informational; current status may differ.",
    }


def finalize(
    d: Dispatcher,
    lease: Lease,
    state: str,
    outcome: str,
    *,
    error_class: str | None = None,
    receipt: dict[str, Any] | None = None,
    delay_s: float = 0,
    audit: str | None = None,
    detail: str | None = None,
) -> bool:
    """Fenced write (`WHERE lease_token`): False means superseded, nothing is written."""
    now = d.now()
    with tenant_tx(d.engine, lease.tenant) as c:
        p = {"t": lease.tenant, "o": lease.outbox_id, "k": lease.token}
        n = c.execute(
            text(
                "UPDATE outbox SET state = :s, remote_receipt = CAST(:r AS jsonb), "
                "error_class = :e, last_error = :x, lease_token = NULL, leased_until = NULL, "
                "next_attempt_at = :n + make_interval(secs => :w), updated_at = :n WHERE "
                "tenant_id = :t AND outbox_id = CAST(:o AS uuid) AND lease_token = :k"
            ),
            {
                **p,
                "s": state,
                "r": json.dumps(receipt) if receipt else None,
                "e": error_class,
                "x": detail,
                "n": now,
                "w": delay_s,
            },
        ).rowcount
        if n == 0:
            log.warning("lease_superseded outbox=%s", lease.outbox_id)
            return False
        c.execute(
            text(
                "INSERT INTO delivery_attempts (tenant_id, outbox_id, attempt_no, lease_token, "
                "started_at, finished_at, outcome, error_class) SELECT :t, CAST(:o AS uuid), "
                "COALESCE(max(attempt_no), 0) + 1, :k, :st, :n, :out, :e FROM delivery_attempts "
                "WHERE tenant_id = :t AND outbox_id = CAST(:o AS uuid)"
            ),
            {**p, "st": lease.started, "n": now, "out": outcome, "e": error_class},
        )
        if audit:
            c.execute(
                text(
                    "INSERT INTO audit_log (tenant_id, action, subject_type, subject_id, details) "
                    "VALUES (:t, :a, 'outbox', :o, CAST(:det AS jsonb))"
                ),
                {
                    **p,
                    "a": audit,
                    "det": json.dumps({"decision_id": lease.decision_id, "why": detail}),
                },
            )
    return True


def _backoff(d: Dispatcher, attempts: int, retry_after: float | None) -> float:
    base = min(BACKOFF_CAP_S, 5 * 2 ** (attempts - 1)) * (0.5 + 0.5 * d.rand())
    return min(BACKOFF_CAP_S, max(base, retry_after or 0))


def deliver_one(d: Dispatcher, lease: Lease) -> str:
    """Process one leased item; returns the resulting state (or `superseded`)."""
    r, blocked = _recheck(d, lease)
    if blocked:
        ok = finalize(
            d, lease, "deferred", "deferred", error_class="blocked_before_dispatch",
            audit="outbox.deferred", detail=",".join(blocked),
        )  # fmt: skip
        return "deferred" if ok else "superseded"
    retry_after: float | None = None
    try:  # no transaction is open here
        rcp = d.crm.upsert_note(lease.tenant, lease.decision_id, _note(r))
        ok = finalize(d, lease, "synced", "synced", receipt=dict(rcp))
        return "synced" if ok else "superseded"
    except PermanentError as e:
        state, out, err, why = "failed", "failed", "permanent_4xx", f"http {e.status}"
    except AuthExpired:
        state, out, err, why = "failed", "failed", "auth_failed", "authentication failed"
    except AmbiguousOutcome:
        if d.crm.supports_idempotent_upsert:  # same external_ref: a resend is harmless
            state, out, err, why = "pending", "ambiguous", "timeout", "no response after send"
        else:  # may have been stored; a blind resend could duplicate it: reconcile instead
            state, out, err, why = "unknown", "ambiguous", "ambiguous_outcome", "no response"
    except TransientError as e:
        retry_after = e.retry_after
        state, out, err, why = "pending", "transient", "transient", str(e)[:200]
    except Exception as e:  # never lose the lease holder's attempt on an unexpected error
        log.exception("unexpected delivery error")
        state, out, err, why = "pending", "transient", "unexpected", type(e).__name__
    if state == "pending" and lease.attempt >= MAX_ATTEMPTS:
        state, err = "failed", "attempts_exhausted"
    delay = _backoff(d, lease.attempt, retry_after) if state == "pending" else 0
    ok = finalize(d, lease, state, out, error_class=err, delay_s=delay, detail=why)
    return state if ok else "superseded"


def tenants(d: Dispatcher) -> list[str]:
    with d.engine.begin() as c:  # `tenants` is the one cross-tenant read, as in delivery.py
        return [r[0] for r in c.execute(text("SELECT id FROM tenants ORDER BY id"))]


def run_once(d: Dispatcher) -> list[str]:
    """Claim and deliver everything due, every tenant; returns the resulting states."""
    out: list[str] = []
    for t in tenants(d):
        for lease in claim(d, t):
            out.append(deliver_one(d, lease))
    return out


def reconcile(d: Dispatcher, resolve: str | None = None) -> dict[str, int]:
    """Settle `unknown` items with find_note (doc 07 section 8). Found -> synced with the
    discovered receipt. Not found: `resend` -> pending, `abandon` -> failed, else untouched."""
    counts = {"synced": 0, "pending": 0, "failed": 0, "unknown": 0}
    for t in tenants(d):
        with tenant_tx(d.engine, t) as c:
            ids = c.execute(
                text(
                    "SELECT outbox_id::text, decision_id::text FROM outbox WHERE tenant_id = :t "
                    "AND operation_type = 'crm_note' AND state = 'unknown'"
                ),
                {"t": t},
            ).all()
        for oid, did in ids:
            found = d.crm.find_note(t, did)  # network call, outside any transaction
            new = (
                "synced" if found else {"resend": "pending", "abandon": "failed"}.get(resolve or "")
            )
            if new is None:
                counts["unknown"] += 1
                continue
            now = d.now()
            with tenant_tx(d.engine, t) as c:
                p = {"t": t, "o": oid, "n": now}
                n = c.execute(
                    text(
                        "UPDATE outbox SET state = :s, remote_receipt = CAST(:r AS jsonb), "
                        "error_class = :e, next_attempt_at = :n, updated_at = :n WHERE "
                        "tenant_id = :t AND outbox_id = CAST(:o AS uuid) AND state = 'unknown'"
                    ),
                    {**p, "s": new, "r": json.dumps(found) if found else None,
                     "e": None if found or new == "pending" else "abandoned"},
                ).rowcount  # fmt: skip
                if n:
                    c.execute(
                        text(
                            "INSERT INTO delivery_attempts (tenant_id, outbox_id, attempt_no, "
                            "started_at, finished_at, outcome, error_class) SELECT :t, "
                            "CAST(:o AS uuid), COALESCE(max(attempt_no), 0) + 1, :n, :n, "
                            "'reconciled', NULL FROM delivery_attempts WHERE tenant_id = :t "
                            "AND outbox_id = CAST(:o AS uuid)"
                        ),
                        p,
                    )
                    c.execute(
                        text(
                            "INSERT INTO audit_log (tenant_id, action, subject_type, subject_id, "
                            "details) VALUES (:t, 'outbox.reconciled', 'outbox', :o, "
                            "CAST(:d AS jsonb))"
                        ),
                        {**p, "d": json.dumps({"decision_id": did, "result": new})},
                    )
                    counts[new] += 1
    return counts
