# 08 · Analytics pipeline and snapshot publication

## Purpose

Defines the path from normalized warehouse event history to a published, immutable ranked snapshot: tenant-scoped export, manifest, two independent engines (DuckDB features and ranks, DataFusion audit), parity, validation and an atomic, race-safe pointer publication with rollback. Satisfies spec §8 and the replay rules of spec §3.

## Scope / non-goals

In scope: `pipelines/` packages `export`, `manifest`, `duckdb`, `datafusion`, `parity`, `publish`; the Snowflake and local adapters; run-prefix layout; the manifest; parity fixture; pointer CAS; rollback; layout benchmark.
Non-goals: live decisions (docs 03, 06), snapshot table DDL and RLS (doc 02), policy simulation (doc 09), cloud IAM and Terraform (doc 11). No file ordering is inferred from unload order; layouts are judged by Parquet metadata only.

## End-to-end flow

```mermaid
flowchart TD
  W[(Snowflake event history<br/>local: PostgreSQL warehouse schema)] -->|tenant+date scoped cut| X[export: Parquet writer]
  X -->|PutObject, SSE, per object| P[("s3://bucket/tenant=ID/run=RUN/")]
  X --> M[manifest builder: hash, count, version ids]
  M -->|manifest.json written last| P
  P --> V1[manifest validator<br/>schema, scope, prefix, hashes, counts]
  V1 -->|reject| F[(failed run evidence: audit_log)]
  V1 --> D[DuckDB: revision resolve, 14d features,<br/>staged ranks via tl_decision]
  V1 --> A[DataFusion: independent audit<br/>count + latest touch per provider]
  D --> C[parity compare: canonical counts and UTC instants]
  A --> C
  C -->|mismatch| F
  C --> S[stage: snapshots status=staged, snapshot_rows]
  S --> VAL[validate: completeness, schema, versions,<br/>scopes, rank order recompute]
  VAL -->|fail| F
  VAL --> PUB[publish tx: pointer CAS + audit event]
  PUB -->|prior generation or source cut stale| F
  PUB --> R[(snapshot_pointer generation N+1)]
  F -.->|readers keep| L[last good snapshot]
```

The runner is `python -m tl_pipelines run --tenant <id> --brand <id> --as-of <ts> --known-through <ts> [--resume <run_id>] [--publish]`, with `publish --tenant --brand --run-id` and `rollback --tenant --brand --territory --target-snapshot --expected-generation --reason` (implemented in C4; modules `tl_pipelines.{common,manifest,export,features,audit,parity,publish,run}`). A run is scoped to one tenant and one brand (the policy and feed parameters are per brand) and covers all its territories. Cloud adapter: Snowflake + S3. Local adapter: PostgreSQL `warehouse` schema + `LocalStack` S3 (same boto3 code path) or a filesystem object-store adapter with the identical key layout; the manifest schema and every validator are shared. Adapters and stores come from the `WarehousePort`/`ObjectStorePort` factories, so `.env` alone switches them.

## Export contract

