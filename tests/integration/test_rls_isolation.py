# ruff: noqa: E501
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tl_platform.db import tenant_tx

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-07")]


def test_tenant_sees_only_its_own_overlapping_provider(engines):
    with tenant_tx(engines.app, "t-north") as c:
        rows = c.execute(text("SELECT tenant_id FROM providers WHERE provider_id = 1042")).all()
        assert rows == [("t-north",)]
        # explicit predicate for the other tenant still returns nothing
        assert c.execute(text("SELECT 1 FROM providers WHERE tenant_id = 't-south'")).all() == []


def test_tenant_cannot_update_or_delete_foreign_rows(engines):
    with tenant_tx(engines.app, "t-north") as c:
        r = c.execute(text("UPDATE providers SET display_name = 'x' WHERE tenant_id = 't-south'"))
        assert r.rowcount == 0
    with tenant_tx(engines.worker, "t-north") as c:  # DELETE is not granted at all
        with pytest.raises(DBAPIError):
            c.execute(text("DELETE FROM providers WHERE tenant_id = 't-south'"))
    with engines.migrator.connect() as c:
        assert (
            c.execute(
                text(
                    "SELECT count(*) FROM providers WHERE tenant_id = 't-south' AND display_name = 'x'"
                )
            ).scalar()
            == 0
        )


def test_tenant_cannot_insert_rows_for_another_tenant(engines):
    with pytest.raises(DBAPIError, match="row-level security"):
        with tenant_tx(engines.app, "t-north") as c:
            c.execute(text("INSERT INTO providers (tenant_id, provider_id) VALUES ('t-south', 9)"))


def test_no_tenant_set_means_zero_rows_and_no_writes(engines):
    with engines.app.begin() as c:
        assert c.execute(text("SELECT count(*) FROM providers")).scalar() == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        with engines.app.begin() as c:
            c.execute(text("INSERT INTO providers (tenant_id, provider_id) VALUES ('t-north', 9)"))


def test_worker_discovers_tenants_without_context_but_app_cannot(engines):
    with engines.worker.begin() as c:
        assert {r[0] for r in c.execute(text("SELECT id FROM tenants"))} == {"t-north", "t-south"}
        assert c.execute(text("SELECT count(*) FROM providers")).scalar() == 0
    with engines.app.begin() as c:
        assert c.execute(text("SELECT count(*) FROM tenants")).scalar() == 0


def test_warehouse_events_are_worker_only_and_tenant_scoped(engines):
    ins = text(
        "INSERT INTO warehouse.events (tenant_id, event_id, revision, payload) "
        "VALUES (:t, 'e-1', 1, '{}')"
    )
    with tenant_tx(engines.worker, "t-north") as c:
        c.execute(ins, {"t": "t-north"})
    with pytest.raises(DBAPIError, match="row-level security"):
        with tenant_tx(engines.worker, "t-north") as c:
            c.execute(ins, {"t": "t-south"})
    with tenant_tx(engines.worker, "t-south") as c:
        assert c.execute(text("SELECT count(*) FROM warehouse.events")).scalar() == 0
    with pytest.raises(DBAPIError, match="permission denied"):
        with tenant_tx(engines.app, "t-north") as c:
            c.execute(text("SELECT 1 FROM warehouse.events"))
