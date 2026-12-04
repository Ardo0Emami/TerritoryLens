import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tl_platform.db import tenant_tx

pytestmark = pytest.mark.integration

NORTH_SNAP = "00000000-0000-0000-0000-00000000000a"


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE snapshot_rows SET score = 1",
        "DELETE FROM snapshot_rows",
        "UPDATE snapshots SET as_of = now()",
        "DELETE FROM providers",
    ],
)
def test_app_cannot_mutate_immutable_rows(engines, sql):
    with pytest.raises(DBAPIError, match="permission denied"):
        with tenant_tx(engines.app, "t-north") as c:
            c.execute(text(sql))


def test_decisions_are_immutable_even_if_grants_were_bypassed(engines):
    # the trigger is the second lock: the migrator (superuser here) hits it directly
    with engines.migrator.begin() as c:
        c.execute(
            text(
                "INSERT INTO decisions (tenant_id, decision_id, actor_id, idempotency_key, action, "
                "provider_id, territory_id, snapshot_id) VALUES ('t-north', "
                "'00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000a1', "
                f"'k1', 'defer', 1042, 'north-1', '{NORTH_SNAP}')"
            )
        )
    with pytest.raises(DBAPIError, match="immutable"):
        with engines.migrator.begin() as c:
            c.execute(text("UPDATE decisions SET action = 'prioritize'"))
    with pytest.raises(DBAPIError, match="permission denied"):
        with tenant_tx(engines.app, "t-north") as c:
            c.execute(text("UPDATE decisions SET action = 'prioritize'"))