| Item | Rule |
| --- | --- |
| Scope | exactly one tenant and one as-of date per run; the export query filters `tenant_id = :t` and `known_at <= :known_through`; any other tenant value found in a file is a `CROSS_SCOPE` failure |
| Run prefix | `s3://<bucket>/tenant=<tenant_id>/run=<run_id>/`; `run_id` is a UUIDv7 minted before export; the prefix is write-once |
| Objects | `population/part-0000.parquet`, `events/part-NNNN.parquet` (target 128 MiB, row groups 128k rows), `manifest.json` last. The port method `WarehousePort.export_events(tenant_id, known_through, prefix, store)` writes `events/`; the exporter then lists it and hashes each object |
| Immutability | each object is written once with `If-None-Match: *`; versioning on; a key in an accepted manifest is never overwritten (see Retry) |
| Encryption | SSE-KMS with the tenant-pipeline CMK, enforced by bucket policy (`s3:x-amz-server-side-encryption = aws:kms`); local adapter records `encryption: "local-none"` and the validator allows it only when `adapter = local` |
| Cut | `as_of` (Mon 2026-01-05T12:00:00Z in golden) and `known_through` (ingest-visible cut, inclusive) are both explicit UTC inputs; nothing reads a clock |
| Population reference | `population/` holds the manifest-bounded provider list `(provider_id, brand_id, territory_id, specialty, plan_id, target_contacts, plan_valid_from, plan_valid_to, restrictions)` (plan and restrictions are the readiness facts, read from the operational database); the manifest carries its key, hash and row count; engines never derive the population from events, which is how zero-event providers survive |
| Event columns | `tenant_id, event_id, source_revision int, known_at ts_us_utc, occurred_at ts_us_utc NULL, provider_id NULL, event_type, is_tombstone bool, plan_ref NULL`. `warehouse.events.payload` carries `{provider_id, event_type, occurred_at, known_at, is_tombstone, plan_ref}` |
| Snowflake unload | `COPY INTO @stage/... FILE_FORMAT=(TYPE=PARQUET) HEADER=TRUE MAX_FILE_SIZE=134217728` with no `ORDER BY` reliance; ordering is never assumed, the engines sort |

## Manifest

`manifest.json`, schema `tl.manifest/m1`, validated by Pydantic v2 model `Manifest` (`extra="forbid"`) and exported JSON Schema `pipelines/manifest/manifest.schema.json`.

```json
{
  "schema_version": "m1",
  "tenant_id": "t-north",
  "run_id": "01943c7a-5d10-7c2e-9b41-0a8f3e5d7c11",
  "created_at": "2026-01-05T12:30:00Z",
  "adapter": "snowflake",            // postgres | snowflake
  "encryption": "sse-kms",           // local-none only when adapter = postgres
  "feature_version": "f1",
  "as_of": "2026-01-05T12:00:00Z",
  "known_through": "2026-01-05T11:00:00Z",
  "parameters": { "window_days": 14, "qualifying_event_types": ["digital_touch"], "policy_version": "v4",
                  "brand_id": "br-north", "policy_rules": {"schema_version": 1, "cooldown_hours": 48, "freshness_max_age_minutes": 1440},
                  "feed_completeness": "complete", "last_validated_sync_at": "2026-01-05T11:30:00Z" },
  "population": { "key": "tenant=t-north/run=01943c7a-.../population/part-0000.parquet",
                  "version_id": "3sL4kqtJlcpXroDTDmJ", "sha256": "9f2c...e1", "rows": 3 },
  "objects": [
    { "key": "tenant=t-north/run=01943c7a-.../events/part-0000.parquet",
      "version_id": "7Hq0zVYb1n8Qx2sE", "sha256": "ab41...07", "bytes": 48213, "rows": 9 }
  ],
  "expected": { "event_rows": 9, "population_rows": 3, "tombstone_rows": 1 },
  "source_watermarks": { "events_max_known_at": "2026-01-05T09:00:00Z", "snowflake_query_id": "01b2..." },
  "manifest_digest": "sha256:c0de..."
}
```

`manifest_digest` is SHA-256 over the canonical JSON (sorted keys, no whitespace, digest field omitted, defaults included). Object `key` values are relative to the bucket and must start with the run prefix. `version_id` is nullable: `ObjectStorePort` exposes no version ids, so it is recorded only if an adapter supplies it and is not validated (S3 versioning is `UNRUN`).

## Validation rules (manifest and inputs)

Run in order; the first failing class stops the run and writes an `audit_log` row (`action = pipeline.run_rejected`) containing the code and offending keys.

