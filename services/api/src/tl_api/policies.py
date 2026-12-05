"""Policies, drafts, simulation submit/read and publish (docs 04 section 7.7-7.9, 09).

The path `{id}` is the brand's policy id (= brand_id); anything else, or another tenant's, is 404.
Lock order for publish: draft row, then policy_pointer (the decision commit never takes drafts)."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request, Response
from sqlalchemy import Connection, text
from tl_decision.errors import InvalidPolicyError
from tl_decision.policy import PolicyRules, checksum, validate_rules
from tl_platform.facts import iso, load_context

from tl_api import schemas as s
from tl_api.auth import Actor, AuthContext, authenticate, authorized
from tl_api.errors import ERRORS, ApiError, not_found
from tl_api.routes import eval_time

router = APIRouter(prefix="/v1", dependencies=[Depends(authenticate)], responses=ERRORS)
PolicyId = Annotated[str, Path(max_length=64)]
DraftId = Annotated[str, Path(pattern=r"^[0-9a-fA-F-]{36}$")]
POLL_MS = 1000
MAX_ACTIVE = 3
ERROR_TEXT = {
    "timeout": "The simulation did not finish in time.",
    "evaluator_error": "The decision core failed on a provider.",
    "internal": "The simulation failed. Submit it again.",
}


def _scope(ctx: AuthContext, policy_id: str) -> str:
    if policy_id != ctx.brand_id:
        raise not_found()
    return policy_id


def _rules(cooldown: int, base: dict[str, Any]) -> PolicyRules:
    try:  # only the cooldown is editable; the rest is copied from the base version
        return validate_rules({**base, "cooldown_hours": cooldown})
    except InvalidPolicyError as e:
        raise ApiError(422, "validation_error", str(e), {"field": "cooldown_hours"}) from None


def _draft(r: Any) -> dict[str, Any]:
    return {
        "draft_id": str(r.draft_id),
        "draft_version": r.draft_version,
        "base_policy_version": r.base_policy_version,
        "cooldown_hours": r.rules["cooldown_hours"],
        "checksum": r.checksum,
    }


DRAFT_COLS = "draft_id, draft_version, base_policy_version, rules, checksum"


def _load_draft(
    conn: Connection, tenant: str, brand: str, draft_id: str, lock: bool = False
) -> Any:
    row = conn.execute(
        text(
            f"SELECT {DRAFT_COLS} FROM policy_drafts WHERE tenant_id = :t AND brand_id = :b "
            f"AND draft_id = CAST(:d AS uuid){' FOR UPDATE' if lock else ''}"
        ),
        {"t": tenant, "b": brand, "d": draft_id},
    ).first()
    if row is None:
        raise not_found()
    return row


def _current(conn: Connection, tenant: str, brand: str, lock: bool = False) -> Any:
    return conn.execute(
        text(
            "SELECT v.policy_version, v.rules, v.checksum, v.published_at, p.pointer_version "
            "FROM policy_pointer p JOIN policy_versions v ON v.tenant_id = p.tenant_id AND "
            "v.brand_id = p.brand_id AND v.policy_version = p.policy_version "
            f"WHERE p.tenant_id = :t AND p.brand_id = :b{' FOR UPDATE OF p' if lock else ''}"
        ),
        {"t": tenant, "b": brand},
    ).one()


@router.get("/policies", operation_id="listPolicies", response_model=s.PolicyList)
def list_policies(request: Request, actor: Actor = Depends(authenticate)) -> dict[str, Any]:
    with authorized(request, actor, "operator") as (conn, ctx):
        brand = ctx.brand_id or ""
        cur = _current(conn, actor.tenant_id, brand)
        drafts = conn.execute(
            text(
                f"SELECT {DRAFT_COLS} FROM policy_drafts WHERE tenant_id = :t AND brand_id = :b "
                "ORDER BY created_at, draft_id"
            ),
            {"t": actor.tenant_id, "b": brand},
        ).all()
    return {
        "policy_id": brand,
        "published": {
            "policy_version": cur.policy_version,
            "cooldown_hours": cur.rules["cooldown_hours"],
            "freshness_max_age_minutes": cur.rules["freshness_max_age_minutes"],
            "checksum": cur.checksum,
            "published_at": cur.published_at,
        },
        "drafts": [_draft(d) for d in drafts],
    }


@router.post(
    "/policies/{id}/drafts",
    operation_id="createDraft",
    response_model=s.PolicyDraft,
    status_code=201,
)
def create_draft(
    request: Request, id: PolicyId, body: s.DraftCreate, actor: Actor = Depends(authenticate)
) -> dict[str, Any]:
    with authorized(request, actor, "operator") as (conn, ctx):
        brand, tenant = _scope(ctx, id), actor.tenant_id
        cur = _current(conn, tenant, brand)
        rules = _rules(body.cooldown_hours, cur.rules)
        row = conn.execute(
            text(
                "INSERT INTO policy_drafts (tenant_id, brand_id, draft_id, draft_version, "
                "base_policy_version, rules, checksum, author) VALUES (:t, :b, gen_random_uuid(), "
                "1, :v, CAST(:r AS jsonb), :c, CAST(:a AS uuid)) RETURNING " + DRAFT_COLS
            ),
            {
                "t": tenant,
                "b": brand,
                "v": cur.policy_version,
                "r": json.dumps(cur.rules | {"cooldown_hours": rules.cooldown_hours}),
                "c": checksum(rules),
                "a": actor.principal_id,
            },
        ).one()
    return _draft(row)


@router.put(
    "/policies/{id}/drafts/{draft_id}", operation_id="updateDraft", response_model=s.PolicyDraft
)
def update_draft(
    request: Request,
    id: PolicyId,
    draft_id: DraftId,
    body: s.DraftUpdate,
    actor: Actor = Depends(authenticate),
) -> dict[str, Any]:
    with authorized(request, actor, "operator") as (conn, ctx):
        brand, tenant = _scope(ctx, id), actor.tenant_id
        d = _load_draft(conn, tenant, brand, draft_id, lock=True)
        if d.draft_version != body.draft_version:
            raise ApiError(
                409,
                "draft_version_conflict",
                "The draft changed since you loaded it.",
                {"current_draft_version": d.draft_version},
            )
        rules = _rules(body.cooldown_hours, d.rules)
        row = conn.execute(
            text(
                "UPDATE policy_drafts SET draft_version = draft_version + 1, "
                "rules = CAST(:r AS jsonb), checksum = :c WHERE tenant_id = :t AND brand_id = :b "
                "AND draft_id = CAST(:d AS uuid) RETURNING " + DRAFT_COLS
            ),
            {
                "t": tenant,
                "b": brand,
                "d": draft_id,
                "r": json.dumps(d.rules | {"cooldown_hours": rules.cooldown_hours}),
                "c": checksum(rules),
            },
        ).one()
    return _draft(row)


def _pinned(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "draft_version": p["draft_version"],
        "manifest_id": p["manifest_digest"],
        "model_version": p["model_version"],
        "eval_time": p["eval_time"],
        "population_digest": p["population"]["digest"],
    }


@router.post(
    "/policies/{id}/simulation",
    operation_id="submitSimulation",
    response_model=s.SimulationAccepted,
    status_code=202,
)
def submit_simulation(
    request: Request,
    response: Response,
    id: PolicyId,
    body: s.SimulationRequest,
    actor: Actor = Depends(authenticate),
) -> dict[str, Any]:
    st, tenant = request.app.state, actor.tenant_id
    with authorized(request, actor, "operator") as (conn, ctx):
        brand = _scope(ctx, id)
        d = _load_draft(conn, tenant, brand, body.draft_id)
        if d.draft_version != body.draft_version:
            raise ApiError(
                409,
                "draft_version_conflict",
                "The draft changed since you loaded it.",
                {"current_draft_version": d.draft_version},
            )
        # shortcut: the active-job count is read-then-insert, so a burst can overshoot by a
        # few; add an advisory lock on (tenant, brand) if the cap must be exact
        active = conn.execute(
            text(
                "SELECT count(*) FROM simulations WHERE tenant_id = :t AND brand_id = :b "
                "AND state IN ('queued','running')"
            ),
            {"t": tenant, "b": brand},
        ).scalar_one()
        if active >= MAX_ACTIVE:
            raise ApiError(
                429, "too_many_requests", "Too many simulations are active.", {"retry_after_s": 5}
            )
        snaps = conn.execute(
            text(
                "SELECT p.territory_id, p.snapshot_id::text AS snapshot_id, s.as_of, "
                "s.manifest_digest FROM snapshot_pointer p JOIN snapshots s ON "
                "s.tenant_id = p.tenant_id AND s.snapshot_id = p.snapshot_id WHERE "
                "p.tenant_id = :t AND p.brand_id = :b AND p.territory_id = ANY(:r) "
                "ORDER BY p.territory_id"
            ),
            {"t": tenant, "b": brand, "r": sorted(ctx.territories)},
        ).all()
        ids = [
            r[0]
            for r in conn.execute(
                text(
                    "SELECT provider_id FROM snapshot_rows WHERE tenant_id = :t "
                    "AND snapshot_id = ANY(CAST(:s AS uuid[])) ORDER BY provider_id"
                ),
                {"t": tenant, "s": [x.snapshot_id for x in snaps]},
            )
        ]
        if len(ids) > st.settings.sim_max_population:
            raise ApiError(
                422,
                "population_too_large",
                "The population is over the simulation limit.",
                {"count": len(ids), "max": st.settings.sim_max_population},
            )
        cur = _current(conn, tenant, brand)
        cx = load_context(conn, tenant, brand)
        et = eval_time(request)
        digests = sorted({x.manifest_digest for x in snaps if x.manifest_digest})
        sim_id = str(uuid.uuid4())
        pins = {
            "baseline_rules": cur.rules,
            "territories": [
                {
                    "territory_id": x.territory_id,
                    "snapshot_id": x.snapshot_id,
                    "as_of": iso(x.as_of),
                }
                for x in snaps
            ],
            "feed_checkpoint_id": cx.feed_checkpoint_id,
            "completeness": cx.completeness.value,
            "last_sync": iso(cx.last_sync),
            "top_k": st.settings.sim_top_k,
        }
        pop = {
            "count": len(ids),
            "digest": "sha256:" + hashlib.sha256(json.dumps(ids).encode()).hexdigest(),
            "territory_ids": [x.territory_id for x in snaps],
        }
        conn.execute(
            text(
                "INSERT INTO simulations (tenant_id, simulation_id, brand_id, "
                "baseline_policy_version, baseline_checksum, draft_id, draft_version, "
                "draft_rules, candidate_checksum, manifest_digest, feature_version, "
                "decision_version, model_version, as_of, known_cut, eval_time, population, "
                "feed_checkpoint_id, submitted_by, pins) VALUES (:t, CAST(:i AS uuid), :b, :bv, "
                ":bc, CAST(:d AS uuid), :dv, CAST(:dr AS jsonb), :dc, :md, 'f1', 'd1', "
                "'baseline-1', :as_of, :et, :et, CAST(:pop AS jsonb), CAST(:fc AS uuid), "
                "CAST(:a AS uuid), CAST(:pins AS jsonb))"
            ),
            {
                "t": tenant,
                "i": sim_id,
                "b": brand,
                "bv": cur.policy_version,
                "bc": cur.checksum,
                "d": body.draft_id,
                "dv": d.draft_version,
                "dr": json.dumps(d.rules),
                "dc": d.checksum,
                "md": ",".join(digests) or None,
                "as_of": max((x.as_of for x in snaps), default=et),
                "et": et,
                "pop": json.dumps(pop),
                "fc": cx.feed_checkpoint_id,
                "a": actor.principal_id,
                "pins": json.dumps(pins),
            },
        )
    rid = st.keys.sign({"v": 1, "typ": "sim", "i": sim_id, "t": tenant, "b": brand})
    response.headers["Location"] = f"/v1/simulations/{rid}"
    return {
        "result_id": rid,
        "state": "queued",
        "pinned": _pinned(
            {
                "draft_version": d.draft_version,
                "manifest_digest": ",".join(digests) or None,
                "model_version": "baseline-1",
                "eval_time": et,
                "population": pop,
            }
        ),
        "poll_after_ms": POLL_MS,
    }


@router.get(
    "/simulations/{result_id}", operation_id="getSimulation", response_model=s.SimulationView
)
def get_simulation(
    request: Request,
    result_id: Annotated[str, Path(max_length=512)],
    actor: Actor = Depends(authenticate),
) -> dict[str, Any]:
    tenant = actor.tenant_id
    with authorized(request, actor, "operator") as (conn, ctx):
        tok = request.app.state.keys.verify(result_id)
        if (
            tok is None
            or tok.get("typ") != "sim"
            or tok.get("t") != tenant
            or tok.get("b") != ctx.brand_id
        ):
            raise not_found()
        r = conn.execute(
            text(
                "SELECT m.state, m.baseline_policy_version, m.draft_id::text AS draft_id, "
                "m.draft_version, m.candidate_checksum, m.manifest_digest, m.model_version, "
                "m.eval_time, m.population, m.error_class, r.payload, r.result_digest "
                "FROM simulations m LEFT JOIN simulation_results r ON r.tenant_id = m.tenant_id "
                "AND r.simulation_id = m.simulation_id WHERE m.tenant_id = :t AND m.brand_id = :b "
                "AND m.simulation_id = CAST(:i AS uuid)"
            ),
            {"t": tenant, "b": ctx.brand_id, "i": tok["i"]},
        ).first()
    if r is None:
        raise not_found()
    return {
        "result_id": result_id,
        "state": r.state,
        "pinned": _pinned(r._asdict() | {"manifest_digest": r.manifest_digest}),
        "baseline_policy_version": r.baseline_policy_version,
        "draft_id": r.draft_id,
        "draft_version": r.draft_version,
        "candidate_checksum": r.candidate_checksum,
        "result": r.payload,
        "result_digest": r.result_digest,
        "error": (
            {
                "code": r.error_class,
                "message": ERROR_TEXT.get(r.error_class, ERROR_TEXT["internal"]),
            }
            if r.state == "failed"
            else None
        ),
        "poll_after_ms": POLL_MS,
    }


@router.post("/policies/{id}/publish", operation_id="publishPolicy", response_model=s.PublishResult)
def publish(
    request: Request, id: PolicyId, body: s.PublishRequest, actor: Actor = Depends(authenticate)
) -> dict[str, Any]:
    tenant = actor.tenant_id
    with authorized(request, actor, "operator") as (conn, ctx):
        brand = _scope(ctx, id)
        d = _load_draft(conn, tenant, brand, body.draft_id, lock=True)
        if d.draft_version != body.candidate_draft_version or d.checksum != body.checksum:
            raise ApiError(
                409,
                "draft_version_conflict",
                "The draft changed since you reviewed it.",
                {"current_draft_version": d.draft_version},
            )
        if checksum(validate_rules(d.rules)) != d.checksum:  # stored rules must match their hash
            raise ApiError(500, "internal_error", "Internal error.")
        cur = _current(conn, tenant, brand, lock=True)  # the CAS: serialises publishers
        if cur.policy_version != body.expected_prior_version:
            raise ApiError(
                409,
                "policy_version_conflict",
                "The live policy changed since you loaded it.",
                {"current_version": cur.policy_version},
            )
        if d.base_policy_version != cur.policy_version:  # Q4: never auto-rebase
            raise ApiError(
                409,
                "draft_version_conflict",
                "The draft is based on an older policy. Create a new draft.",
                {
                    "current_draft_version": d.draft_version,
                    "base_policy_version": d.base_policy_version,
                },
            )
        new = f"v{int(cur.policy_version[1:]) + 1}"
        p = {"t": tenant, "b": brand, "v": new}
        # the pointer's FK needs the version row first; both roll back together
        conn.execute(
            text(
                "INSERT INTO policy_versions (tenant_id, brand_id, policy_version, rules, "
                "checksum, published_by, published_at) VALUES (:t, :b, :v, CAST(:r AS jsonb), "
                ":c, CAST(:a AS uuid), :now)"
            ),
            {
                **p,
                "r": json.dumps(d.rules),
                "c": d.checksum,
                "a": actor.principal_id,
                "now": datetime.now(UTC),  # recorded only, never read by a decision
            },
        )
        conn.execute(
            text(
                "UPDATE policy_pointer SET policy_version = :v, pointer_version = "
                "pointer_version + 1 WHERE tenant_id = :t AND brand_id = :b "
                "AND policy_version = :e"
            ),
            {**p, "e": cur.policy_version},
        )
        audit, published_at = conn.execute(
            text(
                "WITH a AS (INSERT INTO audit_log (tenant_id, actor, action, subject_type, "
                "subject_id, details) VALUES (:t, CAST(:a AS uuid), 'policy.publish', 'policy', "
                ":b, CAST(:det AS jsonb)) RETURNING audit_id) "
                "SELECT (SELECT audit_id FROM a), published_at FROM policy_versions "
                "WHERE tenant_id = :t AND brand_id = :b AND policy_version = :v"
            ),
            {
                **p,
                "a": actor.principal_id,
                "det": json.dumps(
                    {
                        "prior_version": cur.policy_version,
                        "new_version": new,
                        "draft_id": body.draft_id,
                        "draft_version": d.draft_version,
                        "checksum": d.checksum,
                        "reason": body.reason,
                    }
                ),
            },
        ).one()
    return {
        "policy_version": new,
        "previous_version": cur.policy_version,
        "published_at": published_at,
        "audit_id": str(audit),
    }
