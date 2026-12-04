"""`/v1` routes (doc 04 section 7). Every handler: authenticate -> tenant txn -> membership ->
role (403) -> scope (404) -> work. No scorer call happens inside a database transaction."""

import hashlib
import json
import uuid
from collections.abc import Mapping
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy import text
from tl_decision.types import Evaluation, ReadinessStatus
from tl_platform.db import tenant_tx
from tl_platform.facts import Context, evaluate_at, load_context, load_facts
from tl_platform.ports import ScorerTimeout, ScorerUnavailable

from tl_api import schemas as s
from tl_api.auth import Actor, authenticate, authorize, authorized
from tl_api.errors import ERRORS, ApiError, not_found

router = APIRouter(prefix="/v1", dependencies=[Depends(authenticate)], responses=ERRORS)
SORT = "score_desc_provider_asc"
SPECIALTY = r"^[A-Za-z0-9 &/-]{1,64}$"
PAGE = 50


def eval_time(request: Request) -> datetime:
    """Server clock, or X-Eval-Time where demo controls are on (doc 04 section 1)."""
    st = request.app.state
    h = request.headers.get("x-eval-time")
    if h is None:
        return st.clock.now()  # type: ignore[no-any-return]
    bad = ApiError(400, "invalid_request", "Invalid X-Eval-Time.", {"field": "X-Eval-Time"})
    if not st.controls:
        raise bad
    try:
        t = datetime.fromisoformat(h)
    except ValueError:
        raise bad from None
    if t.tzinfo is None or t.utcoffset() != timedelta(0):
        raise bad
    return t.astimezone(UTC)


def _readiness(ev: Evaluation, at: datetime) -> dict[str, Any]:
    r = ev.readiness
    return {
        "status": r.status.value,
        "reasons": [c.value for c in r.reason_codes],
        "evaluated_at": at,
        "until": r.reevaluate_at,
        "source": "recorded",
    }


def _evidence(ev: Evaluation) -> list[dict[str, Any]]:
    return [
        {
            "id": e.event_id,
            "label": e.kind.replace("_", " ").capitalize(),
            "kind": e.kind,
            "occurred_at": e.occurred_at,
            "known_at": e.known_at,
            "source": "crm_export",
        }
        for e in ev.readiness.evidence_refs
    ]


def _snapshot(conn: Any, tenant: str, sid: str, territory: str | None = None) -> Any:
    """Published snapshot row, or 410 snapshot_removed (restart href is added by the caller).
    `generation` is the pointer generation while the snapshot is live (it moves on rollback),
    else the snapshot's own creation sequence."""
    row = conn.execute(
        text(
            "SELECT s.snapshot_id::text, s.brand_id, s.territory_id, s.as_of, s.policy_version, "
            "s.model_version, s.feature_version, s.decision_version, "
            "coalesce(p.generation, s.generation) AS generation FROM snapshots s "
            "LEFT JOIN snapshot_pointer p ON p.tenant_id = s.tenant_id AND p.brand_id = s.brand_id "
            "AND p.territory_id = s.territory_id AND p.snapshot_id = s.snapshot_id "
            "WHERE s.tenant_id = :t AND s.snapshot_id = CAST(:s AS uuid) "
            "AND s.status = 'published' "
            "AND (CAST(:r AS text) IS NULL OR s.territory_id = :r)"
        ),
        {"t": tenant, "s": sid, "r": territory},
    ).first()
    if row is None:
        raise ApiError(410, "snapshot_removed", "The snapshot is no longer available.")
    return row


def _ref(request: Request, snap: Any, tenant: str) -> str:
    return request.app.state.keys.sign(  # type: ignore[no-any-return]
        {"v": 1, "typ": "snap", "s": snap.snapshot_id, "t": tenant, "r": snap.territory_id}
    )


def _open_ref(request: Request, ref: str, tenant: str) -> dict[str, Any]:
    tok = request.app.state.keys.verify(ref)
    if tok is None or tok.get("typ") != "snap" or tok.get("t") != tenant:
        raise ApiError(400, "invalid_request", "Invalid snapshot_ref.", {"field": "snapshot_ref"})
    return tok  # type: ignore[no-any-return]


