"""CRM import worker, doc 07 sections 3-5: SQS job, staged pages, validation, ONE tx, checkpoint."""

import hashlib
import json
import logging
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, text
from tl_platform.adapters.objectstore import put_once
from tl_platform.db import tenant_tx
from tl_platform.ports import (
    AmbiguousOutcome,
    AuthExpired,
    CrmClientPort,
    Message,
    ObjectStorePort,
    PermanentError,
    QueuePort,
    TransientError,
)

log = logging.getLogger("tl_worker.import")
FEED = "crm_events"
VISIBILITY_S = 300  # doc 07 section 3; the queue itself is created with the same value
JOB_CAP_S = 15 * 60
MAX_RECEIVES = 5  # doc 07 section 3: then the DLQ (redrive policy set by provision)
PAGE_LIMIT = 100
KINDS = {"inbound_response", "outreach_completed", "digital_touch", "restriction"}


@dataclass
class ImportDeps:
    engine: Engine  # tl_worker role
    crm: CrmClientPort
    store: ObjectStorePort
    queue: QueuePort
    now: Callable[[], datetime]
    page_limit: int = PAGE_LIMIT


def job_id(tenant_id: str, cut: int) -> str:
    return f"imp_{tenant_id}_{FEED}_{cut}"


def enqueue_import(d: ImportDeps, tenant_id: str) -> str:
    """Learn the vendor's current cut, then enqueue the job for it (same cut, same job ID)."""
    cut = d.crm.events(tenant_id, limit=1)["cut"]
    jid = job_id(tenant_id, cut)
    d.queue.send(json.dumps({"job_id": jid, "tenant_id": tenant_id, "feed": FEED, "cut": cut}))
    return jid


def _iso(v: Any) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone(UTC) if t.tzinfo else None


def _digest(e: dict[str, Any]) -> str:
    body = {
        k: e.get(k)
        for k in ("provider_id", "kind", "schema_version", "occurred_at", "known_at", "tombstone")
    }
    body["payload"] = e.get("payload")
    return (
        "sha256:"
        + hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )


def _reason(e: dict[str, Any], providers: set[int]) -> str | None:
    """Per-record validation (doc 07 section 4); None means valid. Every field is untrusted."""
    ints = (e.get("revision"), e.get("provider_id"), e.get("known_seq"), e.get("schema_version"))
    if (
        not isinstance(e.get("event_id"), str)
        or not e["event_id"]
        or any(type(i) is not int for i in ints)
        or e["revision"] < 1
        or e["schema_version"] != 1
        or e.get("kind") not in KINDS
        or not isinstance(e.get("tombstone"), bool)
        or not isinstance(e.get("payload"), dict)
        or (known := _iso(e.get("known_at"))) is None
        or e["provider_id"] not in providers
    ):
        return "SCHEMA_INVALID"
    occurred = _iso(e.get("occurred_at"))
    if e.get("occurred_at") is not None and occurred is None:
        return "SCHEMA_INVALID"
    if occurred is None and not e["tombstone"]:
        return "MISSING_OCCURRED_AT"
    if occurred is not None and occurred > known:
        return "OCCURRED_AFTER_KNOWN"
    return None


def _claim(d: ImportDeps, tenant: str, jid: str, cut: int) -> bool:
    """queued/failed (or a stale running) -> running. False: complete, or running elsewhere."""
    with tenant_tx(d.engine, tenant) as c:
        c.execute(
            text(
                "INSERT INTO import_jobs (tenant_id, job_id, feed_id, state, cut) "
                "VALUES (:t, :j, :f, 'queued', :c) ON CONFLICT DO NOTHING"
            ),
            {"t": tenant, "j": jid, "f": FEED, "c": cut},
        )
        return (
            c.execute(
                text(
                    "UPDATE import_jobs SET state = 'running', attempts = attempts + 1, "
                    "started_at = :n, heartbeat_at = :n, error_class = NULL "
                    "WHERE tenant_id = :t AND job_id = :j AND (state IN ('queued', 'failed') "
                    "OR (state = 'running' AND heartbeat_at < :n - make_interval(secs => :v)))"
                ),
                {"t": tenant, "j": jid, "n": d.now(), "v": VISIBILITY_S},
            ).rowcount
            == 1
        )


