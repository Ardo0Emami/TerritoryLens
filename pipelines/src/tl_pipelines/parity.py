"""Parity comparison of the two engines (doc 08): canonical counts and UTC microsecond instants."""

import json
from typing import Any

from tl_pipelines.audit import AuditResult
from tl_pipelines.common import canon_us, sha256
from tl_pipelines.features import DuckResult


def compare(run_id: str, duck: DuckResult, df: AuditResult) -> dict[str, Any]:
    mismatches: list[dict[str, Any]] = []
    for pid in sorted(set(duck.agg) | set(df.agg)):
        a, b = duck.agg.get(pid), df.agg.get(pid)
        ca = None if a is None else (a[0], canon_us(a[1]))
        cb = None if b is None else (b[0], canon_us(b[1]))
        # epoch zero is never a valid null representation
        bad = any(c is not None and c[1] == 0 for c in (ca, cb))
        if ca != cb or bad:
            mismatches.append({"provider_id": pid, "duckdb": ca, "datafusion": cb})
    scalars = {
        "null_group_events": [duck.null_group_events, df.null_group_events],
        "null_time_events": [duck.null_time_events, df.null_time_events],
    }
    scalar_bad = any(x != y for x, y in scalars.values())
    return {
        "run_id": run_id,
        "providers_compared": len(set(duck.agg) | set(df.agg)),
        "mismatches": mismatches[:50],
        "mismatch_count": len(mismatches),
        "engine_rows": {"duckdb": len(duck.agg), "datafusion": len(df.agg)},
        "scalars": scalars,
        "status": "fail" if mismatches or scalar_bad else "pass",
    }


def report_digest(report: dict[str, Any]) -> str:
    return "sha256:" + sha256(json.dumps(report, sort_keys=True).encode())