@router.get("/me", operation_id="getMe", response_model=s.Me)
def get_me(request: Request, actor: Actor = Depends(authenticate)) -> dict[str, Any]:
    with authorized(request, actor) as (conn, ctx):
        if not ctx.roles:
            raise ApiError(403, "forbidden", "Not allowed.", {"required_role": "rep"})
        t = actor.tenant_id
        names = conn.execute(
            text(
                "SELECT t.name, b.name FROM tenants t JOIN brands b ON b.tenant_id = t.id "
                "WHERE t.id = :t AND b.brand_id = :b"
            ),
            {"t": t, "b": ctx.brand_id},
        ).one()
        pol = conn.execute(
            text(
                "SELECT policy_version FROM policy_pointer WHERE tenant_id = :t AND brand_id = :b"
            ),
            {"t": t, "b": ctx.brand_id},
        ).scalar()
        flags: dict[str, str] = dict(
            conn.execute(
                text("SELECT flag, value FROM feature_flags WHERE tenant_id = :t"), {"t": t}
            ).all()
        )
        terrs = []
        for r in conn.execute(
            text(
                "SELECT t.territory_id, t.name, p.snapshot_id::text FROM territories t "
                "LEFT JOIN snapshot_pointer p ON p.tenant_id = t.tenant_id "
                "AND p.territory_id = t.territory_id WHERE t.tenant_id = :t "
                "AND t.territory_id = ANY(:ids) ORDER BY t.territory_id"
            ),
            {"t": t, "ids": sorted(ctx.territories)},
        ).all():
            snap = None
            if r[2]:
                sn = _snapshot(conn, t, r[2])
                snap = {
                    "ref": _ref(request, sn, t),
                    "as_of": sn.as_of,
                    "policy_version": sn.policy_version,
                    "generation": sn.generation,
                }
            terrs.append({"id": r[0], "name": r[1], "snapshot": snap})
    return {
        "principal": {"id": actor.principal_id, "display_name": actor.subject},
        "auth_mode": actor.auth_mode,
        "tenant": {"id": t, "name": names[0], "brand": names[1]},
        "roles": sorted(ctx.roles),
        "territories": terrs,
        "active_policy_version": pol,
        "features": {f: flags.get(f, "off") for f in ("preview_cache", "challenger", "briefing")},
    }


