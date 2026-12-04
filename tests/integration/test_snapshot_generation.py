# ruff: noqa: E501
"""AC-13 (API side): readers see the pointer generation, so a rollback is visible (docs 04, 08)."""

from datetime import UTC, datetime

import pytest
from tl_api.facts import publish_snapshot
from tl_pipelines.publish import rollback
from tl_platform.db import make_engine, tenant_tx

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-13")]
T = datetime(2026, 1, 5, 19, tzinfo=UTC)


def test_rollback_moves_the_generation_readers_see(api, pg):
    first = api.sql(
        "t-north", "SELECT snapshot_id::text FROM snapshot_pointer WHERE territory_id = 'north-1'"
    )[0][0]
    with tenant_tx(api.admin, "t-north") as c:
        publish_snapshot(c, "t-north", "br-north", "north-1", T)

    def seen():
        me = api.get("rep-north", "/v1/me").json()["territories"][0]["snapshot"]
        lst = api.get("rep-north", "/v1/territories/north-1/recommendations").json()["snapshot"]
        return me["generation"], lst["generation"], lst["id"]

    assert seen()[:2] == (2, 2)
    worker = make_engine(pg.url("worker", pg.main))
    try:
        rollback(
            worker,
            tenant_id="t-north",
            brand_id="br-north",
            territory_id="north-1",
            target_snapshot_id=first,
            expected_generation=2,
            reason="bad input",
            now=T,
        )
    finally:
        worker.dispose()
    # the pointer is generation 3 and serves the first snapshot (whose own sequence is 1)
    assert seen() == (3, 3, first)
