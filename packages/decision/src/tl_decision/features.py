from datetime import datetime, timedelta

from tl_decision.rounding import round_half_up
from tl_decision.types import EventRevision, EvidenceCoverage, FeatureVector, PlanAssignment

_DAY_US = 86_400 * 1_000_000
WINDOW = timedelta(days=14)
_FOLLOW_UP_US = 7 * _DAY_US


def _us(td: timedelta) -> int:
    return td // timedelta(microseconds=1)


def plan_valid_at(plan: PlanAssignment | None, at: datetime) -> PlanAssignment | None:
    if plan is None or plan.valid_from > at or (plan.valid_to is not None and at >= plan.valid_to):
        return None
    return plan


def compute_features(
    events: list[EventRevision], plan: PlanAssignment | None, as_of: datetime, complete: bool
) -> tuple[FeatureVector, EvidenceCoverage]:
    """Features f1 over resolved events. `complete` False -> nothing is inferred."""
    start = as_of - WINDOW
    inwin = [e for e in events if e.occurred_at is not None and start <= e.occurred_at < as_of]
    inbound = [e for e in inwin if e.kind == "inbound_response"]
    outreach = [e for e in inwin if e.kind == "outreach_completed"]
    plan = plan_valid_at(plan, as_of)
    plan_out = [e for e in outreach if plan is not None and e.plan_ref == plan.plan_id]
    cov = EvidenceCoverage(
        len(inbound),
        len(outreach),
        len(plan_out),
        plan.target_contacts if plan else None,
        start,
        as_of,
    )
    if not complete:
        return FeatureVector(None, None, None), cov
    interest = round_half_up(min(len(inbound), 5) * 10000, 5)
    if outreach:
        last = max(e.occurred_at for e in outreach if e.occurred_at is not None)
        follow = round_half_up(min(_us(as_of - last), _FOLLOW_UP_US) * 10000, _FOLLOW_UP_US)
    else:
        follow = 10000
    gap = None
    if plan is not None:
        unmet = max(0, plan.target_contacts - len(plan_out))
        gap = round_half_up(unmet * 10000, plan.target_contacts)
    return FeatureVector(interest, min(follow, 10000), gap), cov
