# 02 · Data model, tenancy and time semantics

## Purpose

Fixes the PostgreSQL schema for the core tables, the exact algorithm that turns event revisions into feature inputs, the freshness model, the row-level security design and the migration policy. Doc 03 consumes the resolved events; docs 06-08 own the behavior of the tables they write.

## Scope / non-goals

In scope: ER structure, DDL sketches, immutability rules, event revision resolution, watermark vs sync, RLS, migrations. Not in scope: feature formulas and scoring (03), commit transaction choreography (06), import protocol (07), Parquet/manifest layout (08). Column lists are the contract; types shown are PostgreSQL 17. All `tenant_id` columns are `text` (ids such as `t-north`); every FK to a tenant-owned table is composite and leads with `tenant_id`.

## 1. ER overview

```mermaid
erDiagram
  tenants ||--o{ brands : has
  brands ||--o{ territories : has
  principals ||--o{ memberships : holds
  brands ||--o{ memberships : scopes
  memberships ||--o{ territory_assignments : grants
  territories ||--o{ territory_assignments : in
  tenants ||--o{ providers : has
  providers ||--o{ provider_territories : in
  territories ||--o{ provider_territories : contains
  brands ||--o{ plan_assignments : plans
  providers ||--o{ plan_assignments : planned
  providers ||--o{ event_revisions : has
  import_jobs ||--o{ event_revisions : delivered_by
  import_jobs ||--o{ quarantined_records : rejects
  providers ||--o{ provider_state : current
  brands ||--o{ feed_checkpoints : tracks
  brands ||--o{ policy_versions : publishes
  brands ||--o| policy_pointer : current
  policy_versions ||--o{ policy_drafts : based_on
  territories ||--o{ snapshots : ranked_in
  snapshots ||--o{ snapshot_rows : contains
  territories ||--o| snapshot_pointer : current
  snapshots ||--o{ previews : from
  snapshots ||--o{ decisions : from
  previews ||--o| decisions : consumed_by
  decisions ||--o{ audit_log : audited
  decisions ||--o{ outbox : emits
  outbox ||--o{ delivery_attempts : attempts
  policy_versions ||--o{ simulations : compared
  simulations ||--o{ simulation_results : yields
  tenants ||--o{ feature_flags : toggles
```

## 2. Table sketches

Conventions: `created_at timestamptz NOT NULL DEFAULT now()` on every table (omitted below); `ids` are `text` or `bigint` as shown; JSON columns are `jsonb` with canonical key order and a `schema_version int` where noted. "Immutable" means enforced twice: `REVOKE UPDATE, DELETE` from `tl_app`/`tl_worker` and a `BEFORE UPDATE OR DELETE` trigger that raises.

### 2.1 Tenancy and scope

```sql
tenants(id text PK, name text NOT NULL)
brands(tenant_id, brand_id text, name,
       PK(tenant_id, brand_id), FK(tenant_id)->tenants)
territories(tenant_id, territory_id text, brand_id, name,
       PK(tenant_id, territory_id), FK(tenant_id, brand_id)->brands)
principals(principal_id uuid PK, issuer text, subject text, kind text CHECK (kind IN ('user','service')),
       UNIQUE(issuer, subject))                        -- global; no tenant_id, no RLS
memberships(tenant_id, membership_id uuid, principal_id, role text CHECK (role IN
       ('rep','operator','svc_import','svc_snapshot','svc_delivery')), brand_id, revoked_at timestamptz NULL,
       PK(tenant_id, membership_id), FK(tenant_id, brand_id)->brands,
       UNIQUE(tenant_id, principal_id, role, brand_id))
territory_assignments(tenant_id, membership_id, territory_id,
       PK(tenant_id, membership_id, territory_id), FKs composite)
providers(tenant_id, provider_id bigint, display_name text, specialty text, PK(tenant_id, provider_id))
provider_territories(tenant_id, provider_id, territory_id,
       PK(tenant_id, territory_id, provider_id), FKs composite)
plan_assignments(tenant_id, brand_id, provider_id, territory_id, valid_from, valid_to NULL,
       PK(tenant_id, brand_id, provider_id, territory_id, valid_from))
```