| Code | Rule |
| --- | --- |
| `MALFORMED` | JSON invalid, schema violation, unknown field, bad timestamp (not UTC `Z`), digest mismatch, or Parquet schema differs from the declared event/population schema |
| `DISALLOWED_PREFIX` | any key not under `tenant=<manifest.tenant_id>/run=<manifest.run_id>/`, path traversal (`..`), or bucket not on the allow-list |
| `MISSING` | a declared key absent, wrong `version_id`, or listing under the prefix lacks a declared object |
| `UNEXPECTED` | a `.parquet` object under the prefix that the manifest does not declare (the validator lists the prefix) |
| `TAMPERED` | recomputed SHA-256 differs, or Parquet footer row count differs from `rows`, or sums differ from `expected` |
| `CROSS_SCOPE` | any row with `tenant_id` other than the manifest tenant, population provider outside the brand/territory scope, or `as_of` not equal to the requested as-of |
| `CUT_VIOLATION` | any `known_at > known_through`; such rows are an export defect, not filtered silently |
| `INVALID_RECORD` | duplicate `(event_id, source_revision)` with differing content, missing `event_id`, `source_revision < 1`; the run fails and the audit row names the reason (`REVISION_CONFLICT` or `SCHEMA_INVALID`). Writing `quarantined_records` and `expected.quarantine_rows` are not implemented in C4 |

Rows that are structurally valid but have a null `provider_id` (null group) or null `occurred_at` are not rejected; their treatment is defined below.

## Retry and resume

- A run is resumable by `run_id`. State is the prefix itself: on `--resume`, each declared object that exists with a matching size/hash is kept; a missing one is re-exported.
- The exporter writes with `If-None-Match: *`; a 412 means the object exists. If its SHA-256 matches the recomputed export, skip it; if not, fail `TAMPERED` and do not overwrite. Once `manifest.json` exists it is final; resume after that point only re-runs downstream stages.
- A different input (changed cut) requires a new `run_id`; there is no mutation of an accepted run.
- Downstream stages are idempotent functions of the manifest: re-running DuckDB, DataFusion and parity on the same manifest yields the same results and updates only the staged snapshot keyed by `(tenant_id, manifest_digest)`.

## Revision and window semantics (shared contract)

1. Visible revisions: `known_at <= known_through`.
2. Per `(tenant_id, event_id)` choose the highest `source_revision` among visible revisions; identical duplicates collapse; ties with differing content are `INVALID_RECORD`.
3. Suppress the resolved event if `is_tombstone`.
4. Window on the resolved `occurred_at`: `as_of - 14d <= occurred_at < as_of`.
5. Null `provider_id` (null group): excluded from provider rows, reported as `null_group_events`.
6. Null `occurred_at`: excluded from the window (cannot be placed), reported as `null_time_events`; never coerced to epoch or `as_of`.
7. Per population provider: `eligible_event_count` (events passing 1-5 and the window) and `latest_touch_at` (max `occurred_at` among those with `event_type` in `qualifying_event_types`). A provider with no events has count `0`.

Null timestamp representation: `latest_touch_at` is SQL `NULL` / Parquet null in engine outputs and the literal JSON `null` in evidence. Canonical comparison form is `int64` microseconds since epoch UTC or `null`; text is `YYYY-MM-DDTHH:MM:SS.ffffffZ`. Empty string, `0`, and `1970-01-01` are invalid representations and fail parity.

## DuckDB feature and staging outline

Reads the manifest-declared objects only (no globbing): the validator loads them through `ObjectStorePort` into Arrow tables, which are registered in DuckDB and DataFusion (so S3 needs no `httpfs`). `plan_ref` and the population columns above feed the facts.

```sql
CREATE VIEW resolved AS
SELECT event_id, provider_id, occurred_at, event_type, is_tombstone
FROM (
  SELECT e.*, max(source_revision) OVER (PARTITION BY tenant_id, event_id) AS top_rev
  FROM read_parquet($events) e WHERE known_at <= $known_through
) WHERE source_revision = top_rev AND NOT is_tombstone;

CREATE TABLE windowed AS
SELECT * FROM resolved
WHERE provider_id IS NOT NULL AND occurred_at >= $as_of - INTERVAL 14 DAY AND occurred_at < $as_of;

CREATE TABLE provider_agg AS
SELECT p.provider_id, count(w.event_id) AS eligible_event_count,
       max(w.occurred_at) FILTER (WHERE w.event_type IN $qualifying) AS latest_touch_at,
       count(*) FILTER (WHERE w.event_type = 'inbound_response') AS inbound_n   -- feature inputs
FROM read_parquet($population) p LEFT JOIN windowed w USING (provider_id)
GROUP BY p.provider_id;
```

