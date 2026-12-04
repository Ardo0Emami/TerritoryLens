"""warehouse_upsert delivery, doc 07 section 5: lease -> WarehousePort (MERGE) -> fenced update.

The warehouse call is network I/O, so it runs between two short transactions, never inside one.
A crash or error after a successful MERGE only re-sends the same (tenant, event_id, revision)
keys; the upsert rewrites identical rows, so replay is safe.
"""

import logging
import uuid
from datetime import datetime

from sqlalchemy import Engine, text
from tl_platform.db import tenant_tx
from tl_platform.ports import WarehousePort

log = logging.getLogger("tl_worker.delivery")
LEASE_S = 60  # doc 00 timing defaults
BATCH = 100
Z = "%Y-%m-%dT%H:%M:%SZ"


def deliver(engine: Engine, wh: WarehousePort, tenant: str, now: datetime) -> int:
    """Deliver one batch of pending warehouse_upsert rows; returns rows synced."""
    tok = uuid.uuid4()
    with tenant_tx(engine, tenant) as c:
        got = c.execute(
            text(
                "UPDATE outbox SET lease_token = :k, "
                "leased_until = :n + make_interval(secs => :l), "
                "attempts = attempts + 1, updated_at = :n WHERE tenant_id = :t AND outbox_id IN ("
                "SELECT outbox_id FROM outbox WHERE tenant_id = :t AND operation_type = "
                "'warehouse_upsert' AND state = 'pending' AND next_attempt_at <= :n AND "
                "(leased_until IS NULL OR leased_until < :n) ORDER BY seq LIMIT :b "
                "FOR UPDATE SKIP LOCKED) RETURNING event_key, attempts"
            ),
            {"t": tenant, "k": tok, "n": now, "l": LEASE_S, "b": BATCH},
        ).all()
        if not got:
            return 0
        revs = {
            f"{r.source_event_id}:{r.source_revision}": r
            for r in c.execute(
                text(
                    "SELECT source_event_id, source_revision, provider_id, source_event_kind, "
                    "occurred_at, known_at, is_tombstone, payload->>'plan_ref' AS plan_ref "
                    "FROM event_revisions WHERE tenant_id = :t AND source_event_id = ANY(:ids)"
                ),
                {"t": tenant, "ids": [k.split(":")[0] for k, _ in got]},
            )
        }
    rows = [
        {
            "tenant_id": tenant,
            "event_id": r.source_event_id,
            "revision": r.source_revision,
            "payload": {
                "provider_id": r.provider_id,
                "event_type": r.source_event_kind,
                "occurred_at": r.occurred_at and r.occurred_at.strftime(Z),
                "known_at": r.known_at.strftime(Z),
                "is_tombstone": r.is_tombstone,
                "plan_ref": r.plan_ref,
            },
        }
        for k, _ in got
        if (r := revs.get(k))
    ]
    try:
        wh.upsert_events(rows)
        err = None
    except Exception as e:  # any failure, including an ambiguous one: keep the rows pending
        err = type(e).__name__
        log.warning("warehouse delivery failed: %s", err)
    with tenant_tx(engine, tenant) as c:
        p = {"t": tenant, "k": tok, "n": now, "e": err}
        c.execute(
            text(
                "INSERT INTO delivery_attempts (tenant_id, outbox_id, attempt_no, lease_token, "
                "started_at, finished_at, outcome, error_class) SELECT tenant_id, outbox_id, "
                "attempts, lease_token, :n, :n, CASE WHEN CAST(:e AS text) IS NULL THEN 'synced' "
                "ELSE 'failed' END, :e FROM outbox WHERE tenant_id = :t AND lease_token = :k"
            ),
            p,
        )
        c.execute(  # fenced: only the current lease holder may settle the row
            text(
                "UPDATE outbox SET state = CASE WHEN CAST(:e AS text) IS NULL THEN 'synced' "
                "ELSE 'pending' END, error_class = :e, lease_token = NULL, leased_until = NULL, "
                "next_attempt_at = :n + make_interval(secs => LEAST(300, power(2, attempts))), "
                "updated_at = :n WHERE tenant_id = :t AND lease_token = :k"
            ),
            p,
        )
        if err is None:
            _checkpoint(c, tenant, now)
    return len(rows) if err is None else 0


def _checkpoint(c, tenant: str, now: datetime) -> None:  # type: ignore[no-untyped-def]
    """Independent warehouse watermark: highest contiguous synced outbox.seq (doc 07 section 5)."""
    hw = c.execute(
        text(
            "SELECT COALESCE((SELECT min(seq) FROM outbox WHERE tenant_id = :t AND operation_type "
            "= 'warehouse_upsert' AND state <> 'synced') - 1, (SELECT max(seq) FROM outbox "
            "WHERE tenant_id = :t AND operation_type = 'warehouse_upsert'))"
        ),
        {"t": tenant},
    ).scalar_one()
    c.execute(
        text(
            "INSERT INTO feed_checkpoints (tenant_id, brand_id, feed_id, feed_checkpoint_id, "
            "cursor, source_watermark, last_validated_sync_at, completeness) SELECT :t, "
            "min(brand_id), 'warehouse_delivery', gen_random_uuid(), CAST(:h AS text), "
            "(SELECT max(er.known_at) FROM outbox o JOIN event_revisions er ON "
            "er.tenant_id = o.tenant_id AND o.event_key = er.source_event_id || ':' || "
            "er.source_revision WHERE o.tenant_id = :t AND o.operation_type = 'warehouse_upsert' "
            "AND o.seq <= :h), :n, 'complete' FROM brands WHERE tenant_id = :t "
            "ON CONFLICT (tenant_id, brand_id, feed_id) DO UPDATE SET cursor = EXCLUDED.cursor, "
            "source_watermark = EXCLUDED.source_watermark, "
            "last_validated_sync_at = EXCLUDED.last_validated_sync_at, "
            "feed_checkpoint_id = EXCLUDED.feed_checkpoint_id"
        ),
        {"t": tenant, "h": hw, "n": now},
    )


def deliver_all(engine: Engine, wh: WarehousePort, now: datetime) -> int:
    """Every tenant (ids come from `tenants`, the one cross-tenant read), until drained."""
    with engine.begin() as c:
        tenants = [r[0] for r in c.execute(text("SELECT id FROM tenants ORDER BY id"))]
    total = 0
    for t in tenants:
        while n := deliver(engine, wh, t, now):
            total += n
    return total
