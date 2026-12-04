"""Reads the typed facts the decision core needs (shared by api and worker)."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import Connection, text
from tl_decision.evaluate import evaluate
from tl_decision.policy import PolicyRules, validate_rules
from tl_decision.types import (
    Completeness,
    Evaluation,
    EvaluationInput,
    EventRevision,
    FeedState,
    PlanAssignment,
    ProviderFacts,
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