`provider_agg` is the engine-parity surface. Staging takes the revision-resolved events from DuckDB (`resolved`, not windowed) and calls `tl_decision.evaluate` per population row (features `f1`, readiness at `as_of`, score, reason codes), then `rank_rows` per territory (`score DESC, provider_id ASC`). `snapshot_rows` are inserted with a batched `executemany`, not `COPY`. Plan evidence: `EXPLAIN ANALYZE` output.

## DataFusion audit outline

Written independently from the contract above, not translated from the DuckDB SQL: it uses `row_number()` for revision resolution and drives from the population side.

```sql
WITH vis AS (
  SELECT *, row_number() OVER (PARTITION BY event_id ORDER BY source_revision DESC) AS rn
  FROM events WHERE known_at <= TIMESTAMP '<known_through>'
),
live AS (
  SELECT provider_id, occurred_at, event_type FROM vis
  WHERE rn = 1 AND NOT is_tombstone AND provider_id IS NOT NULL AND occurred_at IS NOT NULL
    AND occurred_at >= TIMESTAMP '<as_of - 14d>' AND occurred_at < TIMESTAMP '<as_of>'
)
SELECT p.provider_id,
       (SELECT count(*) FROM live l WHERE l.provider_id = p.provider_id) AS eligible_event_count,
       (SELECT max(l.occurred_at) FROM live l
         WHERE l.provider_id = p.provider_id AND l.event_type IN (<qualifying>)) AS latest_touch_at
FROM population p ORDER BY p.provider_id;
```

The audit covers the full selected audit partition (all population providers of the run, not a sample). It also emits `null_group_events` and `null_time_events` via two scalar queries. Its code lives in `pipelines/datafusion` and imports nothing from `pipelines/duckdb` or `tl_decision`.

## Parity comparison

For each population provider compare `eligible_event_count` (int) and `latest_touch_at` (canonical int64 us or null) between DuckDB `provider_agg` and DataFusion, plus the two scalar counters and the provider set equality. Output `parity_report.json`:

```json
{ "run_id": "...", "providers_compared": 3, "mismatches": [], "engine_rows": {"duckdb": 3, "datafusion": 3},
  "scalars": {"null_group_events": [1, 1], "null_time_events": [1, 1]}, "status": "pass" }
```

Any mismatch, missing provider, extra provider, or non-canonical null sets `status = fail`, blocks publication, stages nothing and writes the diff (first 50 rows) into an `audit_log` row `pipeline.run_rejected` (`code: PARITY`). Retained evidence per run, stored under `tenant=<id>/run=<run_id>/_evidence/` (written after the manifest, not part of it): DuckDB `EXPLAIN ANALYZE` text, DataFusion `EXPLAIN VERBOSE` plus physical plan, input row counts per object, output row counts, `parity_report.json`, engine versions. Digests of these files are stored in `snapshots.coverage.evidence` of the staged snapshot (with `parity_digest` and `base_generation`, the pointer generation read when the run started).

## Hand-calculated parity fixture

`tests/fixtures/analytics_parity.yaml`; tenant `t-north`, `as_of = 2026-01-05T12:00:00Z`, window `[2025-12-22T12:00:00Z, 2026-01-05T12:00:00Z)`, `known_through = 2026-01-05T11:00:00Z`, qualifying `digital_touch`. Population: 1042, 1043, 1044.