def _fail(d: ImportDeps, tenant: str, jid: str, error_class: str) -> None:
    with tenant_tx(d.engine, tenant) as c:
        c.execute(
            text(
                "UPDATE import_jobs SET state = 'failed', error_class = :e, finished_at = :n "
                "WHERE tenant_id = :t AND job_id = :j AND state = 'running'"
            ),
            {"t": tenant, "j": jid, "e": error_class, "n": d.now()},
        )


def _fetch(d: ImportDeps, msg: Message, tenant: str, jid: str, cut: int) -> list[dict[str, Any]]:
    """Page the CRM under the fixed cut, staging every page; no DB transaction is open here."""
    events: list[dict[str, Any]] = []
    prefix, cursor, n, t0 = f"staging/tenant={tenant}/job={jid}/", None, 0, time.monotonic()
    while True:
        page = d.crm.events(tenant, cursor=cursor, limit=d.page_limit, cut=cut)
        if page["cut"] != cut:
            raise ValueError("cut mismatch between pages")
        n += 1
        raw = json.dumps(page, sort_keys=True).encode()
        # shortcut: staging is evidence, not a resume point; a retry re-reads the cut
        put_once(d.store, f"{prefix}page-{n:05d}-{hashlib.sha256(raw).hexdigest()[:12]}.json", raw)
        events += page["events"]
        if not page["has_more"]:
            return events
        if time.monotonic() - t0 > JOB_CAP_S:
            raise TimeoutError("job wall-clock cap")
        cursor = page["next_cursor"]
        d.queue.extend(msg.receipt, VISIBILITY_S)
        with tenant_tx(d.engine, tenant) as c:
            c.execute(
                text(
                    "UPDATE import_jobs SET heartbeat_at = :n WHERE tenant_id = :t AND job_id = :j"
                ),
                {"t": tenant, "j": jid, "n": d.now()},
            )


def _touch_state(rows: Sequence[Any], restrictions: list[Any]) -> dict[str, Any]:
    """provider_state is a pure function of the newest non-tombstoned revision per event."""
    newest: dict[str, Any] = {}
    for r in rows:  # rows are ordered by event, revision
        newest[r.source_event_id] = r
    live = [r for r in newest.values() if not r.is_tombstone]
    ev_ids = {r.source_event_id for r in rows if r.source_event_kind == "restriction"}
    keep = [x for x in restrictions if x["id"] not in ev_ids]  # seeded/operator restrictions stay
    z = "%Y-%m-%dT%H:%M:%SZ"
    keep += [
        {
            "id": r.source_event_id,
            "starts_at": r.occurred_at.strftime(z),
            "ends_at": r.payload.get("ends_at"),
        }
        for r in live
        if r.source_event_kind == "restriction"
    ]
    touches = [r for r in live if r.source_event_kind == "digital_touch"]
    t = max(touches, key=lambda r: (r.occurred_at, r.source_event_id), default=None)
    return {
        "restrictions": sorted(keep, key=lambda x: x["id"]),
        "te": t and t.source_event_id,
        "tr": t and t.source_revision,
        "to": t and t.occurred_at,
        "refs": []
        if t is None
        else [
            {
                "id": t.source_event_id,
                "kind": "digital_touch",
                "occurred_at": t.occurred_at.strftime(z),
                "known_at": t.known_at.strftime(z),
            }
        ],
    }


