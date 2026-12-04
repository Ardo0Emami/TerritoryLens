"""Adds BULK_COUNT (default 60) eventless providers (score 50) to north-1 and publishes the next
snapshot, so the list-filters spec sees 67 ranked rows (two pages). BULK_COUNT=10000 is the AC-05
perf load. Run after /_demo/reset."""

import os

from sqlalchemy import text
from tl_api.facts import parse, publish_snapshot
from tl_platform.db import make_engine, tenant_tx

with tenant_tx(make_engine(os.environ["MIGRATION_DATABASE_URL"]), "t-north") as c:
    for pid in range(3001, 3001 + int(os.environ.get("BULK_COUNT", "60"))):
        p = {"p": pid, "s": "cardiology" if pid % 2 == 0 else "oncology"}
        c.execute(
            text(
                "INSERT INTO providers (tenant_id, provider_id, display_name, specialty) "
                "VALUES ('t-north', :p, 'Dr. Bulk ' || :p, :s)"
            ),
            p,
        )
        c.execute(text("INSERT INTO provider_territories VALUES ('t-north', :p, 'north-1')"), p)
        c.execute(
            text(
                "INSERT INTO plan_assignments (tenant_id, brand_id, provider_id, territory_id, "
                "valid_from, plan_id, target_contacts) "
                "VALUES ('t-north', 'br-north', :p, 'north-1', '2025-10-01Z', 'PLAN-7', 4)"
            ),
            p,
        )
    publish_snapshot(c, "t-north", "br-north", "north-1", parse("2026-01-05T12:00:00Z"))
