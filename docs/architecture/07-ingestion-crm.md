# 07 · Ingestion, queue and CRM integration

## Purpose

Defines the synthetic CRM service (`crm_mock`), the SQS-driven import pipeline that turns vendor events into `event_revisions` and `provider_state`, and the CRM note adapter used by the outbox (doc 06). Every response from the CRM is untrusted input and is validated before use.

## Scope / non-goals

In scope: crm_mock API and fault scripts, import job lifecycle, duplicate/out-of-order handling, quarantine, watermarks, warehouse upsert delivery, HTTP client policy, note adapter contract, DLQ redrive and reconciliation. Out of scope: outbox leasing and commit protocol (doc 06), analytics export (doc 08), infrastructure for SQS/S3 (doc 11). Runs as `svc_import` (import worker) and `svc_delivery` (outbox dispatcher) inside `tl_worker`; the mock is `tl_crm_mock`.

## 1. crm_mock service API

Base path `/v1`; JSON; all timestamps UTC `Z`. Page size default 100, max 200 (larger values are clamped, not rejected).

| Endpoint | Purpose |
| --- | --- |
| `POST /oauth/token` | Client credentials grant (JSON body `{client_id: <tenant_id>, client_secret}`); returns `{access_token, expires_in}`. Tokens are bound to one tenant and expire (default 300 s). |
| `GET /v1/events?cursor=&limit=&cut=` (`cut` is an integer `known_seq`, honored on the first page only) | Authenticated event read. Returns `{events[], next_cursor, cut, has_more}`. |
| `PUT /v1/notes/{external_ref}` | Idempotent note upsert. Returns `{receipt_id, external_ref, created, updated_at}`; `201` on create, `200` on repeat with identical body, `409` if the body differs from the stored one for that ref. |
| `GET /v1/notes/{external_ref}` | Read back a note (used by reconciliation). `404` if absent. |
| `POST /v1/notes` | **No-idempotency variant** (see section 7). Creates a new note every call; no external ref honored. Mounted only when `crm_mock` runs with `NOTE_MODE=non_idempotent`. |

Event shape (every field untrusted):

```json
{"event_id": "e-8841", "revision": 2, "provider_id": 1042, "kind": "inbound_response",
 "schema_version": 1, "occurred_at": "2026-01-06T10:00:00Z", "known_at": "2026-01-06T10:10:00Z",
 "known_seq": 90311, "tombstone": false, "payload": {}}
```

**Cursor.** Opaque, base64url of `{tenant_id, last_known_seq, cut_seq}` plus HMAC-SHA256 under a server key. Presented with a token of a different tenant, or tampered, returns `400 invalid_cursor`. The client never parses it. **Fixed cut.** The first page (no cursor) returns `cut`, the highest `known_seq` at that instant; subsequent pages are served only up to `cut`, so events arriving mid-import belong to the next cut.

**Test-only controls.** `/_fixtures` and `/_faults` routers are mounted only when `APP_ENV in {demo, test}` and `CRM_MOCK_CONTROLS` is true; otherwise they are not registered (404) and startup fails if `APP_ENV=production` and `CRM_MOCK_CONTROLS` is true. They require a separate `X-Control-Token` (`CRM_MOCK_CONTROL_TOKEN`).

| Endpoint | Purpose |
| --- | --- |
| `POST /_fixtures/load` | Load a named fixture set (e.g. `golden`) per tenant |
| `GET /_fixtures/state` | Inspect events, stored notes with receipts, call counters |
| `POST /_fixtures/clock` | Set or advance the mock clock (demo/test reproducibility) |
| `POST /_fixtures/reset` | Wipe notes, counters and faults; reload seed |
| `PUT /_faults` / `GET /_faults` / `DELETE /_faults` | Install, read, clear the fault script |

## 2. Fault script format

```json
{
  "script_id": "golden-friday-note",
  "rules": [
    {"match": {"method": "PUT", "path": "/v1/notes/*", "nth": [1]},
     "action": {"type": "status", "status": 429, "headers": {"Retry-After": "2"}}},
    {"match": {"method": "PUT", "path": "/v1/notes/*", "nth": [2]},
     "action": {"type": "timeout_after_commit", "hold_ms": 30000}},
    {"match": {"method": "GET", "path": "/v1/events", "nth": [3]},
     "action": {"type": "status", "status": 503}},
    {"match": {"method": "*", "path": "*", "nth": [5]},
     "action": {"type": "expire_auth"}},
    {"match": {"method": "GET", "path": "/v1/events", "nth": [1]},
     "action": {"type": "repeat_events", "count": 2}},
    {"match": {"method": "GET", "path": "/v1/events", "nth": [2]},
     "action": {"type": "reorder_events"}},
    {"match": {"method": "GET", "path": "/v1/events", "nth": [4]},
     "action": {"type": "delay", "delay_ms": 3000}}
  ]
}
```

