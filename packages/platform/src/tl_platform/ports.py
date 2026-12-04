"""Ports (doc 01 §4): only what docs 01/04/07/08 need. Errors live here, not in adapters."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, TypedDict


class Unauthenticated(Exception):
    """Single outward failure for every identity check (no oracle, doc 04 §1)."""


class ScorerUnavailable(Exception): ...


class ScorerTimeout(ScorerUnavailable): ...


class ObjectExists(Exception): ...


class TransientError(Exception):
    def __init__(self, msg: str = "", retry_after: float | None = None) -> None:
        super().__init__(msg)
        self.retry_after = retry_after


class PermanentError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"permanent {status}")
        self.status = status


class AuthExpired(Exception): ...


class AmbiguousOutcome(Exception):
    """Request sent, no definitive response."""


@dataclass(frozen=True, slots=True)
class Identity:
    subject: str
    issuer: str
    auth_mode: str  # "demo" | "oidc"


@dataclass(frozen=True, slots=True)
class Message:
    body: str
    receipt: str


class NoteReceipt(TypedDict):
    receipt_id: str
    external_ref: str
    remote_updated_at: str


class Clock(Protocol):
    def now(self) -> datetime: ...


class IdentityVerifier(Protocol):
    def verify(self, headers: Mapping[str, str]) -> Identity:
        """Raise Unauthenticated on any failure."""


class ScoringPort(Protocol):
    def score(self, request: Mapping[str, Any]) -> dict[str, Any]:
        """ScoreRequest -> ScoreResponse (both schema_version 1). Raises ScorerUnavailable."""


class QueuePort(Protocol):
    def send(self, body: str) -> None: ...
    def receive(self, max_messages: int = 1) -> list[Message]: ...
    def ack(self, receipt: str) -> None: ...
    def extend(self, receipt: str, seconds: int) -> None:
        """Heartbeat: push the visibility deadline of an in-flight message."""


class ObjectStorePort(Protocol):
    def put(self, key: str, data: bytes) -> None:
        """Write-once: raises ObjectExists if the key exists (doc 08 immutability)."""

    def get(self, key: str) -> bytes: ...  # KeyError if absent
    def list(self, prefix: str) -> list[str]: ...


class WarehousePort(Protocol):
    def upsert_events(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """MERGE on (tenant_id, event_id, revision); idempotent. Rows carry `payload`."""

    def events(self, tenant_id: str) -> list[dict[str, Any]]: ...

    def export_events(
        self, tenant_id: str, known_through: datetime, prefix: str, store: ObjectStorePort
    ) -> None:
        """Unload this tenant's events with known_at <= known_through as Parquet under
        `<prefix>events/` (doc 08). Never overwrites: an existing object is kept if identical."""


class CrmClientPort(Protocol):
    supports_idempotent_upsert: bool

    def upsert_note(
        self, tenant_id: str, external_ref: str, body: Mapping[str, Any]
    ) -> NoteReceipt: ...
    def find_note(self, tenant_id: str, external_ref: str) -> NoteReceipt | None: ...
    def events(
        self, tenant_id: str, *, cursor: str | None = None, limit: int = 200, cut: int | None = None
    ) -> dict[str, Any]:
        """One page {events, next_cursor, cut, has_more}; `cut` pins the first page."""
