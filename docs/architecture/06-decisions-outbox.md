# 06 · Decisions, concurrency and outbox delivery

## Purpose

Defines how a `prioritize` or `defer` decision is committed exactly once under concurrency, and how its CRM note is delivered after commit without ever holding a transaction open across network I/O. The decision, audit entry and outbox item are one atomic unit; delivery is a separate, leased, fenced process.

## Scope / non-goals

In scope: preview-then-commit protocol, lock order, idempotency, validity limit, outbox leasing, pre-dispatch recheck, delivery states, note payload, race testing. Out of scope: preview computation (doc 03), HTTP shapes (doc 04), CRM wire protocol and import flow (doc 07), RLS policies (doc 02). Runs as `tl_app` (commit) and `tl_worker` (dispatch); both `NOBYPASSRLS`, tenant context set with `set_config('app.tenant_id', :t, true)` (transaction-local, doc 02) per transaction.

## 1. Data touched

```sql
-- previews (written outside the commit txn; immutable except set-once consumed_by_key; full column list in doc 02)
previews(tenant_id, preview_id, actor_id, provider_id, snapshot_id, snapshot_row,
         as_of, eval_time, known_cut,
         policy_version, model_version, provider_state_version, feed_checkpoint_id,
         outcome jsonb,                -- readiness, reasons, score, evidence_ids
         freshness_expires_at, rule_valid_until, expires_at /* issue + PREVIEW_TTL_SECONDS = 120 s */,
         consumed_by_key,
         PRIMARY KEY (tenant_id, preview_id))

-- decisions (immutable after commit)
decisions(tenant_id, decision_id, actor_id, idempotency_key, payload_digest bytea,
          action, provider_id, territory_id, snapshot_id, snapshot_row,
          preview_id, policy_version, model_version, state_version,
          feature_version, decision_version, evidence_ids text[], recorded_at,
          UNIQUE (tenant_id, actor_id, idempotency_key))

-- outbox (mutable delivery state only)
outbox(tenant_id, outbox_id uuid, seq bigserial, operation_type, event_key text,
       decision_id, state, attempts int, next_attempt_at, leased_until,
       lease_token uuid, remote_receipt jsonb, error_class, last_error,
       created_at, updated_at,
       UNIQUE (tenant_id, operation_type, event_key))
```

`outbox.state` uses the canonical delivery states. "In flight" is `state='pending' AND leased_until > now()`; there is no separate `leased` state. `event_key` for `crm_note` is the decision ID.

## 2. Prioritize commit protocol

The client sends `POST /v1/decisions` with `Idempotency-Key`, `preview_id`, `action=prioritize`. Preview computation and all reads that build `previews` happen before the transaction, in short read-only transactions. No network I/O (scorer, CRM, S3) occurs inside the commit transaction; the scorer result is already frozen in `previews.outcome`.

**Lock order (fixed, never reversed anywhere in the codebase; matches 00):**
1. idempotency lock: `pg_advisory_xact_lock(hashtextextended(tenant_id||':'||actor_id||':'||idempotency_key, 0))`
2. `policy_pointer` row `(tenant_id, brand_id)`: `SELECT ... FOR SHARE`
3. `provider_state` row `(tenant_id, brand_id, provider_id)`: `SELECT ... FOR SHARE`

Publishers take `policy_pointer ... FOR UPDATE` (doc 09) and the import apply transaction takes `provider_state ... FOR UPDATE` (doc 07). Neither takes the other's lock, and both take at most one of the three, so no cycle is possible. A publish or state update therefore either completes before the commit takes its share lock (commit sees the new version and rejects the stale preview) or waits for the commit to finish (commit used the old versions and was valid at that instant).

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as API (tl_app)
    participant P as PostgreSQL
    C->>A: POST /v1/providers/{id}/decision-preview (territory, snapshot)
    A->>P: read-only txns: scope, snapshot row, state, policy, freshness
    A->>A: tl_decision evaluate(eval_time, known_cut)
    A->>P: INSERT previews (own short txn)
    A-->>C: preview_id, valid_until, versions
    C->>A: POST /decisions (Idempotency-Key, preview_id)
    A->>P: BEGIN, set app.tenant_id (transaction-local)
    A->>P: reauthorize (membership, role, brand, territory)
    A->>P: advisory xact lock (tenant, actor, key)
    A->>P: lock policy_pointer FOR SHARE
    A->>P: lock provider_state FOR SHARE
    A->>P: SELECT decision by (tenant, actor, key)
    alt existing, same digest
        A-->>C: 200 original result (already reauthorized)
    else existing, different digest
        A->>P: ROLLBACK
        A-->>C: 409 idempotency_key_reuse
    else new key
        A->>P: recheck scope, policy pointer, model, state_version, freshness, preview validity
        alt any recheck fails
            A->>P: ROLLBACK
            A-->>C: 409 dependency_changed (refresh hint) or 403/409 other
        else all valid
            A->>P: INSERT decisions + audit_log + outbox(crm_note, pending)
            A->>P: COMMIT
            A-->>C: 201 decision, delivery_status=pending
        end
    end