@router.get(
    "/territories/{territory_id}/recommendations",
    operation_id="listRecommendations",
    response_model=s.RecommendationList,
)
def list_recommendations(
    request: Request,
    territory_id: Annotated[str, Path(max_length=64)],
    specialty: Annotated[
        list[Annotated[str, Query(pattern=SPECIALTY)]] | None, Query(max_length=10)
    ] = None,
    limit: Annotated[int, Query(ge=1, le=PAGE)] = PAGE,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    actor: Actor = Depends(authenticate),
) -> dict[str, Any]:
    st = request.app.state
    specs = sorted({x.strip().casefold() for x in specialty or []})
    if "" in specs:
        raise ApiError(
            422,
            "validation_error",
            "Invalid request.",
            {"fields": [{"loc": ["query", "specialty"], "msg": "empty"}]},
        )
    fh = hashlib.sha256(
        json.dumps({"specialty": specs}, separators=(",", ":")).encode()
    ).hexdigest()
    restart = {
        "restart": {
            "href": f"/v1/territories/{territory_id}/recommendations"
            + (f"?{urlencode([('specialty', x) for x in specs])}" if specs else "")
        }
    }
    tenant = actor.tenant_id
    with authorized(request, actor, "rep", "operator") as (conn, ctx):
        authorize(ctx, territory_id)
        now = st.clock.now()
        last: list[int] | None = None
        sid: Any
        if cursor:
            c = st.keys.verify(cursor)
            try:
                assert c is not None and c["v"] == 1
                assert (c["t"], c["r"], c["p"], c["sort"], c["f"]) == (
                    tenant,
                    territory_id,
                    actor.principal_id,
                    SORT,
                    fh,
                )
                sid, last, exp = str(c["s"]), [int(c["l"][0]), int(c["l"][1])], float(c["exp"])
            except (AssertionError, KeyError, TypeError, ValueError, IndexError):
                raise ApiError(400, "cursor_invalid", "Cursor is not valid.") from None
            if exp + 5 < now.timestamp():  # 5 s skew allowance, cursors only (doc 04)
                raise ApiError(410, "cursor_expired", "Cursor expired.", restart)
        else:
            sid = conn.execute(
                text(
                    "SELECT snapshot_id::text FROM snapshot_pointer WHERE tenant_id = :t "
                    "AND territory_id = :r"
                ),
                {"t": tenant, "r": territory_id},
            ).scalar()
            if sid is None:
                raise not_found()
        try:
            snap = _snapshot(conn, tenant, sid, territory_id)
        except ApiError as e:
            raise ApiError(e.status, e.code, e.message, restart) from None
        rows = conn.execute(
            text(
                "SELECT r.rank, r.provider_id, p.display_name, r.specialty, r.score "
                "FROM snapshot_rows r JOIN providers p ON p.tenant_id = r.tenant_id "
                "AND p.provider_id = r.provider_id WHERE r.tenant_id = :t AND r.snapshot_id = "
                "CAST(:s AS uuid) AND r.territory_id = :r AND r.rank IS NOT NULL "
                "AND (CAST(:specs AS text[]) IS NULL OR lower(r.specialty) = ANY(:specs)) "
                "AND (CAST(:ls AS int) IS NULL OR r.score < :ls "
                "OR (r.score = :ls AND r.provider_id > :lp)) "
                "ORDER BY r.score DESC, r.provider_id ASC LIMIT :n"
            ),
            {
                "t": tenant,
                "s": sid,
                "r": territory_id,
                "specs": specs or None,
                "ls": last[0] if last else None,
                "lp": last[1] if last else None,
                "n": limit + 1,
            },
        ).all()
        page = rows[:limit]
        et = eval_time(request)
        cx = load_context(conn, tenant, snap.brand_id)
        facts = load_facts(conn, tenant, cx, territory_id, [r.provider_id for r in page], et)
        items = [
            {
                "rank": r.rank,
                "provider_id": r.provider_id,
                "name": r.display_name,
                "specialty": r.specialty,
                "score": r.score,
                "current_readiness": _readiness(
                    evaluate_at(tenant, cx, facts[r.provider_id], snap.as_of.astimezone(UTC), et),
                    et,
                ),
            }
            for r in page
        ]
    nxt = None
    if len(rows) > limit:
        tail = page[-1]
        nxt = st.keys.sign(
            {
                "v": 1,
                "iat": int(now.timestamp()),
                "exp": int(now.timestamp()) + st.settings.cursor_ttl_seconds,
                "t": tenant,
                "r": territory_id,
                "p": actor.principal_id,
                "s": sid,
                "sort": SORT,
                "f": fh,
                "l": [tail.score, tail.provider_id],
            }
        )
    return {
        "snapshot": {
            "id": snap.snapshot_id,
            "ref": _ref(request, snap, tenant),
            "as_of": snap.as_of,
            "policy_version": snap.policy_version,
            "model_version": snap.model_version,
            "generation": snap.generation,
        },
        "items": items,
        "next_cursor": nxt,
        "limit": limit,
    }


@router.get(
    "/providers/{provider_id}/recommendation-detail",
    operation_id="getRecommendationDetail",
    response_model=s.RecommendationDetail,
)
def recommendation_detail(
    request: Request,
    provider_id: int,
    snapshot_ref: Annotated[str, Query(min_length=1, max_length=256)],
    actor: Actor = Depends(authenticate),
) -> dict[str, Any]:
    tenant = actor.tenant_id
    with authorized(request, actor, "rep", "operator") as (conn, ctx):
        tok = _open_ref(request, snapshot_ref, tenant)
        authorize(ctx, tok["r"])
        snap = _snapshot(conn, tenant, tok["s"], tok["r"])
        row = conn.execute(
            text(
                "SELECT r.rank, r.score, r.evidence, p.display_name, p.specialty "
                "FROM snapshot_rows r JOIN providers p ON p.tenant_id = r.tenant_id "
                "AND p.provider_id = r.provider_id WHERE r.tenant_id = :t "
                "AND r.snapshot_id = CAST(:s AS uuid) AND r.provider_id = :p"
            ),
            {"t": tenant, "s": tok["s"], "p": provider_id},
        ).first()
        if row is None:
            raise not_found()
        cx = load_context(conn, tenant, snap.brand_id)
        et = eval_time(request)
        facts = load_facts(conn, tenant, cx, tok["r"], [provider_id], et)
        ev = evaluate_at(tenant, cx, facts[provider_id], snap.as_of.astimezone(UTC), et)
        last = conn.execute(
            text(
                "SELECT d.decision_id::text, COALESCE(o.state, 'deferred'), "
                "COALESCE(o.updated_at, d.recorded_at) FROM decisions d LEFT JOIN outbox o ON "
                "o.tenant_id = d.tenant_id AND o.decision_id = d.decision_id AND "
                "o.operation_type = 'crm_note' WHERE d.tenant_id = :t AND d.provider_id = :p "
                "AND d.territory_id = :r ORDER BY d.recorded_at DESC LIMIT 1"
            ),
            {"t": tenant, "p": provider_id, "r": tok["r"]},
        ).first()
    return {
        "provider": {"id": provider_id, "name": row.display_name, "specialty": row.specialty},
        "snapshot": {
            "as_of": snap.as_of,
            "policy_version": snap.policy_version,
            "feature_version": snap.feature_version,
            "decision_version": snap.decision_version,
            "model_version": snap.model_version,
            "generation": snap.generation,
        },
        "rank": row.rank,
        "score": row.score,
        "contributions": row.evidence["contributions"],
        "evidence": [
            {
                "id": e["id"],
                "label": e["kind"].replace("_", " ").capitalize(),
                "kind": e["kind"],
                "occurred_at": e["occurred_at"],
                "known_at": e["known_at"],
                "source": "crm_export",
            }
            for e in row.evidence["refs"]
        ],
        "coverage": row.evidence["coverage"],
        "latest_readiness": {
            "status": ev.readiness.status.value,
            "reasons": [c.value for c in ev.readiness.reason_codes],
            "recorded_at": et,
            "policy_version": cx.policy_version,
        },
        "delivery": {"decision_id": last[0], "state": last[1], "updated_at": last[2]}
        if last
        else None,
    }


