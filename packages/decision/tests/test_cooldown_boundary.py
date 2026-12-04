from datetime import datetime

import pytest
from tl_decision.evaluate import evaluate
from tl_decision.types import ReadinessStatus

pytestmark = pytest.mark.ac("AC-01")
ts = datetime.fromisoformat


@pytest.mark.parametrize(
    ("eval_time", "status", "until"),
    [
        ("2026-01-08T09:59:59.999999Z", ReadinessStatus.blocked, "2026-01-08T10:00:00Z"),
        ("2026-01-08T10:00:00Z", ReadinessStatus.eligible, None),
        ("2026-01-08T10:00:00.000001Z", ReadinessStatus.eligible, None),
    ],
)
def test_cooldown_boundary(mk, mkev, eval_time, status, until) -> None:  # type: ignore[no-untyped-def]
    touch = mkev("dt", "digital_touch", "2026-01-06T10:00:00Z")
    r = evaluate(mk(revisions=(touch,), eval_time=ts(eval_time))).readiness
    assert r.status == status
    assert r.reevaluate_at == (ts(until) if until else None)