`plan_assignments` defines the snapshot population: a provider is in the population (gets a `snapshot_rows` row) for `(brand, territory)` iff a plan assignment is valid at `as_of` (half-open `[valid_from, valid_to)`). Index: `memberships(tenant_id, principal_id) WHERE revoked_at IS NULL` for scope resolution. Scope is resolved per request from these tables; revocation (`revoked_at`) is effective on the next request. Not immutable except that deletes are forbidden (revoke instead).

### 2.2 Events and current state

```sql
event_revisions(
  tenant_id, source_event_id text, source_revision int CHECK (source_revision >= 1),
  provider_id bigint, source_event_kind text, source_schema_version int,
  occurred_at timestamptz NULL, is_tombstone bool NOT NULL DEFAULT false,
  known_at timestamptz NOT NULL DEFAULT now(),         -- ingest time assigned by us, never by source
  known_seq bigint GENERATED ALWAYS AS IDENTITY,       -- monotonic tie-breaker
  payload jsonb NOT NULL, payload_digest text NOT NULL, -- sha256 of canonical payload
  import_job_id,
  PK(tenant_id, source_event_id, source_revision),
  FK(tenant_id, provider_id)->providers,
  CHECK (is_tombstone OR occurred_at IS NOT NULL))
INDEX (tenant_id, provider_id, known_at);  INDEX (tenant_id, known_seq)
```

Immutable. Inserts are `INSERT ... ON CONFLICT (tenant_id, source_event_id, source_revision) DO NOTHING` followed by a digest comparison (section 3).

```sql
quarantined_records(tenant_id, quarantine_id bigint identity, import_job_id, reason text, raw_payload jsonb,
  raw_digest text, source_event_id text NULL, source_revision int NULL,
  PK(tenant_id, quarantine_id))                         -- immutable
provider_state(tenant_id, brand_id, provider_id, state_version bigint NOT NULL,
  restrictions jsonb NOT NULL,            -- [{kind, valid_from, valid_to}] half-open
  latest_touch_event_id text NULL, latest_touch_revision int NULL, latest_touch_occurred_at timestamptz NULL,
  evidence_refs jsonb NOT NULL, updated_at timestamptz,
  feed_checkpoint_id uuid NULL,           -- the `crm_events` checkpoint this state was derived under; no feed_complete column
  PK(tenant_id, brand_id, provider_id), FK(tenant_id, provider_id)->providers)
feed_checkpoints(tenant_id, brand_id, feed_id text CHECK (feed_id IN ('crm_events','warehouse_delivery')),
  feed_checkpoint_id uuid NOT NULL,       -- regenerated on every advance; previews pin it
  cursor text, cut bigint NULL,           -- vendor cut (highest known_seq)
  source_watermark timestamptz,           -- data time: newest source event time covered
  last_validated_sync_at timestamptz,     -- when a complete sync last passed validation
  completeness text NOT NULL DEFAULT 'unknown' CHECK (completeness IN ('complete','incomplete','unknown')),   -- enum Completeness
  PK(tenant_id, brand_id, feed_id))
```

`provider_state` is mutable only by compare-and-set: `UPDATE ... SET state_version = :v + 1 ... WHERE state_version = :v`; a trigger rejects any update that does not increase `state_version` by exactly 1. It is derived from `event_revisions` using the same resolution as section 3 at `known_cut = now`; any decision records the `state_version` it saw. `feed_checkpoints` is mutable by `tl_worker` only.

### 2.3 Policy

```sql
policy_versions(tenant_id, brand_id, policy_version text, rules jsonb, checksum text,
  published_by, published_at timestamptz, PK(tenant_id, brand_id, policy_version))   -- immutable
policy_drafts(tenant_id, brand_id, draft_id uuid, draft_version int, base_policy_version text,
  rules jsonb, checksum text, author, PK(tenant_id, brand_id, draft_id))             -- mutable, versioned by draft_version
policy_pointer(tenant_id, brand_id, policy_version text, pointer_version bigint,
  PK(tenant_id, brand_id), FK(tenant_id, brand_id, policy_version)->policy_versions)
```

