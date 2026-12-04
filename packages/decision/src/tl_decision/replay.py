from collections.abc import Iterable
from datetime import datetime

from tl_decision.errors import ConflictingRevisionError, InvalidEventError
from tl_decision.types import EventRevision, require_utc


def _payload(r: EventRevision) -> tuple[object, ...]:
    # known_at is arrival metadata, not payload: a re-delivery keeps the earliest one
    return (r.provider_id, r.kind, r.schema_version, r.occurred_at, r.tombstone, r.plan_ref)


def resolve_events(revisions: Iterable[EventRevision], known_cut: datetime) -> list[EventRevision]:
    require_utc(known_cut)
    seen: dict[tuple[str, int], EventRevision] = {}
    for r in revisions:
        if r.known_at > known_cut:
            continue
        prior = seen.get((r.event_id, r.revision))
        if prior is None:
            seen[(r.event_id, r.revision)] = r
        elif _payload(prior) != _payload(r):
            raise ConflictingRevisionError(f"{r.event_id} revision {r.revision}")
        elif r.known_at < prior.known_at:
            seen[(r.event_id, r.revision)] = r
    newest: dict[str, EventRevision] = {}
    for r in seen.values():
        if r.event_id not in newest or r.revision > newest[r.event_id].revision:
            newest[r.event_id] = r
    live = [r for r in newest.values() if not r.tombstone]
    if any(r.occurred_at is None for r in live):
        raise InvalidEventError("non-tombstone revision without occurred_at")
    return sorted(live, key=lambda r: (r.event_id, r.revision))
