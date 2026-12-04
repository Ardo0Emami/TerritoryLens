# ruff: noqa: E501
"""AC-03 (database side): revisions stored in PostgreSQL feed the 14-day window through
`load_facts`: window edges, ingest-cut visibility, corrections across the boundary, tombstones,
missing versus observed-zero. Expected values are hand-calculated (one in-window inbound
response = 2000 bp interest). Window at as_of 2026-01-05T12:00Z is [2025-12-22T12:00Z, as_of)."""

from datetime import UTC, datetime

import pytest
from tl_platform.db import tenant_tx
from tl_platform.facts import evaluate_at, load_context, load_facts

pytestmark = [pytest.mark.integration, pytest.mark.ac("AC-03")]
T, B, PROVIDER = "t-north", "br-north", 9001
AS_OF = datetime(2026, 1, 5, 12, tzinfo=UTC)


def at(s: str) -> datetime:
    return datetime.fromisoformat(s)


@pytest.fixture
def add(api):  # type: ignore[no-untyped-def]
    api.sql(
        T,
        "INSERT INTO providers (tenant_id, provider_id, display_name) VALUES (:t, :p, 'x')",
        t=T,
        p=PROVIDER,
    )

    def go(event: str, rev: int, occurred: str | None, known: str, tombstone: bool = False) -> None:
        api.sql(
            T,
            "INSERT INTO event_revisions (tenant_id, source_event_id, source_revision, provider_id, "
            "source_event_kind, source_schema_version, occurred_at, is_tombstone, known_at, payload, "
            "payload_digest) VALUES (:t, :e, :r, :p, 'inbound_response', 1, :o, :z, :k, '{}', 'd')",
            t=T,
            e=event,
            r=rev,
            p=PROVIDER,
            o=occurred,
            z=tombstone,
            k=known,
        )

    go.api = api  # type: ignore[attr-defined]
    return go


def interest(add, cut: datetime = AS_OF) -> int:  # type: ignore[no-untyped-def]
    with tenant_tx(add.api.admin, T) as c:
        ctx = load_context(c, T, B)
        facts = load_facts(c, T, ctx, "north-1", [PROVIDER], cut)[PROVIDER]
        return evaluate_at(T, ctx, facts, AS_OF, cut).features.interest_bp


def test_window_lower_edge_is_in_and_one_microsecond_below_is_out(add):  # type: ignore[no-untyped-def]
    add("in", 1, "2025-12-22T12:00:00Z", "2025-12-23T00:00:00Z")
    add("out", 1, "2025-12-22T11:59:59.999999Z", "2025-12-23T00:00:00Z")
    add("upper", 1, "2026-01-05T12:00:00Z", "2026-01-05T11:00:00Z")  # upper edge is open
    assert interest(add) == 2000


def test_an_event_learned_after_the_cut_is_invisible_until_the_cut_reaches_it(add):  # type: ignore[no-untyped-def]
    add("late", 1, "2026-01-04T18:00:00Z", "2026-01-05T12:00:01Z")
    assert interest(add, AS_OF) == 0
    assert interest(add, at("2026-01-05T12:00:01Z")) == 2000


def test_a_correction_moves_an_event_into_the_window_only_once_known(add):  # type: ignore[no-untyped-def]
    add("b", 1, "2025-12-21T10:00:00Z", "2025-12-21T10:05:00Z")  # outside
    add("b", 2, "2025-12-23T10:00:00Z", "2026-01-02T09:00:00Z")  # corrected into the window
    assert interest(add, at("2026-01-02T08:00:00Z")) == 0
    assert interest(add, at("2026-01-02T09:00:00Z")) == 2000


def test_a_correction_moves_an_event_out_of_the_window_only_once_known(add):  # type: ignore[no-untyped-def]
    add("b", 1, "2025-12-30T10:00:00Z", "2025-12-30T10:05:00Z")
    add("b", 2, "2025-12-20T10:00:00Z", "2026-01-02T09:00:00Z")
    assert interest(add, at("2026-01-02T08:00:00Z")) == 2000
    assert interest(add, at("2026-01-02T09:00:00Z")) == 0


def test_a_tombstone_suppresses_the_event_from_its_known_at(add):  # type: ignore[no-untyped-def]
    add("a", 1, "2026-01-02T10:00:00Z", "2026-01-02T10:05:00Z")
    add("a", 2, None, "2026-01-04T08:00:00Z", tombstone=True)
    assert interest(add, at("2026-01-04T07:59:00Z")) == 2000
    assert interest(add, at("2026-01-04T08:00:00Z")) == 0


def test_no_events_is_observed_zero_but_an_unknown_feed_is_missing_data(add):  # type: ignore[no-untyped-def]
    with tenant_tx(add.api.admin, T) as c:
        ctx = load_context(c, T, B)
        facts = load_facts(c, T, ctx, "north-1", [PROVIDER], AS_OF)[PROVIDER]
        ok = evaluate_at(T, ctx, facts, AS_OF, AS_OF)
    assert ok.features.interest_bp == 0 and "FEED_INCOMPLETE" not in [
        r.value for r in ok.readiness.reason_codes
    ]
    add.api.sql(
        T, "UPDATE feed_checkpoints SET completeness = 'incomplete' WHERE feed_id = 'crm_events'"
    )
    with tenant_tx(add.api.admin, T) as c:
        ctx = load_context(c, T, B)
        facts = load_facts(c, T, ctx, "north-1", [PROVIDER], AS_OF)[PROVIDER]
        bad = evaluate_at(T, ctx, facts, AS_OF, AS_OF)
    assert [r.value for r in bad.readiness.reason_codes] == ["FEED_INCOMPLETE"]
