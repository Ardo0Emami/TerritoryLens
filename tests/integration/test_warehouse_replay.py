"""AC-10 (doc 07 section 5): replay after an ambiguous warehouse success yields one row per key."""

from datetime import UTC, datetime

import pytest
from tl_worker.__main__ import main
from tl_worker.delivery import deliver_all
from tl_worker.importer import run_once

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-10")]


class AmbiguousOnce:
    """Performs the MERGE, then reports a timeout: the caller cannot know it succeeded."""

    def __init__(self, real) -> None:
        self.real, self.calls = real, 0

    def upsert_events(self, rows) -> None:
        self.real.upsert_events(rows)
        self.calls += 1
        if self.calls == 1:
            raise TimeoutError("ambiguous")


def test_warehouse_replay_after_ambiguous_success(rig):
    main(["enqueue-import", "--tenant", "t-north"], (rig.deps, rig.warehouse))
    run_once(rig.deps)  # imports only; delivery is driven below
    crm_sync = rig.one(
        "SELECT last_validated_sync_at FROM feed_checkpoints WHERE feed_id = 'crm_events'"
    )
    wh = AmbiguousOnce(rig.warehouse)

    assert deliver_all(rig.engines.worker, wh, rig.t) == 0  # error reported, nothing marked synced
    assert rig.one("SELECT count(*) FROM outbox WHERE state = 'pending'") == 30
    rig.advance(10)  # past the 2 s backoff
    assert deliver_all(rig.engines.worker, wh, rig.t) == 30

    events = rig.warehouse.events("t-north")
    assert len(events) == 30 and len({(e["event_id"], e["revision"]) for e in events}) == 30
    assert rig.one("SELECT count(*) FROM outbox WHERE state = 'synced'") == 30
    assert rig.one("SELECT count(*) FROM delivery_attempts WHERE outcome = 'failed'") == 30
    wm = rig.sql(
        "SELECT cursor, source_watermark FROM feed_checkpoints WHERE feed_id = 'warehouse_delivery'"
    )
    assert wm == [
        (str(rig.one("SELECT max(seq) FROM outbox")), datetime(2026, 1, 6, 10, 10, tzinfo=UTC))
    ]
    # the two watermarks are independent: delivery never touched the CRM feed checkpoint
    assert (
        rig.one("SELECT last_validated_sync_at FROM feed_checkpoints WHERE feed_id = 'crm_events'")
        == crm_sync
    )