| Event | Rev | Provider | occurred_at | known_at | Type | Note |
| --- | --- | --- | --- | --- | --- | --- |
| E1 | 1 | 1042 | 2025-12-30T09:00Z | 2025-12-30T09:05Z | digital_touch | |
| E1 | 2 | 1042 | 2025-12-21T09:00Z | 2026-01-05T09:00Z | digital_touch | late correction: moved before window |
| E2 | 1 | 1042 | 2025-12-31T10:00Z | 2025-12-31T10:05Z | digital_touch | |
| E3 | 1 | 1042 | 2026-01-02T15:00Z | 2026-01-02T15:05Z | inbound_response | not qualifying |
| E4 | 1 | 1042 | 2026-01-05T12:00Z | 2026-01-05T12:00Z | digital_touch | exclusive end; also known after cut |
| E8 | 1 | 1042 | null | 2026-01-02T00:00Z | inbound_response | null timestamp |
| E9 | 1 | 1042 | 2026-01-03T10:00Z | 2026-01-05T11:30Z | digital_touch | known after cut, invisible |
| E5 | 1 | 1043 | 2026-01-01T08:00Z | 2026-01-01T08:05Z | digital_touch | |
| E5 | 2 | 1043 | 2026-01-01T08:00Z | 2026-01-04T08:00Z | digital_touch | tombstone, suppresses E5 |
| E6 | 1 | 1043 | 2025-12-22T12:00Z | 2025-12-22T12:05Z | digital_touch | inclusive start |
| E7 | 1 | null | 2026-01-02T00:00Z | 2026-01-02T00:05Z | inbound_response | null group |

Expected (hand-calculated):

| provider_id | eligible_event_count | latest_touch_at | reasoning |
| --- | --- | --- | --- |
| 1042 | 2 | 2025-12-31T10:00:00Z | E1 resolves to rev 2, out of window; E2 and E3 count; E4 is at the exclusive end; E8 has null time; E9 invisible |
| 1043 | 1 | 2025-12-22T12:00:00Z | E5 tombstoned; E6 on inclusive start |
| 1044 | 0 | null | zero-event provider, still emitted |

Scalars: `null_group_events = 1` (E7), `null_time_events = 1` (E8). Naive mistakes the fixture traps: ignoring the correction gives 1042 count 3; ignoring the tombstone gives 1043 count 2 and latest `2026-01-01T08:00Z`; inner-joining drops 1044; coercing null to epoch breaks parity on 1044. Both engines are asserted against this table directly, not only against each other. A mutation test (`TL_PARITY_FAULT=drop_tombstone` flips the DuckDB engine; honoured only when `APP_ENV` is `demo` or `test`) must yield `status = fail`.

## Publication transaction

