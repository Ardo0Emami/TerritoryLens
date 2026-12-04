# ruff: noqa: E501
"""AC-12: Snowflake unload contract against a fake connector cursor (live run: credentialed_smoke, UNRUN)."""

from datetime import UTC, datetime

import pytest
from tl_platform.adapters.objectstore import FsObjectStore
from tl_platform.adapters.warehouse import SnowflakeWarehouse

pytestmark = pytest.mark.ac("AC-12")
CUT = datetime(2026, 1, 5, 11, 0, tzinfo=UTC)
PREFIX = "tenant=t-north/run=01943c7a-5d10-7c2e-9b41-0a8f3e5d7c11/"


class Cursor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params: tuple = ()) -> None:
        self.calls.append((" ".join(sql.split()), params))

    def close(self) -> None: ...


def warehouse(cur: Cursor, **kw) -> SnowflakeWarehouse:
    conn = type("Conn", (), {"cursor": lambda self: cur})()
    return SnowflakeWarehouse(lambda: conn, stage="TL_UNLOAD", **kw)


def test_unload_copies_the_tenant_cut_into_the_run_prefix_of_the_stage(tmp_path):
    cur = Cursor()
    warehouse(cur).export_events("t-north", CUT, PREFIX, FsObjectStore(str(tmp_path)))
    ((sql, params),) = cur.calls
    assert sql.startswith(f"COPY INTO @TL_UNLOAD/{PREFIX}events/ FROM (SELECT ")
    assert (
        "FROM warehouse.events WHERE tenant_id = %s AND payload:known_at::TIMESTAMP_NTZ <= %s::TIMESTAMP_NTZ)"
        in sql
    )
    assert sql.endswith("FILE_FORMAT = (TYPE = PARQUET) HEADER = TRUE MAX_FILE_SIZE = 134217728")
    assert "ORDER BY" not in sql  # file order is never relied on
    assert params == ("t-north", "2026-01-05 11:00:00.000000")
    for col in (
        "tenant_id",
        "event_id",
        "source_revision",
        "known_at",
        "occurred_at",
        "provider_id",
        "event_type",
        "is_tombstone",
        "plan_ref",
    ):
        assert f'AS "{col}"' in sql


def test_stage_is_created_with_a_storage_integration_and_no_static_keys(tmp_path):
    cur = Cursor()
    wh = warehouse(cur, storage_integration="TL_S3_INT", stage_url="s3://tl-artifacts/")
    wh.export_events("t-north", CUT, PREFIX, FsObjectStore(str(tmp_path)))
    stage_sql, stage_params = cur.calls[0]
    assert stage_sql == (
        "CREATE STAGE IF NOT EXISTS TL_UNLOAD URL = %s "
        "STORAGE_INTEGRATION = TL_S3_INT FILE_FORMAT = (TYPE = PARQUET)"
    )
    assert stage_params == ("s3://tl-artifacts/",)
    assert "AWS_KEY" not in stage_sql.upper() and "CREDENTIALS" not in stage_sql.upper()


def test_an_already_unloaded_run_prefix_is_not_unloaded_again(tmp_path):
    store = FsObjectStore(str(tmp_path))
    store.put(f"{PREFIX}events/data_0_0_0.snowflake.parquet", b"x")
    cur = Cursor()
    warehouse(cur).export_events("t-north", CUT, PREFIX, store)
    assert cur.calls == []


@pytest.mark.parametrize(
    "tenant, prefix",
    [
        ("t-south", PREFIX),  # another tenant's prefix
        ("t-north", "tenant=t-north/run=../../tenant=t-south/"),
        ("t-north", "tenant=t-north/run=abc/events/'; DROP TABLE x; --/"),
    ],
)
def test_prefix_outside_the_tenant_run_is_refused_before_any_sql(tmp_path, tenant, prefix):
    cur = Cursor()
    with pytest.raises(ValueError):
        warehouse(cur).export_events(tenant, CUT, prefix, FsObjectStore(str(tmp_path)))
    assert cur.calls == []


def test_a_missing_stage_setting_fails_loudly(tmp_path):
    wh = SnowflakeWarehouse(lambda: None)
    with pytest.raises(ValueError, match="SNOWFLAKE_STAGE"):
        wh.export_events("t-north", CUT, PREFIX, FsObjectStore(str(tmp_path)))
