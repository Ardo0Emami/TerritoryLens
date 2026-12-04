"""Per-record validation reasons (doc 00 quarantine codes), hand-written cases."""

import pytest
from tl_worker.importer import _reason

OK = {
    "event_id": "e-1", "revision": 1, "provider_id": 7, "kind": "digital_touch", "known_seq": 1,
    "schema_version": 1, "occurred_at": "2026-01-06T10:00:00Z", "known_at": "2026-01-06T10:10:00Z",
    "tombstone": False, "payload": {},
}  # fmt: skip


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({}, None),
        ({"revision": 0}, "SCHEMA_INVALID"),
        ({"kind": "mystery"}, "SCHEMA_INVALID"),
        ({"provider_id": 99}, "SCHEMA_INVALID"),  # unknown provider
        ({"schema_version": 2}, "SCHEMA_INVALID"),
        ({"known_at": "yesterday"}, "SCHEMA_INVALID"),
        ({"occurred_at": None}, "MISSING_OCCURRED_AT"),
        ({"occurred_at": None, "tombstone": True}, None),  # a tombstone needs no time
        ({"occurred_at": "2026-01-06T10:10:01Z"}, "OCCURRED_AFTER_KNOWN"),
        ({"occurred_at": "2026-01-06T10:10:00Z"}, None),  # equal is allowed
    ],
)
def test_reason(change, reason):
    assert _reason({**OK, **change}, {7}) == reason
