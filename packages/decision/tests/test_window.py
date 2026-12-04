from datetime import datetime, timedelta

import pytest
from tl_decision.errors import ConflictingRevisionError, InvalidEventError
from tl_decision.evaluate import evaluate
from tl_decision.replay import resolve_events

pytestmark = pytest.mark.ac("AC-03")
ts = datetime.fromisoformat
AS_OF = ts("2026-01-05T12:00:00Z")


def interest(mk, revs, **kw):  # type: ignore[no-untyped-def]
    return evaluate(mk(revisions=tuple(revs), **kw)).features.interest_bp


@pytest.mark.parametrize(
    ("occurred", "bp"),
    [
        ("2025-12-22T12:00:00Z", 2000),  # lower edge in
        ("2025-12-22T11:59:59.999999Z", 0),  # 1us below
        ("2026-01-05T11:59:59.999999Z", 2000),  # last instant in
        ("2026-01-05T12:00:00Z", 0),  # upper edge out
    ],
)
def test_window_edges(mk, mkev, occurred, bp) -> None:  # type: ignore[no-untyped-def]
    e = mkev("e", "inbound_response", occurred, known_at="2025-12-01T00:00:00Z")
    assert interest(mk, [e]) == bp


def test_visibility_at_known_cut(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    e = mkev("e", "inbound_response", "2026-01-05T11:59:59Z", known_at="2026-01-05T12:00:00Z")
    assert interest(mk, [e]) == 2000
    assert interest(mk, [e], known_cut=AS_OF - timedelta(microseconds=1)) == 0


def test_late_known_event_changes_replay(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    base = [
        mkev("a", "inbound_response", "2025-12-29T09:00:00Z"),
        mkev("b", "inbound_response", "2025-12-31T09:00:00Z"),
        mkev("c", "inbound_response", "2026-01-02T09:00:00Z"),
        mkev("d", "inbound_response", "2026-01-04T09:00:00Z"),
        mkev("o", "outreach_completed", "2026-01-02T00:00:00Z"),
    ]
    late = mkev("l", "inbound_response", "2026-01-04T18:00:00Z", known_at="2026-01-05T12:00:01Z")
    before = evaluate(mk(revisions=(*base, late)))
    after = evaluate(mk(revisions=(*base, late), known_cut=ts("2026-01-05T12:00:01Z")))
    assert (before.features.interest_bp, before.breakdown.index) == (8000, 73)  # type: ignore[union-attr]
    assert after.features.interest_bp == 10000
    assert (after.breakdown.raw_micro, after.breakdown.index) == (82_500_000, 83)  # type: ignore[union-attr]


def test_correction_moves_event_in_only_once_known(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    r1 = mkev("b", "inbound_response", "2025-12-21T10:00:00Z")
    r2 = mkev(
        "b", "inbound_response", "2025-12-23T10:00:00Z", revision=2, known_at="2026-01-02T09:00:00Z"
    )
    assert interest(mk, [r1, r2]) == 2000
    assert interest(mk, [r1, r2], known_cut=ts("2026-01-02T08:00:00Z")) == 0


def test_correction_moves_event_out(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    r1 = mkev("b", "inbound_response", "2025-12-30T10:00:00Z")
    r2 = mkev(
        "b", "inbound_response", "2025-12-20T10:00:00Z", revision=2, known_at="2026-01-02T09:00:00Z"
    )
    assert interest(mk, [r1, r2]) == 0
    assert interest(mk, [r1, r2], known_cut=ts("2026-01-02T08:00:00Z")) == 2000


def test_tombstone_suppresses_from_its_known_at(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    r1 = mkev("a", "inbound_response", "2026-01-02T10:00:00Z")
    r2 = mkev(
        "a",
        "inbound_response",
        "2026-01-02T10:00:00Z",
        revision=2,
        tombstone=True,
        known_at="2026-01-04T08:00:00Z",
    )
    assert interest(mk, [r1, r2], known_cut=ts("2026-01-04T08:00:00Z")) == 0
    assert interest(mk, [r1, r2], known_cut=ts("2026-01-04T07:59:00Z")) == 2000


def test_higher_revision_wins_even_if_known_earlier(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    r2 = mkev(
        "a", "inbound_response", "2026-01-02T10:00:00Z", revision=2, known_at="2026-01-03T00:00:00Z"
    )
    r1 = mkev(
        "a", "inbound_response", "2025-12-01T10:00:00Z", revision=1, known_at="2026-01-04T00:00:00Z"
    )
    out = resolve_events([r1, r2], ts("2026-01-05T00:00:00Z"))
    assert [(e.event_id, e.revision) for e in out] == [("a", 2)]


def test_duplicate_delivery_counts_once(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    e = mkev("a", "inbound_response", "2026-01-02T10:00:00Z")
    assert interest(mk, [e, e]) == 2000


def test_conflicting_payload_raises(mkev) -> None:  # type: ignore[no-untyped-def]
    a = mkev("a", "inbound_response", "2026-01-02T10:00:00Z")
    b = mkev("a", "inbound_response", "2026-01-02T11:00:00Z")
    with pytest.raises(ConflictingRevisionError):
        resolve_events([a, b], ts("2026-01-05T12:00:00Z"))


def test_missing_occurred_at_raises(mkev) -> None:  # type: ignore[no-untyped-def]
    e = mkev("a", "inbound_response", None, known_at="2026-01-01T00:00:00Z")
    with pytest.raises(InvalidEventError):
        resolve_events([e], ts("2026-01-05T12:00:00Z"))


def test_observed_zero_and_follow_up_rule(mk) -> None:  # type: ignore[no-untyped-def]
    f = evaluate(mk()).features
    assert (f.interest_bp, f.follow_up_due_bp, f.coverage_gap_bp) == (0, 10000, 10000)


def test_plan_reference_rules(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    other = [
        mkev(f"n{i}", "outreach_completed", f"2026-01-0{i}T09:00:00Z", plan_ref=ref)
        for i, ref in ((1, None), (2, "PLAN-OTHER"))
    ]
    out = evaluate(mk(revisions=tuple(other)))
    assert out.coverage.plan_outreach_n == 0
    assert out.coverage.outreach_n == 2
    assert out.features.coverage_gap_bp == 10000
    mine = [
        mkev(f"p{i}", "outreach_completed", f"2025-12-{24 + i}T09:00:00Z", plan_ref="PLAN-7")
        for i in range(4)
    ]
    assert evaluate(mk(revisions=tuple(mine))).features.coverage_gap_bp == 0


def test_clamps(mk, mkev) -> None:  # type: ignore[no-untyped-def]
    edge = mkev("o", "outreach_completed", "2025-12-22T12:00:00Z")
    assert evaluate(mk(revisions=(edge,))).features.follow_up_due_bp == 10000
    five = [
        mkev(f"p{i}", "outreach_completed", f"2025-12-{24 + i}T09:00:00Z", plan_ref="PLAN-7")
        for i in range(5)
    ]
    assert evaluate(mk(revisions=tuple(five))).features.coverage_gap_bp == 0
