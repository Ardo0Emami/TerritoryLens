# ruff: noqa: E501
import pytest
from sqlalchemy import text
from tl_platform.db import tenant_tx

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-07")]

PIDS = "SELECT pg_backend_pid(), (SELECT count(*) FROM providers), (SELECT min(tenant_id) FROM providers)"


def one(engine, tenant):
    with tenant_tx(engine, tenant) as c:
        return c.execute(text(PIDS)).one()


def test_tenant_context_does_not_leak_across_commit_rollback_and_error(engines):
    e = engines.app  # pool_size=1, max_overflow=0: every checkout is the same connection
    pid, n, who = one(e, "t-north")
    assert (n, who) == (2, "t-north")

    # rolled-back transaction, then the other tenant
    with tenant_tx(e, "t-north") as c:
        c.execute(text("SELECT 1"))
        c.rollback()
    pid2, n, who = one(e, "t-south")
    assert (pid2, n, who) == (pid, 2, "t-south")

    # exception mid-transaction
    with pytest.raises(RuntimeError):
        with tenant_tx(e, "t-south") as c:
            c.execute(text("SELECT 1"))
            raise RuntimeError("boom")

    # no tenant set afterwards on the same connection: zero rows, after commit and after rollback
    with e.begin() as c:
        assert c.execute(text(PIDS)).one()[:2] == (pid, 0)
    with e.connect() as c:
        c.execute(text("SELECT 1"))
        c.rollback()
        assert c.execute(text("SELECT count(*) FROM providers")).scalar() == 0
    assert one(e, "t-north")[2] == "t-north"
