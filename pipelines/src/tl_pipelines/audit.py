# mypy: disable-error-code="import-untyped"
"""DataFusion audit: an independent query (population-driven, row_number revision pick) for the
per-provider eligible event count and latest qualifying touch. Imports neither the DuckDB engine
nor tl_decision, so a shared mistake cannot hide (doc 08)."""

from dataclasses import dataclass
from datetime import datetime, timedelta

import datafusion
import pyarrow as pa


@dataclass(frozen=True)
class AuditResult:
    agg: dict[int, tuple[int, datetime | None]]
    null_group_events: int
    null_time_events: int
    plans: str


def _lit(t: datetime) -> str:
    return f"arrow_cast('{t.isoformat()}', 'Timestamp(Microsecond, Some(\"UTC\"))')"


def run_datafusion(
    events: pa.Table,
    population: pa.Table,
    *,
    as_of: datetime,
    known_through: datetime,
    window_days: int,
    qualifying: list[str],
) -> AuditResult:
    ctx = datafusion.SessionContext()
    ctx.register_record_batches("events", [events.to_batches()])
    ctx.register_record_batches("population", [population.to_batches()])
    qual = ", ".join(f"'{q}'" for q in qualifying)
    head = f"""WITH vis AS (
          SELECT *, row_number() OVER (PARTITION BY event_id ORDER BY source_revision DESC) AS rn
          FROM events WHERE known_at <= {_lit(known_through)}),
        res AS (SELECT * FROM vis WHERE rn = 1 AND NOT is_tombstone),
        live AS (SELECT provider_id, occurred_at, event_type FROM res
          WHERE provider_id IS NOT NULL AND occurred_at IS NOT NULL
            AND occurred_at >= {_lit(as_of - timedelta(days=window_days))}
            AND occurred_at < {_lit(as_of)})"""
    per_provider = f"""{head}
        SELECT p.provider_id,
          (SELECT count(*) FROM live l WHERE l.provider_id = p.provider_id) AS eligible_event_count,
          (SELECT max(l.occurred_at) FROM live l
            WHERE l.provider_id = p.provider_id AND l.event_type IN ({qual})) AS latest_touch_at
        FROM (SELECT DISTINCT provider_id FROM population) p ORDER BY p.provider_id"""
    agg = {
        int(r["provider_id"]): (int(r["eligible_event_count"]), r["latest_touch_at"])
        for r in ctx.sql(per_provider).to_arrow_table().to_pylist()
    }

    def scalar(where: str) -> int:
        row = ctx.sql(f"{head} SELECT count(*) AS n FROM res WHERE {where}").to_arrow_table()
        return int(row["n"][0].as_py())

    plans = "\n".join(
        f"{k}\n{v}"
        for b in ctx.sql(f"EXPLAIN VERBOSE {per_provider}").collect()
        for k, v in zip(b.to_pydict()["plan_type"], b.to_pydict()["plan"], strict=True)
        if k in ("initial_logical_plan", "logical_plan", "physical_plan")
    )
    return AuditResult(agg, scalar("provider_id IS NULL"), scalar("occurred_at IS NULL"), plans)
