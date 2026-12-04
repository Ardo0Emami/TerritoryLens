"""One canonical digest for CRM events: the importer, the demo seed and tests all use it, so a
seeded database and an import of the same event never disagree (REVISION_CONFLICT)."""

import hashlib
import json
from typing import Any

FIELDS = ("provider_id", "kind", "schema_version", "occurred_at", "known_at", "tombstone")


def event_digest(e: dict[str, Any]) -> str:
    """`e` is a vendor event dict (doc 07 section 4); payload is part of the digest."""
    body = {k: e.get(k) for k in FIELDS}
    body["payload"] = e.get("payload")
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()
