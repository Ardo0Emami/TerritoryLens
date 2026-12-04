"""AC-08: a failure anywhere in the commit leaves no decision, audit or outbox row."""

import pytest
from sqlalchemy.exc import DBAPIError

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-08")]


@pytest.mark.parametrize("point", ["before_insert", "after_insert"])
def test_injected_failure_no_partial_writes(flow, hooks, point):
    pv = flow.ready()

    def boom():
        raise RuntimeError("injected")

    hooks[point] = boom
    with pytest.raises(RuntimeError):
        flow.decide("atomic-key-01", pv)
    assert flow.counts() == (0, 0, 0)
    assert flow.one("SELECT count(*) FROM previews WHERE consumed_by_key IS NOT NULL") == 0
    hooks.clear()  # the same key and preview commit normally afterwards
    assert flow.decide("atomic-key-01", pv).status_code == 201
    assert flow.counts() == (1, 1, 1)


def test_constraint_trigger_rejects_a_prioritize_without_its_note(flow):
    snap = flow.one("SELECT snapshot_id FROM snapshots LIMIT 1")
    actor = flow.one("SELECT principal_id FROM principals WHERE subject = 'rep-north'")
    with pytest.raises(DBAPIError, match="no crm_note outbox row"):
        flow.sql(
            "INSERT INTO decisions (tenant_id, decision_id, actor_id, idempotency_key, action, "
            "provider_id, territory_id, snapshot_id) VALUES ('t-north', gen_random_uuid(), :a, "
            "'orphan-key-01', 'prioritize', 1042, 'north-1', :s)",
            a=actor,
            s=snap,
        )
    assert flow.counts() == (0, 0, 0)
