import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tl_platform.db import tenant_tx

pytestmark = pytest.mark.integration


def set_status(engine, status):
    with tenant_tx(engine, "t-north") as c:
        c.execute(text("UPDATE snapshots SET status = :s"), {"s": status})


def status(engines):
    with tenant_tx(engines.app, "t-north") as c:
        return c.execute(text("SELECT status FROM snapshots")).scalar()


def test_staged_to_published_is_allowed_and_final(engines):
    set_status(engines.app, "published")
    assert status(engines) == "published"
    for illegal in ("staged", "failed", "published"):
        with pytest.raises(DBAPIError, match="illegal snapshot status transition"):
            set_status(engines.app, illegal)
    assert status(engines) == "published"


def test_staged_to_failed_is_allowed_and_staged_to_unknown_is_rejected(engines):
    with pytest.raises(DBAPIError):
        set_status(engines.app, "bogus")
    set_status(engines.worker, "failed")
    assert status(engines) == "failed"