Publish: `UPDATE policy_pointer SET policy_version=:new, pointer_version=pointer_version+1 WHERE tenant_id=:t AND brand_id=:b AND policy_version=:expected_prior`; zero rows updated is a conflict. `checksum` is sha256 of the canonical `rules`.

### 2.4 Snapshots and previews

```sql
snapshots(tenant_id, snapshot_id uuid, brand_id, territory_id, source_cut timestamptz, as_of timestamptz,
  status text CHECK (status IN ('staged','published','failed')),   -- only column that changes, staged -> published|failed once
  manifest_digest text, feature_version, decision_version, policy_version, model_version, generation bigint,
  coverage jsonb,                         -- {population, ranked, unranked_by_status}
  PK(tenant_id, snapshot_id), UNIQUE(tenant_id, brand_id, territory_id, generation),
  FK(tenant_id, territory_id)->territories)                                           -- immutable
snapshot_rows(tenant_id, snapshot_id, provider_id, territory_id, specialty text, score int CHECK (score BETWEEN 0 AND 100),
  status text NOT NULL,                   -- ReadinessStatus at as_of; one row per population provider
  reasons jsonb NOT NULL DEFAULT '[]',
  rank int NULL,                          -- non-null only when status = 'eligible'
  evidence jsonb, PK(tenant_id, snapshot_id, provider_id),
  UNIQUE(tenant_id, snapshot_id, rank), FK(tenant_id, snapshot_id)->snapshots)        -- immutable
snapshot_pointer(tenant_id, brand_id, territory_id, snapshot_id, generation bigint, source_cut timestamptz,
  manifest_digest text, updated_at timestamptz,
  PK(tenant_id, brand_id, territory_id))   -- advances only to a greater generation (rollback also increments)
previews(tenant_id, preview_id uuid, actor_id,   -- principals.principal_id of the caller
  provider_id, territory_id, snapshot_id, snapshot_row int, as_of timestamptz,
  eval_time timestamptz, known_cut timestamptz,
  status text,                            -- ReadinessStatus
  inputs jsonb, outcome jsonb,            -- outcome = {readiness, reasons, score, evidence_ids}
  policy_version, model_version, feature_version, decision_version,
  provider_state_version bigint, feed_checkpoint_id uuid,
  freshness_expires_at timestamptz, rule_valid_until timestamptz NULL, expires_at timestamptz,  -- expires_at = issue + PREVIEW_TTL_SECONDS (120)
  consumed_by_key text NULL, consumed_at timestamptz NULL,
  PK(tenant_id, preview_id))              -- immutable except the set-once consumed_* pair
INDEX snapshot_rows (tenant_id, snapshot_id, rank)
```

Rank order is `score DESC, provider_id ASC` among `eligible` rows; `rank` is assigned at publication and stored, never recomputed on read. Non-eligible rows are stored with `rank NULL` and their `status`/`reasons`; the list endpoint returns ranked rows only.

### 2.5 Decisions, audit, outbox

