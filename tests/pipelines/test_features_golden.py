# ruff: noqa: E501
"""AC-03 (pipeline side): late corrections and tombstones follow the known cut, through the real
DuckDB and DataFusion engines on the parity fixture (hand-calculated literals)."""

from datetime import UTC, datetime

import pytest
from tl_pipelines.audit import run_datafusion
from tl_pipelines.features import run_duckdb

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-03")]


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def engines(v):
    return run_duckdb(v), run_datafusion(
        v.events,
        v.population,
        as_of=utc(2026, 1, 5, 12),
        known_through=datetime.fromisoformat(v.manifest.known_through.replace("Z", "+00:00")),
        window_days=14,
        qualifying=["digital_touch"],
    )


@pytest.mark.parametrize(
    "cut, p1042, p1043",
    [
        # E1 rev 2 (moves E1 out of the window) is known 2026-01-05T09:00; before it E1 counts
        ("2026-01-05T08:00:00Z", (3, utc(2025, 12, 31, 10, 0)), (1, utc(2025, 12, 22, 12, 0))),
        ("2026-01-05T09:00:00Z", (2, utc(2025, 12, 31, 10, 0)), (1, utc(2025, 12, 22, 12, 0))),
        # E5 tombstone is known 2026-01-04T08:00; one minute earlier E5 still counts
        ("2026-01-04T07:59:00Z", (3, utc(2025, 12, 31, 10, 0)), (2, utc(2026, 1, 1, 8, 0))),
    ],
)
def test_late_correction_and_tombstone_follow_the_known_cut(run_export, cut, p1042, p1043):
    v = run_export(known_through=cut).validate()
    for agg in (engines(v)[0].agg, engines(v)[1].agg):
        assert agg[1042] == p1042 and agg[1043] == p1043
