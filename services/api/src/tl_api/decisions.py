"""POST/GET /v1/decisions and the operator outbox retry (docs 04 section 7.5-7.6/7.12, 06).

The commit is one transaction, no network I/O inside: reauthorize, advisory lock, policy_pointer
then provider_state (both FOR SHARE), recheck, then decision + audit + crm_note outbox together."""

import hashlib
import json
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import Connection, text

from tl_api import schemas as s
from tl_api import testing
from tl_api.auth import Actor, authenticate, authorize, authorized
from tl_api.errors import ERRORS, ApiError, not_found
from tl_api.routes import _open_ref, _snapshot

router = APIRouter(prefix="/v1", dependencies=[Depends(authenticate)], responses=ERRORS)
KEY = r"^[A-Za-z0-9_-]{8,64}$"
MESSAGES = {
    "synced": "CRM accepted the note.",
    "pending": None,
    "deferred": "Withheld: the provider's state changed before delivery. The decision is kept.",
    "failed": "Delivery failed. An operator can retry it.",
    "unknown": "Outcome unknown: the CRM may have stored the note. Reconcile before resending.",
}
SELECT = (
    "SELECT d.decision_id::text AS decision_id, d.action, d.provider_id, d.territory_id, "
    "d.recorded_at, d.policy_version, d.model_version, d.feature_version, d.decision_version, "
    "d.state_version, d.evidence_ids, d.payload_digest, s.as_of, o.outbox_id::text AS outbox_id, "
    "o.state AS ostate, o.attempts, o.updated_at AS oupdated, o.error_class, "
    "o.remote_receipt->>'receipt_id' AS receipt_id, (SELECT max(a.finished_at) FROM "
    "delivery_attempts a WHERE a.tenant_id = o.tenant_id AND a.outbox_id = o.outbox_id) AS last_at "
    "FROM decisions d JOIN snapshots s ON s.tenant_id = d.tenant_id AND s.snapshot_id = "
    "d.snapshot_id LEFT JOIN outbox o ON o.tenant_id = d.tenant_id AND o.decision_id = "
    "d.decision_id AND o.operation_type = 'crm_note' WHERE d.tenant_id = :t "
)


def _body(r: Any) -> dict[str, Any]:
    state = r.ostate or "deferred"  # a defer has no outbox row: nothing is sent (doc 04 7.5)
    msg = "No CRM note is sent for a defer." if r.ostate is None else MESSAGES[state]
    return {
        "decision_id": r.decision_id,
        "action": r.action,
        "provider_id": r.provider_id,
        "territory_id": r.territory_id,
        "snapshot_as_of": r.as_of,
        "created_at": r.recorded_at,
        "versions": {
            "policy_version": r.policy_version,
            "model_version": r.model_version,
            "feature_version": r.feature_version,
            "decision_version": r.decision_version,
        },
        "state_version": r.state_version,
        "evidence_ids": r.evidence_ids or [],
        "delivery": {
            "state": state,
            "attempts": r.attempts or 0,
            "last_attempt_at": r.last_at,
            "updated_at": r.oupdated or r.recorded_at,
            "message": msg,
            "receipt_id": r.receipt_id,
            "outbox_id": r.outbox_id,
            "error_class": r.error_class,
        },
    }


def _load(conn: Connection, tenant: str, decision_id: str) -> Any:
    return conn.execute(
        text(SELECT + "AND d.decision_id = CAST(:d AS uuid)"), {"t": tenant, "d": decision_id}
    ).first()


def _digest(
    action: str, body: s.DecisionRequest, snapshot_id: str, preview_id: str | None
) -> bytes:
    canon = {
        "action": action,
        "provider_id": body.provider_id,
        "territory_id": body.territory_id,
        "snapshot_id": snapshot_id,
        "preview_id": preview_id,
        "reason": (body.reason or "").strip() or None,
    }
    return hashlib.sha256(
        json.dumps(canon, sort_keys=True, separators=(",", ":")).encode()
    ).digest()