`nth` counts matching calls per script (1-based) and is deterministic; `match` supports `*` globs and optional `tenant_id`. Actions: `status` (any 4xx/5xx with headers), `expire_auth` (401 and invalidate the current token), `delay` (sleep then answer normally), `repeat_events` (duplicate each event in the page `count` times; across pages is not implemented), `reorder_events` (reverse revision order in a page), `timeout_after_commit` (apply the write, store the note, then hold for `hold_ms` and answer 504, by which time the client has timed out). Scripts and `nth` counters are in-process and are cleared by `/_fixtures/reset`; `PUT /_faults` restarts the counters.

## 3. Import job flow

Job ID is stable: `imp_<tenant_id>_<feed>_<cut>`; a scheduler enqueue for the same cut yields the same ID. The SQS message is `{job_id, tenant_id, feed, cut}`: `enqueue-import` reads the vendor's current cut (one `limit=1` page) to build the ID, and the worker pins every page to that `cut`. The queue is a standard queue (at-least-once, unordered), so the worker treats every delivery as possibly duplicate or stale.

| Parameter | Value |
| --- | --- |
| Visibility timeout | 300 s, extended by heartbeat (`ChangeMessageVisibility`) every 100 s while running |
| `maxReceiveCount` | 5, then DLQ `tl-import-dlq` |
| Page timeout | connect 3 s, read 10 s (section 6) |
| Job wall-clock cap | 15 min; exceeding it fails the attempt (message becomes visible again) |

`import_jobs(tenant_id, job_id, state, cut, attempts, error_class, started_at, finished_at)` is the durable status. A crashed run is reclaimed once its `heartbeat_at` is older than the visibility timeout (the heartbeat is written after each page). Claim: `INSERT ... ON CONFLICT DO NOTHING`, then `UPDATE import_jobs SET state='running' WHERE state IN ('queued','failed') ...`; a delivery that finds `complete` deletes the message and exits; one that finds `running` with a fresh heartbeat returns without deleting (visibility timeout will retry it).

```mermaid
sequenceDiagram
    autonumber
    participant Q as SQS
    participant W as Import worker
    participant M as CRM (crm_mock)
    participant S as Stage (S3 tenant prefix)
    participant P as PostgreSQL
    Q->>W: message {job_id, tenant_id}
    W->>P: claim job (state queued to running)
    W->>P: read feed_checkpoints (cursor, last cut)
    W->>M: GET /v1/events (no cursor)
    M-->>W: page 1 + cut
    loop until has_more = false
        W->>M: GET /v1/events?cursor&cut
        M-->>W: page n
        W->>W: validate schema, tenant, digest
        W->>S: write staged page + validation result
        W->>Q: extend visibility
    end
    Note over W,S: input is complete for the fixed cut
    W->>P: BEGIN (SET LOCAL tenant)
    W->>P: lock provider_state rows FOR UPDATE (sorted by provider_id)
    W->>P: INSERT event_revisions ON CONFLICT DO NOTHING (conflicts to quarantine)
    W->>P: recompute provider_state, bump state_version if changed
    W->>P: INSERT outbox warehouse_upsert per new event/revision
    W->>P: UPSERT feed_checkpoints (cursor, cut, source_watermark, last_validated_sync_at, completeness, new feed_checkpoint_id)
    W->>P: UPDATE import_jobs state=complete
    W->>P: COMMIT
    W->>Q: DeleteMessage
```

Each attempt re-reads the whole cut from the first page (the cursor is opaque, so nothing resumes from a checkpoint cursor); duplicates are no-ops. Staged page objects are evidence, named with a content hash so a retry never overwrites. A checkpoint is written only if the job's cut is not older than the stored one.

If anything fails before COMMIT the transaction rolls back, `feed_checkpoints` is unchanged, the job goes `failed` (or stays `running` until visibility lapses) and the message is retried against the same cut ID. A crash between COMMIT and DeleteMessage causes a redelivery that finds `complete` and exits. The staged input is idempotent to rewrite. An interrupted partial import therefore never moves the successful feed cut.

## 4. Duplicates, out-of-order, quarantine