```

**Recheck list inside the transaction (all must hold, evaluated in this order, first failure wins):**

| # | Check | Failure |
| --- | --- | --- |
| 1 | Membership active, role `rep` (doc 04: preview and commit are rep routes), territory still in scope | 403 `forbidden` for the role, 404 `not_found` for scope (doc 04 privacy rule) |
| 2 | `preview.tenant_id/actor_id` match the caller; preview row exists; not consumed by a different key | 404 `not_found` / 400 `preview_invalid` / 409 `preview_consumed` |
| 3 | `policy_pointer.policy_version == preview.policy_version` | 409 `dependency_changed`, `changed: ["policy_version"]` |
| 4 | Active `model_version` (from `feature_flags`/snapshot) equals `preview.model_version` | 409 `dependency_changed`, `changed: ["model_version"]` |
| 5 | `provider_state.state_version == preview.provider_state_version` | 409 `dependency_changed`, `changed: ["provider_state"]` |
| 6 | Feed fresh and complete at `now()`: `now() < preview.freshness_expires_at`, and the preview's `feed_checkpoint_id` is still current with `feed_checkpoints.completeness = 'complete'` | 409 `dependency_changed`, `changed: ["feed"]` |
| 7 | `now() < valid_until` (section 4) | 409 `preview_expired` |
| 8 | Preview outcome was `eligible` | 409 `preview_not_eligible` |

`now()` is read once at step 1 from the application clock (`SystemClock` in production, the demo clock in demo/test, so the golden timeline can be replayed) and stored as `decisions.recorded_at`; DB-clock reads would make every January 2026 preview expired in the demo. The preview row is then locked `FOR UPDATE` last, after the three locks above (only commits take it, always after their advisory lock, so no cycle). `details.changed` lists every dependency that moved (checks 3 to 6), not only the first. The 409 body is the doc 04 envelope; `details.changed` names what moved so the UI can offer an actionable refresh by re-running the preview (doc 05). Any exception rolls back everything; no decision without outbox and no outbox without decision can exist (also enforced by a deferred constraint trigger asserting that every `prioritize` decision has exactly one `crm_note` outbox row).

## 3. Defer flow

`defer` uses the same endpoint, reauthorization, idempotency lock and digest rules. Differences: no `preview_id` is required; steps 3 to 8 are skipped because deferring is always safe (it only records intent not to act); the decision stores the *current* `policy_version`, `model_version`, `state_version` read under the same share locks so the record is still a durable replay reference; the transaction writes `decisions` + `audit_log` and **no outbox row** (no CRM note is sent for a defer). The response has `delivery.state = deferred` and no outbox id (doc 04 section 7.5 wins over an earlier `delivery_status=null`).

## 4. Validity limit

```
valid_until = min(preview.expires_at,            -- preview TTL, 120 s (PREVIEW_TTL_SECONDS)
                  preview.freshness_expires_at,  -- last_validated_sync_at + freshness window from policy
                  preview.rule_valid_until)      -- earliest time-based rule edge (cooldown end, restriction end) computed by tl_decision
