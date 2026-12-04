# 13 · Architecture decision records

## Purpose

Six lightweight ADRs for the spec's required design records. Each is decided; "Revisit when" states the trigger that reopens it. Copies may be split to `docs/adr/NNNN-*.md` at implementation time without text changes.

## Scope / non-goals

Records decisions only; mechanics live in docs 02, 06, 07, 08, 10. No ADR for tooling choices fixed in 00.

## ADR-0001 · Historical analytics vs live serving

- **Context:** Weekly ranks need months of event history (Snowflake, Parquet); preview and commit need current provider state within seconds. The spec forbids API requests from touching Snowflake or scanning Parquet.
- **Decision:** Two planes. Historical: batch builds features and ranks from immutable Parquet and publishes a snapshot into PostgreSQL (`snapshots`, `snapshot_rows`, `snapshot_pointer`). Live: PostgreSQL `provider_state` fed by import with `event_revisions`; preview evaluates `tl_decision` over snapshot plus live state with explicit `eval_time` and `known_cut`. The API reads only PostgreSQL.
- **Alternatives considered:** (a) Serve everything from the warehouse: rejected for latency, cost per request and tenant-isolation surface. (b) Compute everything live from events in PostgreSQL: rejected, cannot hold history at ~1M+ events with 14-day features cheaply and would blur "as-of" semantics. (c) Stream-only (Kafka/Flink): rejected as unneeded infrastructure.
- **Failure implications:** Live state can lag the snapshot; the freshness rules produce `FEED_STALE`/`FEED_INCOMPLETE` rather than silently ranking. Snapshot publication failure leaves the previous pointer serving. Divergence between plane results is detected by parity tests (AC-02, AC-13).
- **Revisit when:** event volume per tenant exceeds what PostgreSQL live state and nightly/weekly batch can serve within the SLO, or product needs intra-day re-ranking of the full list.

## ADR-0002 · Snapshot publication

- **Context:** Ranks must be stable under pagination and reproducible, yet replaceable weekly or on policy publication, and safely roll back.
- **Decision:** Snapshots are immutable and addressed by `(tenant_id, snapshot_id)`; `snapshot_pointer` holds the live snapshot and a monotonic integer `generation`. Publication is one transaction: verify two-engine parity (ADR-0003), check `expected_generation`, swap pointer, increment generation. Cursors embed `snapshot_id` and `generation` with an HMAC so pagination stays on one snapshot (stable across publication). Rollback points to a historical snapshot and still increments `generation`; it restores ranking only, not policy or live state.
- **Alternatives considered:** (a) Mutate rows in place: rejected, breaks pagination and reproducibility. (b) Blue/green tables per release with a view swap: rejected, DDL in the hot path and awkward RLS. (c) Pointer with generation reuse on rollback: rejected, allows ABA confusion for racing publishers.
- **Failure implications:** Concurrent publishers: one wins by compare-and-swap, the other gets a conflict and no change. Older retry cannot regress the pointer. A crash between staging and swap leaves orphan staged rows, garbage-collected by the snapshot Job and never visible. Old cursors after generation moves return a typed expired-cursor error unless the snapshot is retained.
- **Revisit when:** snapshot storage cost or publish duration becomes material (retention/compaction policy), or users need incremental ranks within a week.

## ADR-0003 · Two-engine verification

- **Context:** Features and ranks are computed over Parquet by an engine whose bug would silently corrupt every rank. A hand-calculated fixture covers logic but not scale-time divergence.
- **Decision:** DuckDB generates historical features and staged ranks. Apache DataFusion independently recomputes counts and latest-touch per provider from the same manifest-declared files. Publication is blocked unless counts, latest touch, and schema/manifest checks agree exactly; any mismatch increments `tl_parity_failures_total`, keeps the prior pointer, and records the diff. Both engines must also match the hand-calculated oracle in CI. Score arithmetic is integer fixed-point in `tl_decision`, not in SQL.
- **Alternatives considered:** (a) One engine plus tests: rejected, no runtime guard. (b) Compare against PostgreSQL recompute: rejected, would require loading history into the serving DB. (c) Sampling parity: rejected, cheap full aggregate comparison is available.
- **Failure implications:** A real divergence stalls publication, so users see the previous snapshot with its timestamp (visible degraded mode `parity_blocked`). Both engines wrong in the same way is not detected; mitigated by the oracle fixture and the manifest checks. Added runtime and memory for the second engine.
- **Revisit when:** parity runtime dominates batch time, an engine is replaced, or checks need to extend to scores (not just aggregates).