- `event_revisions` PK is `(tenant_id, source_event_id, source_revision)` with a `payload_digest`. Same key and same digest: no-op (idempotent). Same key and different digest: the incoming record goes to `quarantined_records` with `reason='REVISION_CONFLICT'` (both digests stored) and the stored row is kept.
- `payload_digest` is the sha256 of the canonical JSON of `provider_id, kind, schema_version, occurred_at, known_at, tombstone, payload`; `known_at` is the vendor's value (needed for golden cuts), `known_seq` is assigned in vendor order so any page order applies identically. A `REVISION_CONFLICT` does not fail the job (doc 02's `error_class=revision_conflict` is superseded): the job completes, the record is quarantined once, `audit_log` gets `import.revision_conflict`, `import_jobs.counts` carries per-reason counts and the feed is `incomplete`.
- Pages may arrive in any order and events within a page may be reordered. `provider_state` is a pure function of the set of non-superseded revisions: for each `source_event_id` the highest `source_revision` wins (tombstone removes it), never "last applied wins". Replaying the same cut in any order yields identical state; `state_version` increments only when the recomputed state differs.
- Whole-job rejects (no apply, job `failed`, `error_class=schema_invalid` or `cursor_invalid`): malformed page envelope, cut mismatch between pages, tenant mismatch on the cursor.
- Per-record quarantine reasons (00): `SCHEMA_INVALID` (also unknown provider; the vendor-`known_at`-in-the-future bound is not implemented), `REVISION_CONFLICT`, `MISSING_OCCURRED_AT`, `OCCURRED_AFTER_KNOWN`. Valid records of the same cut are applied and the checkpoint advances, but the feed's `feed_checkpoints.completeness` is set to `incomplete`, which makes readiness `needs_review` with `FEED_INCOMPLETE` until an operator resolves the record (re-import after fix, or explicit discard with audit) and a later validated sync sets it back to `complete`.

## 5. Watermarks and warehouse upsert

`feed_checkpoints` holds two independent rows per tenant and brand: `feed_id='crm_events'` (cursor, `cut`, `source_watermark` = max `known_at` applied, `last_validated_sync_at` = job finish time, `completeness`) and `feed_id='warehouse_delivery'` (highest contiguous `outbox.seq` of `warehouse_upsert` items in `synced`). Freshness (doc 02/03) uses `last_validated_sync_at`; analytics lag uses the warehouse row. A stalled warehouse never makes the feed stale, and a stale feed never blocks warehouse delivery.

The outbox row carries no payload; delivery joins `event_revisions` and sends `{provider_id, event_type, occurred_at, known_at, is_tombstone, plan_ref}`. `warehouse_upsert` outbox rows are created in the apply transaction with `event_key = '<event_id>:<revision>'` (unique per tenant and operation type, so a replayed apply cannot append duplicates). Delivery to Snowflake uses `MERGE ... ON (tenant_id, event_id, revision)` (local adapter: `INSERT ... ON CONFLICT (tenant_id, event_id, revision) DO UPDATE`), batched. Crash after warehouse success but before the fenced outbox update: the lease expires, the batch is re-sent, the upsert rewrites identical rows. Leasing, fencing and backoff are exactly those of doc 06.

## 6. HTTP client policy (`tl_worker.http`)

| Aspect | Policy |
| --- | --- |
| Timeouts | connect 3 s, read 10 s, total per call 15 s; no unbounded waits |
| Retry-After | Honored for 429/503 when present; delay = `min(Retry-After, 60 s)` plus up to 10% jitter. Invalid or missing: use backoff |
| Backoff | `min(30 s, 1 s × 2^n) × U(0.5, 1.0)`; max 4 in-call retries; beyond that the failure is returned to the outbox/job level (which has its own backoff) |
| Transient | 408, 425, 429, 500, 502, 503, 504, connect/read timeouts, connection reset |
| Permanent | Other 4xx (400, 403, 404 except note GET, 409 body-conflict, 422): no retry, `error_class=permanent_4xx`, outbox `failed` / job `failed` |
| Auth | 401 triggers exactly one token refresh per operation (one outbox attempt or one import job page loop); a second 401 yields `auth_failed`, non-retried in-call |
| Response handling | Size cap 2 MiB, content-type check, strict Pydantic validation; unknown or extra fields ignored, missing required fields are invalid |
| Logging | Never log tokens; log `job_id`/`outbox_id`, status, attempt |

## 7. CRM note adapter contract

```python
class CrmNoteAdapter(Protocol):
    supports_idempotent_upsert: bool
    def upsert_note(self, tenant_id: str, external_ref: str, body: NoteBody) -> NoteReceipt: ...
    def find_note(self, tenant_id: str, external_ref: str) -> NoteReceipt | None: ...

class NoteReceipt(TypedDict):  receipt_id: str; external_ref: str; remote_updated_at: str
# raises: TransientError(retry_after: float | None), PermanentError(status: int),
#         AuthExpired, AmbiguousOutcome (request sent, no definitive response)
```