def call_scorer(request: Request, features: Mapping[str, int | None]) -> dict[str, Any]:
    """Scorer behind a deadline (doc 04 section 8.3). Raises ScorerTimeout/ScorerUnavailable;
    SCORER_FAULT (never set in production, Settings refuses it) injects either failure."""
    st = request.app.state
    if st.settings.scorer_fault == "timeout":
        raise ScorerTimeout("injected")
    if st.settings.scorer_fault == "unavailable":
        raise ScorerUnavailable("injected")
    fut = st.pool.submit(st.scorer.score, {"schema_version": 1, "features": dict(features)})
    try:
        out: dict[str, Any] = fut.result(timeout=st.settings.scorer_timeout_ms / 1000)
    except FutureTimeout:
        raise ScorerTimeout("deadline") from None
    ok = (
        out.get("schema_version") == 1
        and out.get("model_version") == "baseline-1"
        and isinstance(out.get("index"), int)
        and len(out.get("contributions") or []) == 3
    )
    if not ok:
        raise ScorerUnavailable("invalid response")
    return out


@router.post(
    "/providers/{provider_id}/decision-preview",
    operation_id="previewDecision",
    response_model=s.PreviewScored | s.PreviewUnavailable,
)
def decision_preview(
    request: Request,
    provider_id: int,
    body: s.PreviewRequest,
    actor: Actor = Depends(authenticate),
) -> dict[str, Any]:
    st = request.app.state
    tenant = actor.tenant_id
    with authorized(request, actor, "rep") as (conn, ctx):
        authorize(ctx, body.territory_id)
        tok = _open_ref(request, body.snapshot_ref, tenant)
        if tok["r"] != body.territory_id:
            raise ApiError(
                400, "invalid_request", "Invalid snapshot_ref.", {"field": "snapshot_ref"}
            )
        snap = _snapshot(conn, tenant, tok["s"], body.territory_id)
        row = conn.execute(
            text(
                "SELECT rank, score FROM snapshot_rows WHERE tenant_id = :t "
                "AND snapshot_id = CAST(:s AS uuid) AND provider_id = :p"
            ),
            {"t": tenant, "s": tok["s"], "p": provider_id},
        ).first()
        if row is None:
            raise not_found()
        cx: Context = load_context(conn, tenant, snap.brand_id)
        et = eval_time(request)
        facts = load_facts(conn, tenant, cx, body.territory_id, [provider_id], et)
        ev = evaluate_at(tenant, cx, facts[provider_id], snap.as_of.astimezone(UTC), et)
        state_version = (
            conn.execute(
                text(
                    "SELECT state_version FROM provider_state WHERE tenant_id = :t "
                    "AND brand_id = :b AND provider_id = :p"
                ),
                {"t": tenant, "b": snap.brand_id, "p": provider_id},
            ).scalar()
            or 0
        )
    readiness = _readiness(ev, et)
    hist: dict[str, Any] = {"snapshot_as_of": snap.as_of, "rank": row.rank, "score": row.score}
    now = st.clock.now()
    scored: dict[str, Any] | None = None
    if ev.readiness.status == ReadinessStatus.eligible:  # only eligible rows need a score
        f = ev.features
        try:
            scored = call_scorer(
                request,
                {
                    "interest_bp": f.interest_bp,
                    "follow_up_due_bp": f.follow_up_due_bp,
                    "coverage_gap_bp": f.coverage_gap_bp,
                },
            )
        except ScorerUnavailable as e:
            code = "SCORER_TIMEOUT" if isinstance(e, ScorerTimeout) else "SCORER_UNAVAILABLE"
            return {
                "status": "score_unavailable",
                "reasons": [code],
                "preview_ref": None,
                "can_prioritize": False,
                "evaluated_at": now,
                "historical_context": {**hist, "latest_readiness": readiness},
            }
    contributions = [
        {
            "feature": c["feature"],
            "feature_bp": c["value_bp"],
            "weight_bp": c["weight_bp"],
            "weighted": c["micro"],
        }
        for c in (scored["contributions"] if scored else [])
    ]
    evidence = _evidence(ev)
    pid = str(uuid.uuid4())
    expires = now + timedelta(seconds=st.settings.preview_ttl_seconds)
    status = ev.readiness.status.value
    reasons = [c.value for c in ev.readiness.reason_codes]
    fresh = (
        cx.last_sync + timedelta(minutes=cx.policy.freshness_max_age_minutes)
        if cx.last_sync
        else None
    )
    with tenant_tx(st.engine, tenant) as conn:  # txn 2: the scorer is already done
        conn.execute(
            text(
                "INSERT INTO previews (tenant_id, preview_id, actor_id, provider_id, territory_id, "
                "snapshot_id, snapshot_row, as_of, eval_time, known_cut, status, inputs, outcome, "
                "policy_version, model_version, feature_version, decision_version, "
                "provider_state_version, feed_checkpoint_id, freshness_expires_at, "
                "rule_valid_until, expires_at) VALUES (:t, CAST(:id AS uuid), "
                "CAST(:a AS uuid), :p, :r, CAST(:s AS uuid), :rk, :as_of, :et, :et, :st, "
                "CAST(:inp AS jsonb), CAST(:out AS jsonb), :pv, 'baseline-1', :fv, :dv, :sv, "
                "CAST(:fc AS uuid), :fr, :ru, :ex)"
            ),
            {
                "t": tenant,
                "id": pid,
                "a": actor.principal_id,
                "p": provider_id,
                "r": body.territory_id,
                "s": snap.snapshot_id,
                "rk": row.rank,
                "as_of": snap.as_of,
                "et": et,
                "st": status,
                "pv": cx.policy_version,
                "fv": ev.versions.feature_version,
                "dv": ev.versions.decision_version,
                "sv": state_version,
                "fc": cx.feed_checkpoint_id,
                "fr": fresh,
                "ru": ev.readiness.reevaluate_at,
                "ex": expires,
                "inp": json.dumps(
                    {
                        "features": asdict(ev.features),
                        "policy_checksum": ev.versions.policy_checksum,
                    }
                ),
                "out": json.dumps(
                    {
                        "readiness": status,
                        "reasons": reasons,
                        "score": scored["index"] if scored else None,
                        "evidence_ids": [e["id"] for e in evidence],
                    }
                ),
            },
        )
    ref = st.keys.sign(
        {
            "v": 1,
            "typ": "preview",
            "i": pid,
            "t": tenant,
            "p": actor.principal_id,
            "r": body.territory_id,
            "d": provider_id,
        }
    )
    return {
        "status": status,
        "preview_ref": ref,
        "expires_at": expires,
        "eval_time": et,
        "known_cut": et,
        "reasons": reasons,
        "reevaluate_at": ev.readiness.reevaluate_at,
        "evidence": evidence,
        "contributions": contributions,
        "versions": {
            "policy_version": cx.policy_version,
            "model_version": "baseline-1",
            "feature_version": ev.versions.feature_version,
            "decision_version": ev.versions.decision_version,
        },
        "scorer": {"mode": st.settings.scorer_mode},
        "can_prioritize": status == "eligible",
        "historical_context": hist,
    }