## ADR-0004 · CRM idempotency

- **Context:** Committing a decision must produce exactly one CRM note despite 429s, timeouts after commit, worker crashes and lease expiry. Some CRMs lack idempotency support.
- **Decision:** Transactional outbox: decision, audit entry and `outbox` rows (`crm_note`, `warehouse_upsert`) commit atomically. Each `crm_note` outbox row has a stable external reference equal to the `decision_id` (doc 07; `warehouse_upsert` uses `<event_id>:<revision>`), used as the `PUT /v1/notes/{external_ref}` key and stored on the remote note. Workers lease rows with a fencing token; a superseded lease cannot finalize a receipt. Retries use bounded exponential backoff with jitter up to `max_attempts`, then `failed`; ambiguous outcomes (timeout) become `unknown` and resolve by replay with the same key, or, for adapters declaring no idempotency support, by reconciliation read (search by reference) before any resend. Delivery re-checks state before dispatch and withholds an event whose basis changed.
- **Alternatives considered:** (a) Call CRM inside the commit transaction: rejected, couples availability and risks phantom notes. (b) At-most-once send: rejected, loses notes. (c) Exactly-once through a distributed transaction: rejected, unsupported by the CRM.
- **Failure implications:** Duplicate remote notes only if an adapter ignores the key and reconciliation is skipped; the no-idempotency path forbids blind retry. Exhausted retries raise the `OutboxStuck` alert and need authorized replay (runbook). Delivery is eventually consistent; UI shows delivery state.
- **Revisit when:** a real CRM offers a different idempotency contract, or ordering per provider becomes a requirement.

## ADR-0005 · Tenancy and RLS

- **Context:** Multiple tenants share overlapping provider IDs (for example 1042). A scoping bug must not leak data; connections are pooled.
- **Decision:** Shared database, shared schema, `tenant_id` first in every tenant-owned PK/unique key and every foreign key. PostgreSQL RLS is forced on all tenant tables. Runtime logins `tl_app` and `tl_worker` are non-owner with `NOBYPASSRLS`; `tl_migrator` owns objects and is used only for migrations. Each request or job opens a transaction and sets `SET LOCAL app.tenant_id` (and principal) from the authenticated membership; pooled connections never carry tenant state across transactions (verified including rollback). Application-level scope checks remain as the first line; RLS is the backstop. Analytics jobs read only manifest-declared tenant prefixes.
- **Alternatives considered:** (a) Schema per tenant: rejected, migration fan-out and overlapping-ID cost with little benefit at this scale. (b) Database per tenant: rejected, operational overhead. (c) App-layer filtering only: rejected, one missed WHERE leaks.
- **Failure implications:** Missing `SET LOCAL` yields zero rows (fail closed) because policies compare to `current_setting('app.tenant_id', true)`. A role misconfiguration (owner or `BYPASSRLS`) is a critical defect, caught by a startup check and AC-07 tests. Cross-tenant admin work needs an explicit, audited, separate path.
- **Revisit when:** a tenant needs data residency or dedicated resources, tenant count makes shared-table indexes unwieldy, or noisy-neighbor limits are required.

## ADR-0006 · Model boundaries

- **Context:** An offline logistic-regression challenger and a model-assisted briefing add value but must not alter eligibility or cause external writes.
- **Decision:** Eligibility is decided only by the rule path in `tl_decision` (restriction, freshness/completeness, evidence, cooldown). The challenger is trained offline (scikit-learn, seeded, temporal split with maturity), exported as JSON coefficients and evaluated by `tl_decision` using the same code in batch and Lambda; it runs in shadow, writing only to its own comparison records, behind per-tenant flag `challenger` (default off). The briefing, behind flag `briefing`, receives only authorized evidence IDs and facts already visible to the caller, returns structured JSON validated against a schema, and its claims must cite provided evidence IDs; any invalid ID, timeout or schema failure returns a deterministic template fallback. The model provider has no credentials for the DB, CRM or queue, and its output is never persisted as a decision input.
- **Alternatives considered:** (a) Model-driven eligibility: rejected, unauditable and unverified. (b) Online learning: rejected, no reproducibility. (c) Free-text LLM summaries: rejected, unverifiable claims.
- **Failure implications:** Model outage or bad output degrades only the briefing to the fallback; scores and eligibility are unaffected. Coefficient artifact mismatch is caught by batch/Lambda parity tests. Results on synthetic data carry no clinical or commercial lift claim.
- **Revisit when:** real labeled outcomes exist, a model is proposed to influence ranking rather than shadow, or briefing needs to cite non-evidence data.
