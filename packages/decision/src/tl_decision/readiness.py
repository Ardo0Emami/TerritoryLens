from datetime import datetime, timedelta

from tl_decision.features import plan_valid_at
from tl_decision.policy import PolicyRules
from tl_decision.types import (
    Completeness,
    EventRevision,
    EvidenceRef,
    ProviderFacts,
    Readiness,
    ReadinessStatus,
    ReasonCode,
    require_utc,
)


def _ref(e: EventRevision) -> EvidenceRef:
    assert e.occurred_at is not None
    return EvidenceRef(e.kind, e.event_id, e.revision, e.occurred_at, e.known_at)


def evaluate_readiness(
    facts: ProviderFacts,
    events: list[EventRevision],
    eval_time: datetime,
    as_of: datetime,
    policy: PolicyRules,
) -> Readiness:
    """Short-circuit order: restriction, feed, evidence, cooldown. `events` are resolved."""
    require_utc(eval_time, as_of)
    blocked = ReadinessStatus.blocked
    review = ReadinessStatus.needs_review

    active = [
        r
        for r in facts.restrictions
        if r.starts_at <= eval_time and (r.ends_at is None or eval_time < r.ends_at)
    ]
    if active:
        # blocked until the last active restriction ends; open-ended means no re-evaluation time
        ends = [r.ends_at for r in active]
        until = None if None in ends else max(e for e in ends if e is not None)
        return Readiness(blocked, (ReasonCode.RESTRICTION_ACTIVE,), (), until)

    codes: list[ReasonCode] = []
    if facts.feed.completeness != Completeness.complete:
        codes.append(ReasonCode.FEED_INCOMPLETE)
    last = facts.feed.last_validated_sync_at
    if last is None or eval_time - last > timedelta(minutes=policy.freshness_max_age_minutes):
        codes.append(ReasonCode.FEED_STALE)
    if codes:
        return Readiness(review, tuple(codes), (), None)

    if plan_valid_at(facts.plan, as_of) is None:
        return Readiness(review, (ReasonCode.EVIDENCE_MISSING,), (), None)

    touches = [
        e
        for e in events
        if e.kind == "digital_touch" and e.occurred_at is not None and e.occurred_at <= eval_time
    ]
    if touches:
        latest = max(touches, key=lambda e: e.occurred_at or eval_time)
        assert latest.occurred_at is not None
        until = latest.occurred_at + timedelta(hours=policy.cooldown_hours)
        if eval_time < until:
            return Readiness(blocked, (ReasonCode.COOLDOWN_ACTIVE,), (_ref(latest),), until)
    return Readiness(ReadinessStatus.eligible, (), (), None)
