"""The demo seed and the importer share one event digest: importing the golden events over a
seeded database conflicts with nothing."""

import pytest
from tl_worker.__main__ import main

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("tenant", ["t-north", "t-south"])
def test_golden_import_over_seeded_database_has_zero_conflicts(seeded_rig, tenant):
    rig = seeded_rig
    q = (
        "SELECT count(*) FROM audit_log WHERE action = 'import.revision_conflict' "
        "AND subject_id LIKE :j"
    )
    before = rig.one(
        q, tenant=tenant, j=f"imp_{tenant}_%"
    )  # audit_log survives reseeding: compare deltas
    main(["enqueue-import", "--tenant", tenant], (rig.deps, rig.warehouse))
    assert main(["import-worker", "--once"], (rig.deps, rig.warehouse)) == 0
    assert rig.one("SELECT count(*) FROM quarantined_records", tenant=tenant) == 0
    assert rig.one(q, tenant=tenant, j=f"imp_{tenant}_%") == before
    cp = rig.sql(
        "SELECT completeness FROM feed_checkpoints WHERE feed_id = 'crm_events' AND tenant_id = :t",
        tenant=tenant,
        t=tenant,
    )
    assert cp == [("complete",)]
    assert rig.one("SELECT count(*) FROM import_jobs WHERE state = 'complete'", tenant=tenant) == 1
