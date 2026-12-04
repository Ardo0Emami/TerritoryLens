"""AC-10 (doc 07 section 4): duplicate and out-of-order pages are harmless; conflicts quarantine."""

from datetime import UTC, datetime

import pytest
from tl_worker.__main__ import main
from tl_worker.importer import run_once

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-10")]

# Golden t-north has 30 event revisions, vendor known_seq 1..30; the newest known_at is the
# digital touch of provider 1042 (known 2026-01-06T10:10Z). Job ID = imp_<tenant>_<feed>_<cut>.
JOB = "imp_t-north_crm_events_30"


def test_duplicate_and_out_of_order_pages_same_state(rig):
    main(["enqueue-import", "--tenant", "t-north"], (rig.deps, rig.warehouse))
    rig.faults(
        [
            {"match": {"path": "/v1/events", "nth": [1]}, "action": {"type": "repeat_events"}},
            {"match": {"path": "/v1/events", "nth": [2]}, "action": {"type": "reorder_events"}},
        ]
    )
    assert main(["import-worker", "--once"], (rig.deps, rig.warehouse)) == 0

    assert rig.one("SELECT count(*) FROM event_revisions") == 30
    assert rig.one("SELECT count(*) FROM quarantined_records") == 0
    assert rig.one("SELECT count(*) FROM outbox WHERE operation_type = 'warehouse_upsert'") == 30
    known = [r[0] for r in rig.sql("SELECT known_at FROM event_revisions ORDER BY known_seq")]
    assert known == sorted(known)  # applied in vendor order whatever the page order was
    touch = rig.sql(
        "SELECT latest_touch_event_id, latest_touch_occurred_at, state_version "
        "FROM provider_state WHERE provider_id = 1042"
    )[0]
    assert touch == ("e-1042-dt1", datetime(2026, 1, 6, 10, 0, tzinfo=UTC), 1)
    cp = rig.sql(
        "SELECT completeness, cut, source_watermark FROM feed_checkpoints "
        "WHERE feed_id = 'crm_events'"
    )
    assert cp == [("complete", 30, datetime(2026, 1, 6, 10, 10, tzinfo=UTC))]
    assert rig.one("SELECT state FROM import_jobs WHERE job_id = :j", j=JOB) == "complete"
    assert any(k.startswith(f"staging/tenant=t-north/job={JOB}/") for k in rig.deps.store.list(""))


def test_redelivered_complete_job_is_a_noop(rig):
    main(["enqueue-import", "--tenant", "t-north"], (rig.deps, rig.warehouse))
    main(["import-worker", "--once"], (rig.deps, rig.warehouse))
    main(["enqueue-import", "--tenant", "t-north"], (rig.deps, rig.warehouse))  # same cut, same job
    assert run_once(rig.deps) == ["duplicate"]
    assert rig.one("SELECT count(*) FROM import_jobs") == 1
    assert rig.one("SELECT sum(state_version) FROM provider_state") == 7  # 7 providers have events


def test_conflicting_revision_quarantined_and_surfaced(rig):
    rig.sql(
        "INSERT INTO event_revisions (tenant_id, source_event_id, source_revision, provider_id, "
        "source_event_kind, source_schema_version, occurred_at, known_at, payload, payload_digest) "
        "VALUES ('t-north', 'e-1042-1', 1, 1042, 'inbound_response', 1, '2025-12-29T09:00:00Z', "
        "'2025-12-29T09:05:00Z', '{}', 'sha256:other')"
    )
    main(["enqueue-import", "--tenant", "t-north"], (rig.deps, rig.warehouse))
    main(["import-worker", "--once"], (rig.deps, rig.warehouse))

    assert rig.sql("SELECT reason, source_event_id, source_revision FROM quarantined_records") == [
        ("REVISION_CONFLICT", "e-1042-1", 1)
    ]
    assert (
        rig.one("SELECT payload_digest FROM event_revisions WHERE source_event_id = 'e-1042-1'")
        == "sha256:other"
    )
    assert rig.one("SELECT count(*) FROM event_revisions") == 30  # 29 new + the kept original
    assert (
        rig.one("SELECT completeness FROM feed_checkpoints WHERE feed_id = 'crm_events'")
        == "incomplete"
    )
    assert rig.one("SELECT count(*) FROM audit_log WHERE action = 'import.revision_conflict'") == 1
    assert (
        rig.one("SELECT counts FROM import_jobs WHERE job_id = :j", j=JOB)["REVISION_CONFLICT"] == 1
    )
