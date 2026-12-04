# ruff: noqa: E501
"""AC-13 (rollback): a new generation, the older ranking restored, policy untouched."""

from datetime import UTC, datetime

import pytest
from tl_pipelines import publish as pub

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-13")]
NOW = datetime(2026, 1, 5, 19, tzinfo=UTC)


def rollback(s, target, expected, reason="bad input"):
    return pub.rollback(
        s.worker,
        tenant_id="t-north",
        brand_id="br-north",
        territory_id="north-1",
        target_snapshot_id=target,
        expected_generation=expected,
        reason=reason,
        now=NOW,
    )


def test_rollback_increments_the_generation_and_restores_the_older_ranking(seeded):
    old_sid = seeded.pointer()[1]
    seeded.release()
    gen, new_sid, *_ = seeded.pointer()
    assert gen == 2 and seeded.ranks(new_sid)[1120][0] == 2
    pol = seeded.sql("SELECT policy_version, pointer_version FROM policy_pointer")
    assert rollback(seeded, old_sid, 2) == "rolled_back"
    gen, sid, *_ = seeded.pointer()
    assert (gen, sid) == (3, old_sid)  # never decreasing
    assert seeded.ranks(sid)[1120][0] == 6 and seeded.ranks(sid)[1042] == (3, 73)
    assert seeded.sql("SELECT policy_version, pointer_version FROM policy_pointer") == pol
    a = seeded.sql(
        "SELECT details FROM audit_log WHERE action = 'snapshot.rollback' "
        "AND details->>'to_snapshot' = :s ORDER BY audit_id",
        s=old_sid,
    )[0][0]
    assert (a["from_snapshot"], a["to_snapshot"], a["reason"], a["new_generation"]) == (
        new_sid,
        old_sid,
        "bad input",
        3,
    )


def test_identical_rollback_is_a_no_op_and_a_stale_expected_generation_conflicts(seeded):
    old_sid = seeded.pointer()[1]
    seeded.release()
    rollback(seeded, old_sid, 2)
    assert rollback(seeded, old_sid, 2) == "already_current"
    assert seeded.pointer()[0] == 3
    with pytest.raises(pub.GenerationConflict):
        rollback(seeded, old_sid, 1)


def test_rollback_target_must_be_a_published_snapshot_of_the_same_scope(seeded):
    seeded.release()
    other = seeded.sql(
        "SELECT snapshot_id::text FROM snapshot_pointer WHERE territory_id = 'north-2'"
    )[0][0]
    with pytest.raises(ValueError):
        rollback(seeded, other, 2)
    assert seeded.pointer()[0] == 2


def test_a_job_that_started_before_the_rollback_is_stale_afterwards(seeded):
    old_sid = seeded.pointer()[1]
    delayed = seeded.release(publish=False)  # started at generation 1
    seeded.release()
    rollback(seeded, old_sid, 2)
    with pytest.raises(pub.StaleRelease):
        pub.publish(
            seeded.worker,
            tenant_id="t-north",
            brand_id="br-north",
            snapshots=delayed.snapshots,
            expected={"north-1": 1, "north-2": 1},
            now=NOW,
        )
    assert seeded.pointer()[:2] == (3, old_sid)