```sql
decisions(tenant_id, decision_id uuid, actor_id, idempotency_key text, payload_digest bytea,
  action text CHECK (action IN ('prioritize','defer')), provider_id, territory_id, snapshot_id, snapshot_row int,
  preview_id uuid NULL,                   -- null for defer
  inputs jsonb,                           -- full replay inputs or reference to preview_id
  policy_version, model_version, feature_version, decision_version, state_version bigint, evidence_ids text[],
  recorded_at timestamptz, PK(tenant_id, decision_id),
  UNIQUE(tenant_id, actor_id, idempotency_key))                            -- immutable
audit_log(tenant_id, audit_id bigint identity, actor, action text,   -- e.g. policy.publish, snapshot.publish, snapshot.rollback, pipeline.run_rejected
  subject_type, subject_id, details jsonb,
  PK(tenant_id, audit_id))                                                            -- append-only
outbox(tenant_id, outbox_id uuid, operation_type text CHECK (operation_type IN ('crm_note','warehouse_upsert')),
  seq bigint GENERATED ALWAYS AS IDENTITY,
  event_key text, state text CHECK (state IN ('pending','synced','deferred','failed','unknown')),
  attempts int, next_attempt_at timestamptz, leased_until timestamptz, lease_token uuid NULL,
  decision_id NULL, job_id NULL, remote_receipt jsonb NULL, error_class text NULL, last_error text NULL,
  traceparent text NULL, updated_at timestamptz,
  PK(tenant_id, outbox_id), UNIQUE(tenant_id, operation_type, event_key))
INDEX outbox (state, next_attempt_at) WHERE state = 'pending'
delivery_attempts(tenant_id, outbox_id, attempt_no int, lease_token uuid, started_at, finished_at, outcome text,
  error_class text, PK(tenant_id, outbox_id, attempt_no))                             -- append-only
```

`outbox` is mutable only through fenced updates (`WHERE lease_token = :token`, doc 06). The decision row is never updated: delivery state lives in `outbox` only. A decision and its `crm_note` outbox row are written in the same transaction (doc 06).

### 2.6 Jobs, simulation, flags

```sql
import_jobs(tenant_id, job_id text,        -- stable: imp_<tenant>_<feed>_<cut>
  feed_id, state text CHECK (state IN ('queued','running','failed','complete')), cut bigint, attempts int,
  requested_by, cursor_from, cursor_to, counts jsonb, error_class, started_at timestamptz, finished_at timestamptz,
  heartbeat_at timestamptz, traceparent text NULL, PK(tenant_id, job_id))
simulations(tenant_id, simulation_id uuid, brand_id, baseline_policy_version, baseline_checksum, draft_id, draft_version int,
  draft_rules jsonb, candidate_checksum, snapshot_id, manifest_digest, feature_version, decision_version, model_version,
  as_of, known_cut, eval_time, population jsonb, feed_checkpoint_id uuid, submitted_by,
  state (job states), attempts int, lease_token uuid NULL, error_class, traceparent text NULL,
  PK(tenant_id, simulation_id))           -- all pins are write-once at submit
simulation_results(tenant_id, simulation_id, payload jsonb, result_digest text,
  PK(tenant_id, simulation_id))           -- exactly one row per complete simulation; immutable
feature_flags(tenant_id, flag text CHECK (flag IN ('preview_cache','challenger','briefing')),
  value text NOT NULL DEFAULT 'off',      -- off|on (preview_cache, briefing); off|shadow (challenger)
  model_version text NULL, model_digest text NULL, updated_by, updated_at timestamptz, evidence_ref text NULL,
  PK(tenant_id, flag))                    -- per tenant; missing row = off
```

## 3. Event revision resolution

Inputs are always explicit: `population` (from `plan_assignments` + manifest), `as_of`, `known_cut`. Nothing reads a clock. The resolver is one SQL definition for PostgreSQL and the same logic in DuckDB (parity-tested in 08), and one pure-Python reference in `tl_decision` used by the golden tests.

```sql
WITH visible AS (                       -- 1. known-at cut
  SELECT * FROM event_revisions
  WHERE tenant_id = :t AND known_at <= :known_cut),
newest AS (                             -- 2. newest revision per stable event id
  SELECT DISTINCT ON (source_event_id) * FROM visible
  ORDER BY source_event_id, source_revision DESC),
live AS (SELECT * FROM newest WHERE NOT is_tombstone)   -- 3. suppress tombstones
SELECT * FROM live                      -- 4. corrected occurred_at, 5. half-open window
WHERE occurred_at >= :as_of - interval '14 days' AND occurred_at < :as_of;
```

Order is fixed: cut, newest revision, tombstone, then window on the winning revision's `occurred_at`. Filtering by window before choosing the newest revision is a defect.

