# ruff: noqa: E501 - SQL text
"""python -m tl_pipelines run|publish|rollback (settings and adapters come from .env only)."""

import argparse
import json
from datetime import UTC, datetime

from sqlalchemy import text
from tl_platform.config import Settings
from tl_platform.db import make_engine, tenant_tx
from tl_platform.factory import make_object_store, make_warehouse

from tl_pipelines import publish as pub
from tl_pipelines.common import parse
from tl_pipelines.manifest import Manifest
from tl_pipelines.run import parity_fault, run_pipeline


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tl_pipelines")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "publish", "rollback"):
        p = sub.add_parser(name)
        p.add_argument("--tenant", required=True)
        p.add_argument("--brand", required=True)
    run = sub.choices["run"]
    run.add_argument("--as-of", required=True)
    run.add_argument("--known-through", required=True)
    run.add_argument("--resume", metavar="RUN_ID")
    run.add_argument("--publish", action="store_true")
    sub.choices["publish"].add_argument("--run-id", required=True)
    rb = sub.choices["rollback"]
    rb.add_argument("--territory", required=True)
    rb.add_argument("--target-snapshot", required=True)
    rb.add_argument("--expected-generation", type=int, required=True)
    rb.add_argument("--reason", required=True)
    a = ap.parse_args(argv)

    s = Settings()
    if not s.worker_database_url:
        raise SystemExit("WORKER_DATABASE_URL is required")
    engine = make_engine(s.worker_database_url)
    now = datetime.now(UTC)  # the one clock read, at the process edge
    if a.cmd == "run":
        r = run_pipeline(
            engine=engine,
            warehouse=make_warehouse(s),
            store=make_object_store(s),
            tenant_id=a.tenant,
            brand_id=a.brand,
            as_of=parse(a.as_of),
            known_through=parse(a.known_through),
            now=now,
            adapter=s.warehouse_mode,
            run_id=a.resume,
            publish=a.publish,
            fault=parity_fault(s.app_env),
        )
        out = {
            "run_id": r.run_id,
            "manifest_digest": r.manifest_digest,
            "snapshots": r.snapshots,
            "published": r.published,
        }
    elif a.cmd == "publish":
        store = make_object_store(s)
        m = Manifest.model_validate_json(
            store.get(f"tenant={a.tenant}/run={a.run_id}/manifest.json")
        )
        with tenant_tx(engine, a.tenant) as c:
            rows = c.execute(
                text(
                    "SELECT territory_id, snapshot_id::text, (coverage->>'base_generation')::int FROM snapshots WHERE tenant_id = :t AND brand_id = :b AND manifest_digest = :d AND status IN ('staged', 'published')"
                ),
                {"t": a.tenant, "b": a.brand, "d": m.manifest_digest},
            ).all()
        out = {
            "published": pub.publish(
                engine,
                tenant_id=a.tenant,
                brand_id=a.brand,
                snapshots={r[0]: r[1] for r in rows},
                expected={r[0]: r[2] for r in rows},
                now=now,
            )
        }
    else:
        out = {
            "result": pub.rollback(
                engine,
                tenant_id=a.tenant,
                brand_id=a.brand,
                territory_id=a.territory,
                target_snapshot_id=a.target_snapshot,
                expected_generation=a.expected_generation,
                reason=a.reason,
                now=now,
            )
        }
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