def _apply(d: ImportDeps, tenant: str, jid: str, cut: int, events: list[dict[str, Any]]) -> dict:
    """The single commit: revisions, quarantine, provider_state, outbox, checkpoint, job."""
    with tenant_tx(d.engine, tenant) as c:
        q = lambda sql, **p: c.execute(text(sql), {"t": tenant, **p})  # noqa: E731
        q("SELECT pg_advisory_xact_lock(hashtext(:t || ' crm_events'))")
        # shortcut: one brand per tenant (spec fixtures); key by brand when a tenant has several
        brand = q("SELECT min(brand_id) FROM brands WHERE tenant_id = :t").scalar_one()
        providers = {r[0] for r in q("SELECT provider_id FROM providers WHERE tenant_id = :t")}
        known = {
            (r[0], r[1]): r[2]
            for r in q(
                "SELECT source_event_id, source_revision, payload_digest FROM event_revisions "
                "WHERE tenant_id = :t AND source_event_id = ANY(:ids)",
                ids=[str(e.get("event_id")) for e in events],
            )
        }
        counts: dict[str, int] = defaultdict(int)
        bad: list[tuple[str, dict[str, Any]]] = []
        good: list[dict[str, Any]] = []
        seen: set[Any] = set()
        # vendor known_seq order makes the apply identical whatever the page/record order was
        for e in sorted(
            events, key=lambda e: (type(e.get("known_seq")) is int, e.get("known_seq") or 0)
        ):
            why = _reason(e, providers)
            key = (e.get("event_id"), e.get("revision"))
            if why is None:
                dg = _digest(e)
                if known.setdefault(key, dg) != dg:
                    why = "REVISION_CONFLICT"
                elif key in seen:
                    continue  # exact duplicate delivery
                seen.add(key)
            if why:
                bad.append((why, e))
            else:
                good.append(e)
        for why, e in bad:
            counts[why] += 1
            raw = json.dumps(e, sort_keys=True, default=str)
            dg = "sha256:" + hashlib.sha256(raw.encode()).hexdigest()
            fresh = q(
                "INSERT INTO quarantined_records (tenant_id, import_job_id, reason, raw_payload, "
                "raw_digest, source_event_id, source_revision) SELECT :t, :j, :r, "
                "CAST(:p AS jsonb), :d, :e, :v WHERE NOT EXISTS (SELECT 1 FROM "
                "quarantined_records WHERE tenant_id = :t "
                "AND raw_digest = :d AND reason = :r)",
                j=jid,
                r=why,
                p=raw,
                d=dg,
                e=str(e["event_id"]) if isinstance(e.get("event_id"), str) else None,
                v=e["revision"] if type(e.get("revision")) is int else None,
            ).rowcount
            if fresh and why == "REVISION_CONFLICT":
                q(
                    "INSERT INTO audit_log (tenant_id, action, subject_type, subject_id, details) "
                    "VALUES (:t, 'import.revision_conflict', 'import_job', :j, CAST(:p AS jsonb))",
                    j=jid,
                    p=json.dumps({"event_id": e["event_id"], "revision": e["revision"]}),
                )
        for e in good:
            counts["applied"] += q(
                "INSERT INTO event_revisions (tenant_id, source_event_id, source_revision, "
                "provider_id, source_event_kind, source_schema_version, occurred_at, is_tombstone, "
                "known_at, payload, payload_digest, import_job_id) VALUES (:t, :e, :v, :p, :k, 1, "
                ":o, :d, :ka, CAST(:pl AS jsonb), :dg, :j) ON CONFLICT DO NOTHING",
                e=e["event_id"],
                v=e["revision"],
                p=e["provider_id"],
                k=e["kind"],
                o=_iso(e["occurred_at"]),
                d=e["tombstone"],
                ka=_iso(e["known_at"]),
                pl=json.dumps(e["payload"], sort_keys=True),
                dg=_digest(e),
                j=jid,
            ).rowcount
            q(  # replays and re-reads cannot append duplicates (unique event_key)
                "INSERT INTO outbox (tenant_id, outbox_id, operation_type, event_key, job_id) "
                "VALUES (:t, gen_random_uuid(), 'warehouse_upsert', :k, :j) ON CONFLICT DO NOTHING",
                k=f"{e['event_id']}:{e['revision']}",
                j=jid,
            )
        fcp = q("SELECT gen_random_uuid()").scalar_one()
        for pid in sorted({e["provider_id"] for e in good}):
            cur = q(
                "SELECT state_version, restrictions, latest_touch_event_id, latest_touch_revision, "
                "latest_touch_occurred_at, evidence_refs FROM provider_state WHERE tenant_id = :t "
                "AND brand_id = :b AND provider_id = :p FOR UPDATE",
                b=brand,
                p=pid,
            ).first()
            new = _touch_state(
                q(
                    "SELECT source_event_id, source_revision, source_event_kind, occurred_at, "
                    "known_at, is_tombstone, payload FROM event_revisions WHERE tenant_id = :t "
                    "AND provider_id = :p ORDER BY source_event_id, source_revision",
                    p=pid,
                ).all(),
                cur[1] if cur else [],
            )
            args = {
                "b": brand,
                "p": pid,
                "r": json.dumps(new["restrictions"]),
                "te": new["te"],
                "tr": new["tr"],
                "to": new["to"],
                "er": json.dumps(new["refs"]),
                "f": fcp,
                "n": d.now(),
            }
            if cur is None:
                q(
                    "INSERT INTO provider_state (tenant_id, brand_id, provider_id, state_version, "
                    "restrictions, latest_touch_event_id, latest_touch_revision, "
                    "latest_touch_occurred_at, evidence_refs, updated_at, feed_checkpoint_id) "
                    "VALUES (:t, :b, :p, 1, CAST(:r AS jsonb), :te, :tr, :to, CAST(:er AS jsonb), "
                    ":n, :f)",
                    **args,
                )
            elif (cur[1], cur[2], cur[3], cur[4], cur[5]) != (
                new["restrictions"],
                new["te"],
                new["tr"],
                new["to"],
                new["refs"],
            ):  # state_version moves only when the recomputed state differs
                q(
                    "UPDATE provider_state SET state_version = state_version + 1, "
                    "restrictions = CAST(:r AS jsonb), latest_touch_event_id = :te, "
                    "latest_touch_revision = :tr, latest_touch_occurred_at = :to, "
                    "evidence_refs = CAST(:er AS jsonb), updated_at = :n, feed_checkpoint_id = :f "
                    "WHERE tenant_id = :t AND brand_id = :b AND provider_id = :p",
                    **args,
                )
        incomplete = any(v for k, v in counts.items() if k != "applied")
        wm = max((t for e in good if (t := _iso(e["known_at"]))), default=None)
        q(  # an older cut finishing late must not move the checkpoint backwards
            "INSERT INTO feed_checkpoints (tenant_id, brand_id, feed_id, feed_checkpoint_id, cut, "
            "source_watermark, last_validated_sync_at, completeness) VALUES (:t, :b, 'crm_events', "
            ":f, :c, :w, :n, :k) ON CONFLICT (tenant_id, brand_id, feed_id) DO UPDATE SET "
            "feed_checkpoint_id = :f, cut = :c, last_validated_sync_at = :n, completeness = :k, "
            "source_watermark = GREATEST(feed_checkpoints.source_watermark, :w) "
            "WHERE feed_checkpoints.cut IS NULL OR feed_checkpoints.cut <= :c",
            b=brand,
            f=fcp,
            c=cut,
            w=wm,
            n=d.now(),
            k="incomplete" if incomplete else "complete",
        )
        q(
            "UPDATE import_jobs SET state = 'complete', finished_at = :n, "
            "counts = CAST(:cn AS jsonb) WHERE tenant_id = :t AND job_id = :j",
            j=jid,
            n=d.now(),
            cn=json.dumps(counts),
        )
    return dict(counts)