Stage: `snapshots` row `status = 'staged'` keyed `(tenant_id, snapshot_id)`, `snapshot_rows` bulk loaded, carrying tenant, brand, territory, `as_of`, `source_cut` (= `known_through`), `manifest_digest`, `feature_version`, `decision_version`, `policy_version`, `model_version`, coverage. Validate: row count equals population (every population provider has a `snapshot_rows` row with `status`; `rank` is set only for `eligible` rows), schema and version columns, known scopes (every row's tenant/brand/territory is in the manifest), parity `pass`, and rank order recomputed over the eligible rows (`score DESC, provider_id ASC`, dense 1..N with no gaps, non-eligible rows `rank NULL`). Validation failure sets `status = 'failed'` and writes audit evidence; the pointer is untouched.

Publish, one transaction under `tl_worker` with `svc_snapshot` identity:

```sql
BEGIN;
SELECT generation, snapshot_id, source_cut, manifest_digest
  FROM snapshot_pointer WHERE tenant_id=:t AND brand_id=:b AND territory_id=:r FOR UPDATE;
-- idempotent: current.manifest_digest = :digest AND snapshot_id = :sid  -> COMMIT, return no-op "already_current"
-- CAS: current.generation <> :expected_generation OR :source_cut < current.source_cut  -> ROLLBACK, STALE_RELEASE
UPDATE snapshots SET status='published' WHERE tenant_id=:t AND snapshot_id=:sid;
UPDATE snapshot_pointer SET snapshot_id=:sid, source_cut=:source_cut, manifest_digest=:digest,
       generation = generation + 1, updated_at = :now_param
 WHERE tenant_id=:t AND brand_id=:b AND territory_id=:r AND generation = :expected_generation;
INSERT INTO audit_log(... action='snapshot.publish', details={prior_generation, new_generation, manifest_digest, parity_digest}) ;
COMMIT;
```

`snapshots.generation` is a per-scope creation sequence assigned at staging (`max + 1`, retried on a unique-key race); the pointer generation is separate and also advances on rollback, so after a rollback the two differ. A stale release is audited as `pipeline.run_rejected` with `code: STALE_RELEASE`. `:expected_generation` is read when the run starts, so a delayed old job fails CAS after any newer release. A first publish for a scope inserts the pointer with generation 1 guarded by the unique key. `:now_param` is passed in; the pipeline holds the only clock read at the process edge.

## Controlled rollback

`POST /v1/snapshots/{territory_id}/rollback` (`svc_snapshot` or `operator`, doc 04 §7.11; body `target_snapshot_id, expected_generation, reason`; a stale `expected_generation` is HTTP `409 generation_conflict`): same transaction shape; target must be an existing `published` or previously active immutable snapshot of the same scope; the pointer moves to it with `generation = current + 1` (never decreasing), audit `snapshot.rollback` with from/to snapshot and reason. It changes ranking history only: today's live eligibility policy (`policy_pointer`) is not touched. Re-applying an identical rollback is a no-op.

## Failure handling

| Failure | Behavior |
| --- | --- |
| Export crash | resume by `run_id`; no manifest means no downstream stage |
| Rejected manifest | audit `pipeline.run_rejected`, pointer unchanged |
| Parity or validation fail | staged snapshot marked `failed`, evidence retained, readers keep last good snapshot |
| Stale or concurrent publish | `STALE_RELEASE`, audit evidence, pointer unchanged; exactly one concurrent winner |
| Postgres failure mid-publish | transaction rolls back; pointer and status unchanged; safe to retry |
| Snowflake or S3 unavailable | run `failed`, retried by scheduler with the same `run_id` |

## Layout benchmark notes

`pipelines/bench/layout.py` writes the same events twice (unsorted unload order vs sorted by `(provider_id, occurred_at)` and compacted to 128 MiB files with 128k-row groups), then compares with PyArrow `ParquetFile.metadata`: file count, row groups, per-column min/max statistics on `provider_id` and `occurred_at`, null counts, and compressed bytes, then DuckDB and DataFusion wall time and bytes scanned for the audit query. Claims about sortedness must cite footer statistics (non-overlapping row-group min/max), never the unload query. Results go to `docs/benchmarks/layout.md` at implementation time; the benchmark is evidence, not a gate.

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-12 | `tests/pipelines/test_manifest.py` (valid manifest; one test per code: `TAMPERED` counts, `MALFORMED` schema, `MISSING` object, `DISALLOWED_PREFIX`, `UNEXPECTED`, `CROSS_SCOPE`); `test_s3_contract.py` (local adapter against LocalStack, resume without overwrite, credentialed smoke status); `test_snowflake_export.py` (SQL generation tested offline; live run marked `credentialed_smoke`, status recorded `skipped`/`passed` in `docs/implementation-status.md`) |
| AC-13 | `tests/pipelines/test_two_engine_parity.py` (both engines vs the table above; deliberate mismatch blocks publication and retains the prior pointer), `test_publish_pointer.py` (two releases, one winner; delayed old job gets `STALE_RELEASE`; exact reapply no-op), `test_rollback_generation.py` (generation +1, policy pointer unchanged) |

## Open questions

- Resolved by 00/02/04: pointer key `(tenant_id, brand_id, territory_id)`, rollback route, `audit_log.action` vocabulary, and all-with-status `snapshot_rows`. No open items remain in this doc.