def _preview_id(request: Request, body: s.DecisionRequest, actor: Actor) -> str:
    tok = request.app.state.keys.verify(body.preview_ref or "")
    want = (actor.tenant_id, actor.principal_id, body.territory_id, body.provider_id)
    if (
        tok is None
        or tok.get("typ") != "preview"
        or (tok.get("t"), tok.get("p"), tok.get("r"), tok.get("d")) != want
    ):
        raise ApiError(400, "preview_invalid", "The preview is not valid for this decision.")
    return str(tok["i"])


@router.post(
    "/decisions",
    operation_id="createDecision",
    response_model=s.Decision,
    status_code=201,
    responses={200: {"model": s.Decision}},
)
def create_decision(
    request: Request,
    response: Response,
    body: s.DecisionRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", pattern=KEY)],
    actor: Actor = Depends(authenticate),
) -> dict[str, Any]:
    st = request.app.state
    tenant, env = actor.tenant_id, st.settings.app_env
    with authorized(request, actor, "rep") as (conn, ctx):  # 1. membership, role, in this txn
        # shortcut: the app clock (DB clock in production would be clock_timestamp()); the demo
        # clock must drive validity checks, so doc 06's DB-clock rule applies to SystemClock only
        now: datetime = st.clock.now()
        authorize(ctx, body.territory_id)
        tok = _open_ref(request, body.snapshot_ref, tenant)
        if tok["r"] != body.territory_id:
            raise ApiError(
                400, "invalid_request", "Invalid snapshot_ref.", {"field": "snapshot_ref"}
            )
        prio = body.action == "prioritize"
        preview_id = _preview_id(request, body, actor) if prio else None
        digest = _digest(body.action, body, tok["s"], preview_id)

        def q(sql: str, **p: Any) -> Any:
            return conn.execute(text(sql), {"t": tenant, **p})

        # lock 1: idempotency (tenant, actor, key)
        q(
            "SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))",
            k=f"{tenant}:{actor.principal_id}:{idempotency_key}",
        )
        prior = q(
            "SELECT decision_id::text, payload_digest, territory_id FROM decisions "
            "WHERE tenant_id = :t AND actor_id = CAST(:a AS uuid) AND idempotency_key = :k",
            a=actor.principal_id,
            k=idempotency_key,
        ).first()
        if prior:
            if bytes(prior.payload_digest) != digest:
                raise ApiError(
                    409, "idempotency_key_reuse", "This key was used for another request."
                )
            authorize(ctx, prior.territory_id)  # replay is served only to a still-authorized actor
            response.status_code = 200
            response.headers["Idempotent-Replayed"] = "true"
            return _body(_load(conn, tenant, prior.decision_id))

        snap = _snapshot(conn, tenant, tok["s"], body.territory_id)
        row = q(
            "SELECT rank FROM snapshot_rows WHERE tenant_id = :t AND snapshot_id = "
            "CAST(:s AS uuid) AND provider_id = :p",
            s=snap.snapshot_id,
            p=body.provider_id,
        ).first()
        if row is None:
            raise not_found()
        # lock 2 then 3, always in this order (doc 06 section 2)
        policy = q(
            "SELECT policy_version FROM policy_pointer WHERE tenant_id = :t AND brand_id = :b "
            "FOR SHARE",
            b=snap.brand_id,
        ).scalar_one()
        state_version = (
            q(
                "SELECT state_version FROM provider_state WHERE tenant_id = :t AND brand_id = :b "
                "AND provider_id = :p FOR SHARE",
                b=snap.brand_id,
                p=body.provider_id,
            ).scalar()
            or 0
        )
        testing.fire("after_locks", env)

        versions = {
            "policy_version": policy,
            "model_version": snap.model_version,
            "feature_version": snap.feature_version,
            "decision_version": snap.decision_version,
        }
        evidence: list[str] = []
        if prio:
            pv = q(
                "SELECT actor_id::text, provider_id, territory_id, snapshot_id::text, status, "
                "outcome, policy_version, model_version, feature_version, decision_version, "
                "provider_state_version, feed_checkpoint_id::text AS fcp, freshness_expires_at, "
                "rule_valid_until, expires_at, consumed_by_key FROM previews WHERE tenant_id = :t "
                "AND preview_id = CAST(:p AS uuid) FOR UPDATE",
                p=preview_id,
            ).first()
            if pv is None:
                raise not_found()
            if (pv.actor_id, pv.provider_id, pv.territory_id, pv.snapshot_id) != (
                actor.principal_id,
                body.provider_id,
                body.territory_id,
                snap.snapshot_id,
            ):
                raise ApiError(
                    400, "preview_invalid", "The preview is not valid for this decision."
                )
            if pv.consumed_by_key is not None:
                raise ApiError(409, "preview_consumed", "This preview was already used.")
            active_model = q(
                "SELECT s.model_version FROM snapshot_pointer p JOIN snapshots s ON "
                "s.tenant_id = p.tenant_id AND s.snapshot_id = p.snapshot_id WHERE "
                "p.tenant_id = :t AND p.brand_id = :b AND p.territory_id = :r",
                b=snap.brand_id,
                r=body.territory_id,
            ).scalar()
            feed = q(
                "SELECT feed_checkpoint_id::text, completeness FROM feed_checkpoints "
                "WHERE tenant_id = :t AND brand_id = :b AND feed_id = 'crm_events'",
                b=snap.brand_id,
            ).first()
            fresh = pv.freshness_expires_at
            changed = [
                name
                for name, moved in (
                    ("policy_version", policy != pv.policy_version),
                    ("model_version", active_model != pv.model_version),
                    ("provider_state", state_version != pv.provider_state_version),
                    (
                        "feed",
                        fresh is None
                        or now >= fresh
                        or feed is None
                        or feed[0] != pv.fcp
                        or feed[1] != "complete",
                    ),
                )
                if moved
            ]
            if changed:
                raise ApiError(
                    409,
                    "dependency_changed",
                    "Something changed since the preview. Run the preview again.",
                    {"changed": changed},
                )
            valid_until = min(t for t in (pv.expires_at, fresh, pv.rule_valid_until) if t)
            if now >= valid_until:
                raise ApiError(
                    409,
                    "preview_expired",
                    "The preview expired.",
                    {"expired_at": valid_until.isoformat()},
                )
            if pv.status != "eligible":
                raise ApiError(
                    409,
                    "preview_not_eligible",
                    "The provider is not eligible.",
                    {"status": pv.status, "reasons": pv.outcome.get("reasons", [])},
                )
            versions = {
                "policy_version": pv.policy_version,
                "model_version": pv.model_version,
                "feature_version": pv.feature_version,
                "decision_version": pv.decision_version,
            }
            evidence = pv.outcome.get("evidence_ids", [])

        testing.fire("before_insert", env)
        did = str(uuid.uuid4())
        q(
            "INSERT INTO decisions (tenant_id, decision_id, actor_id, idempotency_key, "
            "payload_digest, action, provider_id, territory_id, snapshot_id, snapshot_row, "
            "preview_id, inputs, policy_version, model_version, feature_version, "
            "decision_version, state_version, evidence_ids, recorded_at) VALUES (:t, "
            "CAST(:d AS uuid), CAST(:a AS uuid), :k, :dg, :act, :p, :r, CAST(:s AS uuid), :rk, "
            "CAST(:pv AS uuid), CAST(:inp AS jsonb), :pol, :mod, :fv, :dv, :sv, "
            "CAST(:ev AS text[]), :now)",
            d=did,
            a=actor.principal_id,
            k=idempotency_key,
            dg=digest,
            act=body.action,
            p=body.provider_id,
            r=body.territory_id,
            s=snap.snapshot_id,
            rk=row.rank,
            pv=preview_id,
            inp=json.dumps({"reason": (body.reason or "").strip() or None}),
            pol=versions["policy_version"],
            mod=versions["model_version"],
            fv=versions["feature_version"],
            dv=versions["decision_version"],
            sv=state_version,
            ev=evidence,
            now=now,
        )
        q(
            "INSERT INTO audit_log (tenant_id, actor, action, subject_type, subject_id, details) "
            "VALUES (:t, CAST(:a AS uuid), :act, 'decision', :d, CAST(:det AS jsonb))",
            a=actor.principal_id,
            act=f"decision.{body.action}",
            d=did,
            det=json.dumps(
                {
                    "provider_id": body.provider_id,
                    "territory_id": body.territory_id,
                    "policy_version": versions["policy_version"],
                }
            ),
        )
        if prio:
            q(
                "UPDATE previews SET consumed_by_key = :k, consumed_at = :now WHERE "
                "tenant_id = :t AND preview_id = CAST(:p AS uuid)",
                k=idempotency_key,
                now=now,
                p=preview_id,
            )
            q(
                "INSERT INTO outbox (tenant_id, outbox_id, operation_type, event_key, "
                "decision_id, traceparent) VALUES (:t, gen_random_uuid(), 'crm_note', "
                "CAST(:d AS text), CAST(:d AS uuid), :tp)",
                d=did,
                tp=f"00-{request.state.trace_id}-{uuid.uuid4().hex[:16]}-01",
            )
        testing.fire("after_insert", env)
        return _body(_load(conn, tenant, did))


