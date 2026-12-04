from datetime import datetime, timedelta

import pytest
from tl_decision.evaluate import evaluate
from tl_decision.types import (
    Completeness,
    ReadinessStatus,
    ReasonCode,
    Restriction,
)

pytestmark = pytest.mark.ac("AC-01")
ts = datetime.fromisoformat
R, FS, FI, EM, CD = (
    ReasonCode.RESTRICTION_ACTIVE,
    ReasonCode.FEED_STALE,
    ReasonCode.FEED_INCOMPLETE,
    ReasonCode.EVIDENCE_MISSING,
    ReasonCode.COOLDOWN_ACTIVE,
)
OPEN = Restriction("r", ts("2025-12-01T00:00:00Z"), None)


def test_clear_provider_is_eligible(mk) -> None:  # type: ignore[no-untyped-def]
    r = evaluate(mk()).readiness
    assert (r.status, r.reason_codes, r.reevaluate_at) == (ReadinessStatus.eligible, (), None)


def test_restriction_beats_unknown_feed_and_cooldown(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    touch = mkev("dt", "digital_touch", "2026-01-05T10:00:00Z")
    out = evaluate(mk(restrictions=(OPEN,), completeness=Completeness.unknown, revisions=(touch,)))
    assert out.readiness.status == ReadinessStatus.blocked
    assert out.readiness.reason_codes == (R,)
    assert out.readiness.reevaluate_at is None


def test_restriction_ends_exactly_at_ends_at(mk) -> None:  # type: ignore[no-untyped-def]
    r = Restriction("r", ts("2025-12-01T00:00:00Z"), ts("2026-01-05T12:00:00Z"))
    assert evaluate(mk(restrictions=(r,))).readiness.status == ReadinessStatus.eligible
    before = mk(
        restrictions=(r,), eval_time=ts("2026-01-05T11:59:59Z"), as_of=ts("2026-01-05T12:00:00Z")
    )
    out = evaluate(before).readiness
    assert (out.status, out.reevaluate_at) == (ReadinessStatus.blocked, ts("2026-01-05T12:00:00Z"))


@pytest.mark.parametrize("c", [Completeness.unknown, Completeness.incomplete])
def test_incomplete_feed_needs_review(mk, c) -> None:  # type: ignore[no-untyped-def]
    r = evaluate(mk(completeness=c)).readiness
    assert (r.status, r.reason_codes) == (ReadinessStatus.needs_review, (FI,))


def test_stale_boundary(mk) -> None:  # type: ignore[no-untyped-def]
    assert (
        evaluate(mk(sync_age=timedelta(minutes=1440))).readiness.status == ReadinessStatus.eligible
    )
    r = evaluate(mk(sync_age=timedelta(minutes=1441))).readiness
    assert (r.status, r.reason_codes) == (ReadinessStatus.needs_review, (FS,))


def test_stale_beats_cooldown(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    touch = mkev("dt", "digital_touch", "2026-01-05T10:00:00Z")
    r = evaluate(mk(sync_age=timedelta(minutes=1441), revisions=(touch,))).readiness
    assert (r.status, r.reason_codes, r.reevaluate_at) == (
        ReadinessStatus.needs_review,
        (FS,),
        None,
    )


def test_missing_plan_needs_review_and_coverage_gap_missing(mk) -> None:  # type: ignore[no-untyped-def]
    out = evaluate(mk(plan=None))
    assert (out.readiness.status, out.readiness.reason_codes) == (
        ReadinessStatus.needs_review,
        (EM,),
    )
    assert out.features.coverage_gap_bp is None
    assert out.breakdown is None


def test_unknown_feed_infers_no_follow_up_value(mk) -> None:  # type: ignore[no-untyped-def]
    out = evaluate(mk(completeness=Completeness.unknown))
    assert out.features.follow_up_due_bp is None
    assert out.features.interest_bp is None


def test_touch_unknown_at_cut_is_ignored(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    touch = mkev("dt", "digital_touch", "2026-01-06T10:00:00Z", known_at="2026-01-06T10:10:00Z")
    kw = {"as_of": ts("2026-01-05T12:00:00Z"), "eval_time": ts("2026-01-06T10:15:00Z")}
    assert evaluate(
        mk(revisions=(touch,), known_cut=ts("2026-01-06T10:05:00Z"), **kw)
    ).readiness.status == (ReadinessStatus.eligible)
    assert evaluate(mk(revisions=(touch,), **kw)).readiness.status == ReadinessStatus.blocked


def test_touch_after_eval_time_is_ignored(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    touch = mkev("dt", "digital_touch", "2026-01-06T10:00:00Z", known_at="2026-01-05T09:00:00Z")
    assert evaluate(mk(revisions=(touch,))).readiness.status == ReadinessStatus.eligible


def test_latest_touch_wins(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    old = mkev("a", "digital_touch", "2026-01-05T08:00:00Z")
    new = mkev("b", "digital_touch", "2026-01-06T10:00:00Z")
    r = evaluate(mk(revisions=(old, new), eval_time=ts("2026-01-06T10:15:00Z"))).readiness
    assert r.reevaluate_at == ts("2026-01-08T10:00:00Z")
    assert r.evidence_refs[0].event_id == "b"


def test_naive_datetime_rejected(mk) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError):
        mk(eval_time=datetime(2026, 1, 5, 12, 0))


def test_overlapping_restrictions_reevaluate_after_the_last_ends(mk) -> None:  # type: ignore[no-untyped-def]
    a = Restriction("a", ts("2025-12-01T00:00:00Z"), ts("2026-01-06T00:00:00Z"))
    b = Restriction("b", ts("2025-12-01T00:00:00Z"), ts("2026-01-07T00:00:00Z"))
    assert evaluate(mk(restrictions=(a, b))).readiness.reevaluate_at == ts("2026-01-07T00:00:00Z")
    assert evaluate(mk(restrictions=(a, OPEN))).readiness.reevaluate_at is None