| Case | Rule |
| --- | --- |
| Duplicate delivery | Same `(tenant, event, revision)` and equal `payload_digest`: no-op, idempotent success, no new `known_at`. |
| Conflicting payload | Same key, different digest: first row stays; the new payload goes to `quarantined_records` with reason `REVISION_CONFLICT`; the import job is marked `failed` with `error_class = 'revision_conflict'` and the conflict is surfaced via the job API and `audit_log`. Never overwritten. |
| Late correction | A higher revision arriving later gets a later `known_at`. Replays with an earlier `known_cut` do not see it; later cuts do. It may move an event into or out of the window. |
| Out-of-order revision | A lower revision arriving after a higher one is stored (immutable history) and loses at step 2. |
| Tombstone | A tombstone revision is the newest revision like any other; it suppresses the event at cuts at or after its `known_at`. A later higher revision un-suppresses it. |
| Missing timestamp | Non-tombstone with null `occurred_at`: quarantine `MISSING_OCCURRED_AT`. `known_at` is never null (assigned on insert). |
| Future-dated | `occurred_at > known_at`: quarantine `OCCURRED_AFTER_KNOWN`. |
| Empty group | A provider in the population with no resolved events in the window yields an empty set, not an error and not exclusion; the zero-count handling belongs to the feature definitions in 03. A provider with a missing `provider_state` row is `FEED_INCOMPLETE`. |
| Quarantine | Structurally invalid records (missing key fields, unknown provider, unsupported `source_schema_version`, unknown `source_event_kind`, bad types) are written to `quarantined_records`, never to `event_revisions`, never block the rest of the batch, and raise `FEED_INCOMPLETE` for the affected feed until resolved. |

Golden check: touch with `known_at = 2026-01-06T10:10Z`, `occurred_at = 2026-01-06T10:00Z` is absent at `known_cut = 10:05Z` and present at `10:15Z`.

## 4. Source watermark vs last validated sync

- `source_watermark`: data time, the newest source event time the checkpoint has covered. It advances only when a page set is committed and validated; it never moves backwards.
- `last_validated_sync_at`: system time of the last sync that completed with no quarantine-blocking errors and passed count/cursor validation.
- They are independent: a feed can sync often (fresh `last_validated_sync_at`) while the source is silent (old `source_watermark`), or have a recent watermark with a failed validation.
- Freshness at `eval_time` is a pure function: `FEED_STALE` if `eval_time - last_validated_sync_at` is **greater than** the policy `freshness_max_age_minutes` (age equal to the max is fresh); `FEED_INCOMPLETE` if `completeness` is `incomplete` or `unknown` or the checkpoint row is absent. Neither is inferred from the other. Both are inputs to the decision and are stored in `inputs`.

## 5. Row-level security

Roles: `tl_migrator` (owns all objects, `LOGIN`, migrations only, used by no service), `tl_app` and `tl_worker` (non-owner, `NOBYPASSRLS`, `NOSUPERUSER`, grants per table).

```sql
ALTER TABLE event_revisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE event_revisions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON event_revisions TO tl_app, tl_worker
  USING      (tenant_id = NULLIF(current_setting('app.tenant_id', true), ''))
  WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), ''));
```