```

`tl_decision` returns `rule_valid_until` as part of the evaluation (doc 03); it is `null` when no rule edge is ahead. The commit enforces `now() < valid_until` strictly. The limit is stored on `previews` and echoed to the client; the client never supplies it.

## 5. Idempotency

- Key scope is `(tenant_id, actor_id, idempotency_key)`, enforced by the unique constraint on `decisions`; the advisory lock serializes concurrent first-time inserts so the loser sees the winner's committed row instead of a unique violation.
- `payload_digest = sha256(canonical_json({action, provider_id, territory_id, snapshot_id, snapshot_row, preview_id}))`, canonical JSON = UTF-8, sorted keys, no insignificant whitespace, integers only (no floats exist in the payload).
- Identical digest: reauthorization (check 1) still runs, then the stored decision is returned as `200` with `replayed: true`. Staleness checks are not re-run; the decision is historical. If reauthorization fails the caller gets 403, never the stored result.
- Different digest, same key: `409 idempotency_key_reuse`; nothing is written.
- Keys are retained for the life of the decision row (no TTL purge in v1).

## 6. Outbox leasing

The dispatcher (`tl_worker.outbox`, started by `python -m tl_worker dispatcher`) runs N concurrent loops; it claims per tenant (RLS) and only `crm_note` rows (`warehouse_upsert` stays with `tl_worker.delivery`). Claim:

```sql
WITH c AS (
  SELECT tenant_id, outbox_id FROM outbox
  WHERE state = 'pending' AND next_attempt_at <= now()
    AND (leased_until IS NULL OR leased_until < now())
  ORDER BY next_attempt_at, seq
  LIMIT $batch
  FOR UPDATE SKIP LOCKED)
UPDATE outbox o SET lease_token = gen_random_uuid(),
       leased_until = now() + $lease,        -- 60 s
       attempts = attempts + 1, updated_at = now()
FROM c WHERE o.tenant_id = c.tenant_id AND o.outbox_id = c.outbox_id
RETURNING o.*;
```

The claim commits immediately; the lock is held only for the claim statement. The worker holds the returned `lease_token` for the duration of the attempt. For long calls the worker may extend the lease with `UPDATE ... SET leased_until = ... WHERE outbox_id = $1 AND lease_token = $2`.

**Fenced finalization.** Every state write is conditioned on the token:

```sql
UPDATE outbox SET state = $new, remote_receipt = $r, error_class = $e,
       lease_token = NULL, leased_until = NULL, next_attempt_at = $next, updated_at = now()
WHERE tenant_id = $t AND outbox_id = $id AND lease_token = $token;   -- rowcount 0 => superseded
```

If rowcount is 0 the worker discards its result, writes nothing to `delivery_attempts`, and logs `lease_superseded`. `delivery_attempts` insert (`attempt_no` = highest existing + 1, so an operator retry that resets `attempts` never collides) happens in the same transaction as a successful fenced update. Leases are not extended during a call; the fence covers a call that outlives its lease. A lease that expired and was re-claimed has a new token, so the old worker's late receipt cannot land. The CRM is safe against the duplicate call because the external reference is the decision ID (doc 07).

**Retry and backoff.** Transient failure (timeout before response is *not* transient for non-idempotent adapters, see doc 07): `state` stays `pending`, `next_attempt_at = now() + min(900 s, 5 s × 2^(attempts-1)) × U(0.5, 1.0)`, or the server `Retry-After` when larger (capped at 900 s). `attempts >= 8` or a permanent 4xx moves to `failed` with `error_class` in `{permanent_4xx, attempts_exhausted, auth_failed}`. `failed` is replayable by an operator (`POST /v1/outbox/{id}/retry` resets to `pending`, `attempts=0`, audit entry).

## 7. Pre-dispatch recheck and `deferred`

After claiming a `crm_note` item and before any network call, the worker opens a short read transaction (plain reads: `tl_worker` holds no UPDATE privilege on `policy_pointer` or `provider_state`, and a read needs no lock) and re-evaluates through `tl_decision` using the *current* `policy_pointer` version, `provider_state` and feed freshness at `now()`. If the provider is now `blocked`, `needs_review` or the feed is stale or incomplete, the worker performs the fenced update `state='deferred'`, `error_class='blocked_before_dispatch'`, writes an `audit_log` entry, and makes no external call. The historical decision row is untouched. `deferred` is terminal for the item; the operator sees the reason and can make a new decision after a fresh preview. If the state changes *during* the external call, the note is still delivered: it is informational and carries the historical identifiers (section 9), so the CRM reader is never misled about when and under which versions the decision was made. `warehouse_upsert` items skip this recheck.

## 8. Delivery state machine

```mermaid
stateDiagram-v2
    [*] --> pending: decision commit writes outbox
    pending --> pending: transient failure, backoff, attempts++
    pending --> synced: fenced receipt persisted
    pending --> deferred: pre-dispatch recheck blocks
    pending --> failed: permanent 4xx or attempts exhausted
    pending --> unknown: ambiguous outcome, adapter not idempotent
    unknown --> synced: reconciliation finds note
    unknown --> failed: reconciliation finds none and operator abandons
    unknown --> pending: reconciliation finds none, operator re-sends
    failed --> pending: operator retry
    synced --> [*]
    deferred --> [*]