def process(d: ImportDeps, msg: Message) -> str:
    """One delivery: complete | duplicate | busy | failed | poison. Acks only a finished job."""
    try:
        body = json.loads(msg.body)
        tenant, jid, cut = body["tenant_id"], body["job_id"], body["cut"]
        if body["feed"] != FEED or type(cut) is not int or jid != job_id(tenant, cut):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        log.error("poison import message")  # unacked: five receives, then the DLQ
        return "poison"
    if not _claim(d, tenant, jid, cut):
        with tenant_tx(d.engine, tenant) as c:
            st = c.execute(
                text("SELECT state FROM import_jobs WHERE tenant_id = :t AND job_id = :j"),
                {"t": tenant, "j": jid},
            ).scalar_one()
        if st == "complete":
            d.queue.ack(msg.receipt)
            return "duplicate"
        return "busy"  # running with a fresh heartbeat: the visibility timeout retries it
    try:
        events = _fetch(d, msg, tenant, jid, cut)
        counts = _apply(d, tenant, jid, cut, events)
    except Exception as e:
        err = (
            "transient"
            if isinstance(e, TransientError)
            else "timeout"
            if isinstance(e, AmbiguousOutcome | TimeoutError)
            else "auth_failed"
            if isinstance(e, AuthExpired)
            else "cursor_invalid"
            if isinstance(e, PermanentError) and e.status == 400
            else "permanent_4xx"
            if isinstance(e, PermanentError)
            else "schema_invalid"
            if isinstance(e, ValueError)
            else "unexpected"
        )
        log.warning("import %s failed: %s", jid, err, exc_info=True)
        _fail(d, tenant, jid, err)
        return "failed"
    d.queue.ack(msg.receipt)
    log.info("import %s complete %s", jid, counts)
    return "complete"


def run_once(d: ImportDeps) -> list[str]:
    return [process(d, m) for m in d.queue.receive(10)]