- Every table with a `tenant_id` column gets the same policy (`tenants` uses `id`). A catalog test fails CI if any such table lacks `FORCE ROW LEVEL SECURITY`, a policy with both `USING` and `WITH CHECK`, or has a grant to `PUBLIC`.
- An unset or empty setting evaluates to NULL, so the policy matches no row (fail closed); writes fail the `WITH CHECK`.
- The tenant is set once per transaction, as the first statement: `SELECT set_config('app.tenant_id', :tenant_id, true)`. This is transaction-local, equivalent to `SET LOCAL`, and takes a bind parameter (`SET LOCAL` does not). The value comes from the verified membership, never from request input directly.
- The API connection helper opens a transaction, sets the tenant, yields, and commits or rolls back. No code path executes tenant SQL outside it. psycopg autocommit is off.
- Pooled-connection safety: the setting is gone at transaction end on commit and on rollback, so a returned connection carries no tenant. The pool `reset` callback issues `ROLLBACK` and, as defense in depth, `RESET app.tenant_id`; pool checkout asserts `current_setting('app.tenant_id', true)` is empty. Test: alternate `t-north` and `t-south` on one connection, including a rolled-back transaction and an exception mid-transaction, and assert zero rows from the wrong tenant, and that a post-rollback query without the setting returns zero rows.
- `tl_worker` uses the same policy. A worker job is restricted to one tenant: it opens a transaction per `(tenant, unit of work)`. Cross-tenant discovery (outbox scan, queue consumer) lists tenant ids from `tenants`, where a second policy `FOR SELECT TO tl_worker USING (true)` applies to `tenants` only; no other table has a cross-tenant policy.
- Migrations run as `tl_migrator` and own all tables; because `FORCE` is set, owner access is also subject to policy, and the migrator has no application data duty.
- Direct row access test: connect as `tl_app` with tenant `t-north`, `SELECT`/`UPDATE`/`DELETE`/`INSERT` provider 1042 rows of `t-south` by explicit predicate and assert 0 rows affected or a policy violation.

## 6. Migration policy

- Alembic, one linear history, applied as `tl_migrator` by a migration job before the new app version starts. Forward-only: no downgrade scripts; recovery is a new forward migration or a restore.
- Expand/contract so the previous app image runs on the new schema: release N may only add (nullable columns or columns with defaults, new tables, new indexes, new policy-compatible grants). Release N+1 switches code to the new shape. Release N+2 may contract (drop columns/tables/constraints) once no running version reads them. A migration that drops or renames is rejected in the same release as the code change that stops using it.
- Constraints are added `NOT VALID` then `VALIDATE CONSTRAINT`; indexes use `CREATE INDEX CONCURRENTLY` in a non-transactional migration; each migration sets `lock_timeout` and `statement_timeout`. Backfills run as worker jobs in batches, not inside the migration.
- Every new tenant table migration must include RLS enablement, `FORCE`, the policy and grants in the same revision.
- Immutable tables are never rewritten by migration; a correction is a new row or a new versioned table.
- CI: upgrade from empty to head; upgrade N-1 head to N while running the N-1 API test suite against it; run the catalog checks from section 5.

## Failure modes

| Failure | Behavior |
| --- | --- |
| Forgotten tenant predicate in code | RLS returns no rows (fail closed) |
| Tenant setting not set | Zero rows read, `WITH CHECK` failure on write |
| Pooled connection reused after rollback | No residual tenant; checkout assertion fails the request, connection discarded |
| Conflicting revision payload | Quarantine plus failed import job; no silent overwrite |
| Stale `provider_state` write | CAS affects 0 rows; caller reloads |
| Concurrent policy publish | Loser's `expected_prior` mismatch updates 0 rows; conflict returned |
| Migration lock contention | `lock_timeout` aborts; migration retried, app unaffected |

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-07 | `tests/integration/test_rls_isolation.py`, `test_pooled_tenant_switch.py`, `test_membership_revocation.py`, `tests/pipelines/test_input_scope.py`: overlapping provider 1042 in `t-north`/`t-south`; changed URL/ID/cursor returns not-found; direct `tl_app` row access denied; alternating tenants on one pooled connection incl. rollback; membership revocation takes effect on next request; analytics input access denied for another tenant's S3 prefix; catalog test for FORCE RLS and policies |
| AC-03 (time semantics) | `packages/decision/tests/test_window.py`, `tests/integration/test_event_revisions.py` and golden fixture: touch invisible at 10:05Z and `blocked` at 10:15Z; late correction, tombstone, duplicate, conflict, missing timestamp, empty group, half-open window boundaries at `as_of - 14d` (included) and `as_of` (excluded); DuckDB parity run on the same cases |

## Open questions

1. Retention of `quarantined_records.raw_payload` for synthetic data: assumed indefinite in demo; set a TTL in 11 if cloud cost matters.
2. `snapshots.status` is the only mutable snapshot column (staged to published or failed, doc 08); confirm this exception to immutability is acceptable.
