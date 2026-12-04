from datetime import datetime

import pytest
from tl_decision.ranking import rank_rows
from tl_decision.types import RankedRow, ReadinessStatus

ts = datetime.fromisoformat
pytestmark = pytest.mark.ac("AC-03")


def rows_for(golden, tenant, territory):  # type: ignore[no-untyped-def]
    t = golden.doc["tenants"][tenant]
    return [e for e in t["expected"] if e["territory"] == territory]


@pytest.mark.parametrize(
    ("tenant", "territory"),
    [
        ("t-north", "north-1"),
        ("t-north", "north-2"),
        ("t-south", "south-1"),
        ("t-south", "south-2"),
    ],
)
def test_golden_features_scores_and_ranks(golden, tenant, territory) -> None:  # type: ignore[no-untyped-def]
    ranked_in = []
    for exp in rows_for(golden, tenant, territory):
        out = golden.evaluate(tenant, exp["provider"])
        f = out.features
        assert (f.interest_bp, f.follow_up_due_bp, f.coverage_gap_bp) == (
            exp["interest"],
            exp["follow_up_due"],
            exp["coverage_gap"],
        ), exp["provider"]
        assert out.readiness.status == ReadinessStatus(exp["status"])
        assert [str(c) for c in out.readiness.reason_codes] == exp.get("reasons", [])
        if out.breakdown:
            assert (out.breakdown.raw_micro, out.breakdown.index) == (
                exp["raw_micro"],
                exp["score"],
            )
        else:
            assert exp["score"] is None
        ranked_in.append(
            RankedRow(
                exp["provider"],
                out.readiness.status,
                out.breakdown.index if out.breakdown else None,
            )
        )
    got = {r.provider_id: r.rank for r in rank_rows(ranked_in)}
    assert got == {e["provider"]: e["rank"] for e in rows_for(golden, tenant, territory)}


def test_golden_1042_in_both_tenants_is_isolated(golden) -> None:  # type: ignore[no-untyped-def]
    assert golden.evaluate("t-north", 1042).breakdown.index == 73  # type: ignore[union-attr]
    assert golden.evaluate("t-south", 1042).breakdown.index == 66  # type: ignore[union-attr]
    # south has no digital touch, so it stays eligible at the Tuesday cut
    south = golden.evaluate("t-south", 1042, cut=ts("2026-01-06T10:15:00Z"))
    assert south.readiness.status == ReadinessStatus.eligible


def test_golden_mon_to_fri_cuts(golden) -> None:  # type: ignore[no-untyped-def]
    for row in golden.doc["timeline_1042_north"]:
        out = golden.evaluate("t-north", 1042, cut=ts(row["cut"]), policy=row["policy"])
        r = out.readiness
        assert r.status == ReadinessStatus(row["status"]), row
        assert [str(c) for c in r.reason_codes] == row["reasons"], row
        want = ts(row["reevaluate_at"]) if row["reevaluate_at"] else None
        assert r.reevaluate_at == want, row
        assert [e.event_id for e in r.evidence_refs] == (
            [row["evidence"]] if "evidence" in row else []
        )
        f = out.features  # features stay anchored at the Monday as_of
        assert (f.interest_bp, f.follow_up_due_bp, f.coverage_gap_bp) == (8000, 5000, 10000)


def test_golden_stale_source_case(golden) -> None:  # type: ignore[no-untyped-def]
    case = golden.doc["stale_case"]
    for exp in case["expected"]:
        r = golden.evaluate("t-north", exp["provider"], cut=ts(case["cut"])).readiness
        assert r.status == ReadinessStatus(exp["status"]), exp
        assert [str(c) for c in r.reason_codes] == exp["reasons"]
        assert r.reevaluate_at is None