`external_ref` is always `decision_id`. Result handling in the dispatcher:

| Outcome | Idempotent adapter (`PUT /v1/notes/{ref}`) | Non-idempotent adapter (`POST /v1/notes`) |
| --- | --- | --- |
| Success | `synced`, receipt persisted | `synced`, receipt persisted |
| TransientError | `pending`, backoff | `pending` only if the failure occurred before the request was sent (connect error) or the server returned 429/503 (documented as not processed); else treated as ambiguous |
| AmbiguousOutcome (timeout after send) | `pending`; retry with the same ref (safe) | `unknown`; no automatic resend |
| PermanentError | `failed` | `failed` |

For `unknown`, reconciliation (`python -m tl_worker reconcile [--resend | --abandon]`) uses `find_note`; for the non-idempotent variant `find_note` is a best-effort search by decision ID embedded in the note body. Result: found, then `synced` with the discovered receipt; not found and operator confirms, then `pending` (explicit resend) or `failed`. The receipt is written in the same fenced update that moves the state to `synced`. The golden scenario uses the idempotent variant: 429 then success-with-timeout then retry with the same ref gives one stored note and one receipt.

## 8. DLQ redrive and reconciliation procedures

**DLQ redrive** (operator, `scripts/dlq_redrive.py`, audited):
1. Inspect: list DLQ messages with `job_id`, receive count, last `import_jobs.error_class`.
2. Fix cause (credentials, bad vendor data quarantined, code fix).
3. Redrive with the SQS StartMessageMoveTask API to the source queue; messages keep the original `job_id`, so duplicates of completed jobs are no-ops.
4. Confirm `import_jobs.state=complete` and `feed_checkpoints.crm_events` advanced; dispositions are written to `audit_log`.
Never redrive by constructing new job IDs.

**Reconciliation** (`tl reconcile`, operator role):
- Notes: for each outbox item in `unknown` (and `failed` with ambiguous history), call `find_note`, then settle as in section 7; every settlement is an `audit_log` entry plus a `delivery_attempts` row.
- Warehouse: compare `outbox` `warehouse_upsert` `synced` count and max `known_seq` per tenant to warehouse `(tenant_id, event_id, revision)` row count; missing keys are re-enqueued by setting the outbox item to `pending`; extra keys are reported, not deleted.
- Feed: compare `event_revisions` max `known_seq` to vendor `cut`; a gap triggers a new import job for the next cut.

## Failure modes

| Failure | Behavior |
| --- | --- |
| Duplicate SQS delivery | Second worker sees `complete` or fresh `running`; no double apply |
| Worker crash mid-stage | Visibility lapses, retry restages same cut; no checkpoint change |
| Worker crash mid-apply | Transaction rolls back; checkpoint unchanged |
| Vendor changes data for same revision | Quarantined `REVISION_CONFLICT`; provider marked incomplete |
| Vendor cursor expires or is tampered | Job `failed` `cursor_invalid`; next attempt restarts from last checkpoint |
| Poison message | 5 receives then DLQ, alert |
| Warehouse down | Outbox `pending` with backoff; feed freshness unaffected |

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-10 | `tests/integration/test_import_pages.py`: `::test_duplicate_and_out_of_order_pages_same_state` (fault `repeat_events`, `reorder_events`), `::test_conflicting_revision_quarantined`; `test_import_interrupt.py::test_interrupted_import_keeps_checkpoint` (kill worker mid-stage and mid-apply); `test_warehouse_replay.py::test_warehouse_replay_after_ambiguous_success` (fail after MERGE, expect identical warehouse rows after replay) |
| AC-11 | `tests/integration/test_crm_faults.py`: `::test_429_then_timeout_after_commit_one_external_note` (script in section 2; asserts one decision, exactly one note in `/_fixtures/state`, persisted receipt and durable `delivery_attempts`, visible delivery status `synced`), `::test_expired_auth_single_refresh`, `::test_permanent_4xx_fails_without_retry`, `::test_retries_exhausted_or_dlq_then_recovery`; `test_crm_two_workers.py::test_two_workers_one_note_lease_expiry_survived` (at least two workers, lease expiry mid-call, one remote note); `test_crm_reconcile.py::test_non_idempotent_adapter_marks_unknown_and_reconciles` (no blind retry) |

## Open questions

1. Staging location (S3 tenant prefix assumed) versus an unlogged PostgreSQL table; S3 assumed to keep doc 11 IAM prefixes uniform.