```

## 9. Note payload

```json
{
  "external_ref": "<decision_id>",
  "kind": "territorylens.prioritize.note",
  "informational": true,
  "decision": {
    "decision_id": "<uuid>", "recorded_at": "2026-01-09T10:05:07Z",
    "action": "prioritize", "provider_id": 1042,
    "policy_version": "v5", "model_version": "baseline-1",
    "feature_version": "f1", "decision_version": "d1", "state_version": 17,
    "snapshot_id": "<id>", "snapshot_row": 3, "evidence_ids": ["..."]
  },
  "text": "TerritoryLens recommended prioritizing this provider on 2026-01-09T10:05:07Z under policy v5. Informational; current status may differ."
}
```

All values come from the stored `decisions` row, never from current state, so a delayed or retried send is byte-identical.

## 10. Race testing

Races are forced deterministically, not by sleeping. `tl_api.testing` (`HOOKS`, `fire`; a no-op unless `APP_ENV=test`) exposes named pause points (`after_locks`, `before_insert`, `after_insert`) released by a test-controlled barrier. Tests live in `tests/integration/test_commit_concurrency.py`, `test_commit_atomicity.py`, `test_commit_races.py`, `test_decision_replay.py`, `test_outbox_withhold.py` and `test_lease_supersede.py` (and `test_crm_faults.py`, `test_crm_two_workers.py`, `test_crm_reconcile.py` for doc 07) against real PostgreSQL 17 with two or more connections as `tl_app`.

| Race | Method | Assertion |
| --- | --- | --- |
| N identical commits | 16 parallel threads, same key | exactly 1 decision, 1 audit, 1 outbox; all responses same `decision_id` |
| Different payload, same key | sequential and parallel | second gets 409; counts unchanged |
| Publish vs commit | Commit paused `after_locks`; publisher txn started; assert it blocks, release; and the inverse ordering | Either commit succeeds with old version before publish, or 409 `dependency_changed` (`policy_version`); never a decision under a stale version after the pointer moved |
| State update vs commit | Same, with import apply txn taking `provider_state FOR UPDATE` | Same two outcomes with `dependency_changed` (`provider_state`) |
| Transaction failure | Inject error at `before_insert` and at constraint trigger | zero rows in decisions, audit_log, outbox |
| Lease supersession | Worker A claims, lease forced to expire, worker B claims, A finalizes late | A's update rowcount 0, no receipt from A, B's receipt stored once |
| Pre-dispatch block | Commit, apply a blocking state (a restriction; v5 does not block at Fri 10:05 because its cooldown ends Fri 10:00), run dispatcher | state `deferred`, mock CRM saw zero notes, decision row unchanged |

A lock-order lint test greps SQL in `tl_api` and `tl_worker` for `FOR UPDATE/SHARE` statements and fails if an acquisition sequence contradicts section 2 (`UNRUN`: not written; the race tests prove both orderings).

## Failure modes

| Failure | Behavior |
| --- | --- |
| API crash after COMMIT before response | Client retries same key and digest, receives original decision |
| API crash before COMMIT | Nothing persisted; retry executes normally |
| Worker crash mid-call | Lease expires, item reclaimed under a new token; same external ref makes the repeat harmless |
| Clock skew between API and DB | All time checks use the DB clock (`clock_timestamp()`), not the app clock |
| Outbox backlog | Items stay `pending`; UI shows delivery status; no decision is lost |
| CRM permanently rejecting | `failed` with `error_class`, operator-visible, retryable |

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-08 | `tests/integration/test_commit_concurrency.py::test_identical_concurrent_commits_one_decision`, `::test_different_payload_conflict`; `test_commit_atomicity.py::test_injected_failure_no_partial_writes`; `test_commit_races.py::test_publish_races_commit`, `::test_state_update_races_commit`, `::test_stale_preview_rejected_with_refresh_conflict` |
| AC-09 | `tests/integration/test_decision_replay.py::test_replayable_prior_decision_keeps_original_versions` (decision v4 survives later v5 publish and carries evidence IDs), `test_outbox_withhold.py::test_dispatch_withheld_after_state_change` (`deferred`, zero CRM notes), `test_lease_supersede.py::test_superseded_lease_cannot_finalize_receipt` |

## Open questions

1. Preview TTL (120 s) and lease duration (60 s) are the values registered in 00; confirm against doc 11 config.
