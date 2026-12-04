# ruff: noqa: E501
"""AC-13 (engines): DuckDB and DataFusion each equal the hand-calculated parity fixture."""

from datetime import UTC, datetime

import pytest
from tl_pipelines.audit import run_datafusion
from tl_pipelines.features import run_duckdb
from tl_pipelines.parity import compare

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-13")]


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


# hand-calculated, doc 08: provider -> (eligible_event_count, latest_touch_at)
EXPECTED = {
    1042: (2, utc(2025, 12, 31, 10, 0)),
    1043: (1, utc(2025, 12, 22, 12, 0)),
    1044: (0, None),
}


def engines(v):
    m = v.manifest
    duck = run_duckdb(v)
    df = run_datafusion(
        v.events,
        v.population,
        as_of=utc(2026, 1, 5, 12),
        known_through=datetime.fromisoformat(m.known_through.replace("Z", "+00:00")),
        window_days=14,
        qualifying=["digital_touch"],
    )
    return duck, df


def test_both_engines_equal_the_hand_calculated_table(run_export):
    duck, df = engines(run_export().validate())
    assert duck.agg == EXPECTED
    assert df.agg == EXPECTED
    assert (duck.null_group_events, duck.null_time_events) == (1, 1)
    assert (df.null_group_events, df.null_time_events) == (1, 1)


def test_zero_event_provider_is_emitted_with_a_null_touch_not_epoch(run_export):
    duck, df = engines(run_export().validate())
    assert duck.agg[1044] == (0, None) and df.agg[1044] == (0, None)


def test_parity_report_passes_and_carries_counts(run_export):
    report = compare("run-1", *engines(run_export().validate()))
    assert report["status"] == "pass" and report["mismatches"] == []
    assert report["providers_compared"] == 3 and report["engine_rows"] == {
        "duckdb": 3,
        "datafusion": 3,
    }


def test_a_flipped_engine_is_a_mismatch(run_export):
    v = run_export().validate()
    duck = run_duckdb(v, fault="drop_tombstone")  # ignores the tombstone of E5
    assert duck.agg[1043] == (2, utc(2026, 1, 1, 8, 0))
    _, df = engines(v)
    report = compare("run-1", duck, df)
    assert report["status"] == "fail"
    assert report["mismatches"] == [
        {"provider_id": 1043, "duckdb": (2, 1767254400000000), "datafusion": (1, 1766404800000000)}
    ]


def test_epoch_zero_is_not_a_valid_null(run_export):
    duck, df = engines(run_export().validate())
    bad = type(df)(
        {**df.agg, 1044: (0, utc(1970, 1, 1))}, df.null_group_events, df.null_time_events, ""
    )
    assert compare("r", duck, bad)["status"] == "fail"


def test_extra_or_missing_provider_fails(run_export):
    duck, df = engines(run_export().validate())
    short = type(df)({k: v for k, v in df.agg.items() if k != 1044}, 1, 1, "")
    assert compare("r", duck, short)["status"] == "fail"