@router.get("/decisions/{decision_id}", operation_id="getDecision", response_model=s.Decision)
def get_decision(
    request: Request, decision_id: uuid.UUID, actor: Actor = Depends(authenticate)
) -> dict[str, Any]:
    with authorized(request, actor, "rep", "operator") as (conn, ctx):
        r = _load(conn, actor.tenant_id, str(decision_id))
        if r is None:
            raise not_found()
        authorize(ctx, r.territory_id)
        return _body(r)


@router.post("/outbox/{outbox_id}/retry", operation_id="retryOutbox", response_model=s.OutboxRetry)
def retry_outbox(
    request: Request, outbox_id: uuid.UUID, actor: Actor = Depends(authenticate)
) -> dict[str, str]:
    with authorized(request, actor, "operator") as (conn, ctx):
        p = {"t": actor.tenant_id, "o": str(outbox_id)}
        row = conn.execute(
            text(
                "SELECT o.state, d.territory_id FROM outbox o JOIN decisions d ON "
                "d.tenant_id = o.tenant_id AND d.decision_id = o.decision_id WHERE "
                "o.tenant_id = :t AND o.outbox_id = CAST(:o AS uuid) FOR UPDATE OF o"
            ),
            p,
        ).first()
        if row is None:
            raise not_found()
        authorize(ctx, row.territory_id)
        if row.state != "failed":
            raise ApiError(
                409,
                "outbox_not_retryable",
                "Only a failed item can be retried.",
                {"state": row.state},
            )
        conn.execute(
            text(
                "UPDATE outbox SET state = 'pending', attempts = 0, next_attempt_at = now(), "
                "error_class = NULL, last_error = NULL, lease_token = NULL, leased_until = NULL, "
                "updated_at = now() WHERE tenant_id = :t AND outbox_id = CAST(:o AS uuid)"
            ),
            p,
        )
        conn.execute(
            text(
                "INSERT INTO audit_log (tenant_id, actor, action, subject_type, subject_id) "
                "VALUES (:t, CAST(:a AS uuid), 'outbox.retry', 'outbox', :o)"
            ),
            {**p, "a": actor.principal_id},
        )
    return {"state": "pending"}
