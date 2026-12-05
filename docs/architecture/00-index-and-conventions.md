# 00 · Index and conventions

Source of truth for implementation, derived from `docs/TerritoryLens-Claude-Code-Specification.md` (the "spec"). Where a design doc and the spec disagree, the spec wins and the doc is a bug. Every doc uses the canonical names below; a new name must be added here first.

## Document set

| # | Doc | Spec § | Gate |
| --- | --- | --- | --- |
| 00 | Index and conventions (this file) | all | — |
| 01 | [System context and containers](01-system-context.md) | 1, 2 | A–D |
| 02 | [Data model, tenancy and time semantics](02-data-model.md) | 3, 6 (RLS) | B–D |
| 03 | [Decision core and golden scenario](03-decision-core.md) | 3 (replay), 4 | A |
| 04 | [HTTP API contracts](04-api-contracts.md) | 5, 6 (authN/Z) | B |
| 05 | [Web UI](05-web-ui.md) | 5 (browser) | B |
| 06 | [Decisions, concurrency and outbox delivery](06-decisions-outbox.md) | 6 | C |
| 07 | [Ingestion, queue and CRM integration](07-ingestion-crm.md) | 7 | C |
| 08 | [Analytics pipeline and snapshot publication](08-analytics-pipeline.md) | 8 | C |
| 09 | [Policy simulation and publication](09-policy-simulation.md) | 9 | D |
| 10 | [Model challenger and read-only briefing](10-ml-briefing.md) | 10 | E |
| 11 | [Runtime, infrastructure, CI and observability](11-runtime-infra.md) | 11 | D |
| 12 | [Testing strategy, acceptance matrix and gates](12-testing-acceptance.md) | 12, 13 | A–E |
| 13 | [Architecture decision records](13-adrs.md) | 12 (design records) | E |
| 14 | [Implementation plan](14-implementation-plan.md) | 13 | A–E |
| 99 | Executive summary (written after plan approval) | — | — |

## Doc template

Each doc: **Purpose** (2–3 lines) → **Scope / non-goals** → design sections, with a Mermaid diagram where it shows structure or sequence better than prose → **Failure modes** → **Acceptance mapping** (AC IDs this doc satisfies, with the test that proves each) → **Open questions**. Show interfaces as signatures, DDL sketches or JSON shapes, not full implementations.

## Technology baseline (pin exact patch versions in lockfiles at implementation time)

| Concern | Choice |
| --- | --- |
| Python | 3.12; `uv` workspace with one `uv.lock` |
| API | FastAPI + Pydantic v2; SQLAlchemy 2 Core (no ORM sessions in commit paths) on psycopg 3; Alembic migrations |
| Database | PostgreSQL 17 |
| Web | Node 22 LTS, pnpm, React 19, TypeScript strict, Vite, TanStack Query, React Router (URL search params as filter state); `openapi-typescript` + `openapi-fetch` for the generated client |
| Browser tests | Playwright + `@axe-core/playwright` |
| Decision library | `packages/decision`, import name `tl_decision`; pure Python stdlib only (no numpy, no I/O, no wall clock) |
| Analytics | DuckDB (Python), Apache DataFusion (`datafusion` Python), PyArrow for Parquet I/O and metadata |
| Warehouse | Snowflake (`snowflake-connector-python`) in cloud; local adapter = PostgreSQL `warehouse` schema + local Parquet writer |
| Queue / object store (local) | LocalStack (SQS + S3) in Compose; same boto3 code path as AWS |
| Scorer runtime | AWS Lambda (Python 3.12, versioned alias `live`); local adapter calls `tl_decision` in-process through the same request/response schema |
| ML training | scikit-learn offline only (`pipelines/ml`); artifact is JSON coefficients evaluated by `tl_decision` |
| IaC | Terraform ≥1.9, AWS provider; kind for local Kubernetes; Kustomize overlays (`base`, `kind`, `aws`) |
| Observability | OpenTelemetry SDK (traces, metrics) → OTel Collector → Jaeger + Prometheus locally; structured JSON logs |
| CI | GitHub Actions with SHA-pinned actions, OIDC for cloud |

## Repository layout

```
web/                      React app + generated API types (web/src/api/schema.d.ts)
services/api/             FastAPI app (package tl_api)
services/worker/          connector import worker, outbox dispatcher, simulation runner (package tl_worker)
services/crm_mock/        synthetic HTTP CRM with fault scripts (package tl_crm_mock)
services/scoring_lambda/  thin Lambda handler wrapping tl_decision (package tl_scoring_lambda)
packages/decision/        tl_decision: features, scoring, readiness, model evaluator, policy rules
packages/platform/        tl_platform: settings, db (engine, tenant_tx), Alembic migrations, ports, adapters + env factories (shared by api, worker, pipelines)
pipelines/                export, manifest, duckdb, datafusion, parity, publish, ml (package tl_pipelines)
infra/compose/  infra/k8s/  infra/terraform/
tests/fixtures/           golden.yaml (readable), generator seeds; tests/ e2e + cross-service
docs/                     architecture/ (this set), adr/, runbook.md, implementation-status.md
```

## Canonical names

**Roles:** `rep`, `operator`, `svc_import`, `svc_snapshot`, `svc_delivery`. DB login roles: `tl_migrator` (owner, migrations only), `tl_app` (non-owner, `NOBYPASSRLS`), `tl_worker` (non-owner, `NOBYPASSRLS`).

**Readiness status** (`ReadinessStatus`): `eligible`, `blocked`, `needs_review`, `score_unavailable`.

**Reason codes** (`ReasonCode`): `RESTRICTION_ACTIVE`, `FEED_STALE`, `FEED_INCOMPLETE`, `EVIDENCE_MISSING`, `COOLDOWN_ACTIVE`, `SCORER_UNAVAILABLE`, `SCORER_TIMEOUT`. Evaluation order: restriction → feed freshness/completeness → required evidence → cooldown.

**Decision actions:** `prioritize`, `defer`. **Delivery states:** `pending`, `synced`, `deferred`, `failed`, `unknown`. **Job states:** `queued`, `running`, `failed`, `complete`.

**Outbox operation types:** `crm_note`, `warehouse_upsert`. **Feature names:** `interest`, `follow_up_due`, `coverage_gap`.

**Versions carried on records:** `schema_version`, `feature_version` (`f1`), `decision_version` (`d1`), `policy_version` (`v4`, `v5`, …), `model_version` (`baseline-1`, challenger `lr-…`), `generation` (snapshot pointer, monotonic integer).

**Core tables** (all tenant-owned tables lead with `tenant_id` in PK/unique keys): `tenants`, `brands`, `territories`, `principals`, `memberships`, `territory_assignments`, `providers`, `provider_territories`, `plan_assignments`, `event_revisions`, `quarantined_records`, `provider_state`, `feed_checkpoints`, `policy_versions`, `policy_drafts`, `policy_pointer`, `snapshots`, `snapshot_rows`, `snapshot_pointer`, `previews`, `decisions`, `audit_log`, `outbox`, `delivery_attempts`, `import_jobs`, `simulations`, `simulation_results`, `feature_flags`.

**Fixed-point:** features are integer basis points `0..10000`; weights are basis points (`5000`, `3500`, `1500`); `score = round_half_up(Σ w_bp × f_bp / 1_000_000)` using integer arithmetic only.

**Time:** all instants UTC, `timestamptz` in PostgreSQL, ISO-8601 with `Z` on the wire. Every evaluation takes explicit `eval_time` and `known_cut`; nothing in `tl_decision` reads a clock. Feature window is half-open `[as_of − 14d, as_of)`. Cooldown boundary: blocked while `eval_time < touch.occurred_at + cooldown`; eligible at the exact boundary.

## Golden scenario anchors (hand-calculated; doc 03 owns the full fixture)

| Item | Value |
| --- | --- |
| Snapshot as-of | Mon 2026-01-05T12:00:00Z, policy `v4` (cooldown 48h) |
| Provider 1042 | rank 3; features interest 8000 (4 inbound / 5), follow_up_due 5000 (3.5d / 7d), coverage_gap 10000 ((4−0)/4) |
| Score | 5000·8000 + 3500·5000 + 1500·10000 = 72,500,000 → 72.5 → **73** |
| Tie case | a second provider at score 73 with higher provider ID ranks immediately after 1042 |
| Digital touch | occurred Tue 2026-01-06T10:00Z, known 10:10Z; invisible at 10:05, `blocked` at 10:15 until Thu 2026-01-08T10:00Z |
| Policy v5 | cooldown 72h; at Thu 11:00 → v4 eligible, v5 blocked until Fri 2026-01-09T10:00Z |
| Tenants | `t-north` and `t-south`, one brand each, two territories each, overlapping provider IDs (incl. 1042) |

## Acceptance ownership

| AC | Primary doc | AC | Primary doc |
| --- | --- | --- | --- |
| 01–03 | 03 (02 for time semantics) | 14–15 | 09 |
| 04–06 | 04, 05 | 16–17 | 10 |
| 07 | 02 | 18–21 | 11 |
| 08–09 | 06 | 22–23 | 12 |
| 10–11 | 07 | all | 12 (matrix) |
| 12–13 | 08 | | |

## Registered extensions and resolved conflicts (consistency pass 1)

These override anything in docs 01–13 that disagrees.

| Topic | Resolution |
| --- | --- |
| Environment switch | `APP_ENV=demo\|test\|production` (not `TL_ENV`). Demo identity (`DEMO_AUTH`, `X-Demo-Principal`), `X-Eval-Time`, demo clock, reset and crm_mock `/_fixtures` `/_faults` exist only when `APP_ENV≠production`; the app refuses to start in production if any is enabled. |
| Feature flags (per tenant, `feature_flags`) | `preview_cache` (off\|on), `challenger` (off\|shadow), `briefing` (off\|on). All off by default. |
| Timing defaults | `PREVIEW_TTL_SECONDS=120`, outbox lease 60 s, `CURSOR_TTL_SECONDS=900`, `SCORER_TIMEOUT_MS=2000`, briefing deadline 2 s. |
| Policy rule fields | `cooldown_hours` and `freshness_max_age_minutes` (=1440); stale ⇔ age **>** max. No `max_feed_age`. |
| Evaluation input | `EvaluationInput` carries `as_of`, `eval_time`, `known_cut`. A live preview uses features from the pinned snapshot `as_of` with readiness evaluated at `eval_time`/`known_cut`. |
| Snapshot rows | Every population provider gets a `snapshot_rows` row with `status`; `rank` is non-null only for rows `eligible` at `as_of`. The list endpoint returns ranked rows only. The population is `plan_assignments` valid at `as_of`. |
| Snapshot pointer key | `snapshot_pointer` PK `(tenant_id, brand_id, territory_id)` with `generation`, `source_cut`. |
| Feed completeness | `feed_checkpoints.completeness` (`complete\|incomplete\|unknown`, enum `Completeness`), plus `source_watermark` and `last_validated_sync_at`. `provider_state` references the checkpoint (`feed_checkpoint_id`), with no `feed_complete` column. Feeds: `crm_events`, `warehouse_delivery`. |
| Idempotency lock | Transaction-scoped advisory lock on hash(tenant, actor, key) plus the unique constraint on `decisions`. Lock order: advisory → `policy_pointer` → `provider_state`. `Idempotency-Key` is required for both prioritize and defer. |
| Policy 409 codes | `draft_version_conflict` (draft changed since the candidate version) and `policy_version_conflict` (expected prior ≠ current pointer). A publish never auto-rebases. |
| Jaccard | `|A∩B|/|A∪B|`; empty/empty = 1.0 (10000 bp). |
| Extra endpoints | `GET /v1/me`, `GET /v1/policies`, `GET /v1/simulations/{result_id}`, `POST /v1/snapshots/{territory_id}/rollback` (svc_snapshot/operator, audited), `POST /v1/decisions/{id}/briefing`, `GET /healthz`, `GET /readyz`. |
| Event kinds | `inbound_response`, `outreach_completed` (optional `plan_ref`), `digital_touch`, `restriction`. Quarantine reasons: `REVISION_CONFLICT`, `MISSING_OCCURRED_AT`, `OCCURRED_AFTER_KNOWN`, `SCHEMA_INVALID`. |
| Ports (doc 01) | `IdentityVerifier`, `ScoringPort`, `QueuePort`, `ObjectStorePort`, `WarehousePort`, `CrmClientPort`, `Clock`, `Telemetry`. |
| Schemas | Manifest `m1`, model artifact `ma1`, cursor/preview tokens HMAC-signed with `CURSOR_HMAC_KEYS` (rotation by key id). |
| Challenger math | Float evaluation (`math.exp`) is allowed only in the shadow challenger; baseline score/eligibility stays integer-only. |
| Test paths | Doc 12's acceptance matrix is canonical for test file paths and markers (`@pytest.mark.ac("AC-xx")`). |
| Fixture IDs | Tenants `t-north`/`t-south`, brands `br-north`/`br-south`, territories `north-1`, `north-2`, `south-1`, `south-2`, plans `PLAN-7`/`PLAN-S1`; event IDs `e-<provider>-<n>`. |

## Owner decisions (open questions resolved)

Each question was raised during design; the suggested answer below was **Accepted** by the owner on 2026-12-03 and is binding.

| # | Question (docs) | Decision | Status |
| --- | --- | --- | --- |
| Q1 | Snowflake isolation and unload auth (01, 11) | One shared database with a row access policy on `tenant_id`; one unload role per tenant restricted to its stage prefix `tenant=<id>/`; storage integration (no static keys). | Accepted |
| Q2 | Principal in more than one tenant (01, 04) | Not supported: one principal ↔ one tenant. `/v1/me` returns that tenant; a second membership is rejected at provisioning. | Accepted |
| Q3 | `Idempotency-Key` on `defer` (04) | Required for both `prioritize` and `defer`. Stricter than the spec, prevents duplicate defers. | Accepted |
| Q4 | Publish with a stale-based draft (09) | Reject with `409 draft_version_conflict`; the operator rebases explicitly by creating a new draft. No auto-rebase. | Accepted |
| Q5 | Simulation bounds and top-K (09) | Global constants set by env (`SIM_MAX_POPULATION=20000`, `SIM_TOP_K=20`); no per-tenant override. | Accepted |
| Q6 | Gating of test-only controls (04, 05, 11) | Triple guard: routes not mounted when `APP_ENV=production`; startup aborts if any demo/fault setting is on in production; an AC-18 test proves both. | Accepted |
| Q7 | Browser OIDC tokens (05) | Authorization code + PKCE, tokens in memory only, silent re-auth on expiry; no refresh-token persistence. | Accepted |
| Q8 | Mutable `snapshots.status` (02, 08) | Allowed as the only mutable snapshot column, with a DB trigger permitting only `staged→published` and `staged→failed`; `snapshot_rows` stay immutable. | Accepted |
| Q9 | Import staging and quarantine retention (07, 02) | Stage under the object-store tenant prefix `staging/tenant=<id>/job=<id>/`; `quarantined_records.raw_payload` kept 30 days, then purged by the worker (count retained). | Accepted |
| Q10 | Briefing flag off; unregistered names (04, 10) | Flag off → `403 feature_inactive` (fallback covers provider failures only). Register evidence key `shadow_model` and artifact type `ModelArtifact` (`ma1`). | Accepted |
| Q11 | Briefing provider and model (10) | `BRIEFING_PROVIDER=none\|anthropic`, `BRIEFING_MODEL` from env (default `claude-haiku-5-5`); `none` locally, so the deterministic summary is used. | Accepted |

## Environment-only switching (owner rule)

There is no AWS or Snowflake account yet. Every external dependency has a local implementation **in the same image**, chosen at startup from `.env`; moving to production changes env values only, never code or images.

| Port | Switch | Local (default) | Production |
| --- | --- | --- | --- |
| `IdentityVerifier` | `AUTH_MODE` | `demo` | `oidc` (+ `OIDC_ISSUERS`, `OIDC_AUDIENCE`) |
| `ScoringPort` | `SCORER_MODE` | `local` (in-process `tl_decision`) | `lambda` (+ `SCORER_LAMBDA_ALIAS_ARN`) |
| `QueuePort` | `QUEUE_MODE` | `memory` (unit tests) / `sqs` + `AWS_ENDPOINT_URL` → LocalStack (Compose) | `sqs` (endpoint unset) |
| `ObjectStorePort` | `OBJECT_STORE_MODE` | `fs` (unit tests, `OBJECT_STORE_ROOT`) / `s3` → LocalStack (Compose) | `s3` |
| `WarehousePort` | `WAREHOUSE_MODE` | `postgres` (schema `warehouse`, Parquet export via PyArrow) | `snowflake` (+ `SNOWFLAKE_*` secret refs) |
| `CrmClientPort` | `CRM_BASE_URL` | `crm_mock` service | real CRM URL |
| Briefing | `BRIEFING_PROVIDER` | `none` | `anthropic` (+ key via secret ref) |

Adapters are selected by one factory per port in `tl_platform.factory` (settings in `tl_platform.config`), shared by api and worker. Cloud adapters are implemented and contract-tested against the same port test suite as the local ones, with live calls `UNRUN` until credentials exist.

## Toolchain decision (owner rule: everything dockerized)

The host needs only Docker and Git. `infra/compose/compose.yaml` defines a `toolbox` service (image `tl-toolbox`, built from `infra/docker/toolbox.Dockerfile`: Python 3.12, uv, Node 22, pnpm, GNU make, Docker CLI for kind) with the repo mounted at `/work`. `scripts/tl.ps1 <target>` and `scripts/tl.sh <target>` run `docker compose run --rm toolbox make <target>`. Browser tests run in the self-built `tl-playwright` image (`infra/docker/playwright.Dockerfile`, Docker Hub `node:22-bookworm` + pinned Playwright/Chromium; MCR is unreachable from the dev network). Integration tests reach PostgreSQL at the Compose service `postgres`.

## Registered during implementation

| Step | Names |
| --- | --- |
| A2 | `Versions.policy_checksum`, `RankedRow`, `DECISION_VERSION="d1"`; `evaluate_readiness(..., as_of)` checks plan validity; golden fixture at `tests/fixtures/golden.yaml` (loader in test conftest). |
| A1 | Env: `POSTGRES_PASSWORD`, `WORKER_DATABASE_URL`, `OBJECT_STORE_ROOT`, `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, `TL_BRIEFING_API_KEY`. Toolbox pins: uv 0.9.5, Node 22.12.0 (raised from 22.11.0 in the Gate B review: rolldown requires >=22.12), pnpm 9.15.0, kind v0.25.0, postgres 17.2. |
| B2 | Env: `DEMO_CONTROLS` (demo clock/reset/eval-time/faults; refused in production), `SCORER_FAULT`, `QUEUE_URL`, `DLQ_URL`, `ARTIFACT_BUCKET`, `AWS_REGION`, `CRM_AUTH_SECRET_REF` (path of file holding the CRM bearer token), `SNOWFLAKE_PASSWORD`, `SNOWFLAKE_DATABASE`, `SNOWFLAKE_WAREHOUSE`; `.env.production.example`. Modules `tl_platform.config.Settings`, `tl_platform.ports`, `tl_platform.factory` (`make_identity/scorer/queue/object_store/warehouse/crm/clock`), `tl_platform.adapters.*`; `ScoreRequest`/`ScoreResponse` schema_version 1 (feature basis points in, `index`/`raw_micro`/`contributions` out); table `warehouse.events(tenant_id, event_id, revision, payload)`. |
| B1 | `tl_platform.db.make_engine`, `tl_platform.db.tenant_tx`; Alembic revision `0001` in `tl_platform/migrations` (`packages/platform/alembic.ini`); `make migrate`; DB role passwords are taken from the existing `DATABASE_URL` / `WORKER_DATABASE_URL`; `tl_app` has no access to `warehouse.events` (worker only); Compose toolbox now sets `DATABASE_URL`, `WORKER_DATABASE_URL`. |
| B3 | Package `tl_api` modules `app` (`create_app`), `auth`, `errors`, `tokens` (`TokenKeys`), `facts`, `routes`, `schemas`, `seed`, `demo`, `export_openapi`; migration `0002` adds `principals.home_tenant_id`, `plan_assignments.plan_id`, `plan_assignments.target_contacts`; demo principals `rep-north`, `op-north`, `rep-south`, `rep-unassigned`, `no-membership` (issuer `demo`); routes `/_demo/seed`, `/_demo/reset`, `/_demo/clock`; `make openapi`; compose services `migrate`, `api`; `DEMO_CONTROLS` is now set in `.env.example` and the `api` service; token typ values `snap`, `preview`. |
| B4 | Package `web/` (pnpm 9.15.0 lockfile, exact pins: react 19.3.1, vite 8.4.1, typescript 5.9.3, @tanstack/react-query 5.108.4, react-router-dom 7.18.7, openapi-fetch 0.17.0, openapi-typescript 7.13.0, vitest 5.1.2, jsdom 26.1.0, @playwright/test 1.65.2 with image `tl-playwright (superseded MCR image in B5)`); scripts `pnpm gen:api`, `pnpm test`, `pnpm e2e`; Make targets `web-gen`, `web-check`, `verify-e2e` (runs `scripts/e2e.sh` / `scripts/e2e.ps1` on the host; `scripts/tl.*` route `verify-e2e` and the last step of `verify` there); compose services `web` (nginx, `127.0.0.1:8080`, proxies `/v1 /_demo /healthz /readyz` to `api`, which no longer publishes a port) and `playwright` (profile `e2e`), volume `webmodules` (shared `web/node_modules`); `tests/e2e/bulk_seed.py` (adds 60 providers to `north-1` for paging specs); browser storage key `tl.principal` (demo identity). |
| B5 | `infra/docker/playwright.Dockerfile` (image `tl-playwright`, Docker Hub `node:22-bookworm`, replaces the MCR image); host scripts `scripts/demo.ps1`, `scripts/demo.sh`, `scripts/demo_replay.py`; `tl.*` and Make targets `demo`, `demo-stop`, `demo-reset`, `demo-replay`; `/_demo/clock` body field `sync` (bool, demo/test only: records a validated `crm_events` feed sync at the new clock time, simulating the C2 connector); `tl_api.seed.sync_feeds`. Localstack and other doc 11 §1 services are not added until a work package uses them. |
| C1 | `tl_crm_mock.app.create_app` (also `load_golden`); env `CRM_MOCK_CONTROLS`, `CRM_MOCK_CONTROL_TOKEN` (header `X-Control-Token`), `CRM_MOCK_CLIENT_SECRET`, `CRM_MOCK_FIXTURE_PATH`, `NOTE_MODE` (`idempotent` default \| `non_idempotent`); `APP_ENV` unset defaults to `production` in the mock; compose service `crm_mock` (internal, port 8081); `CRM_BASE_URL` set on `api`; `/_fixtures/clock` body `now` or `advance_seconds`; error bodies `{"detail": "invalid_cursor"\|"unauthorized"\|"token_expired"\|"body_mismatch"\|"not_found"}`. |
| C2 | `tl_worker.importer` (`ImportDeps`, `enqueue_import`, `process`, `run_once`, `job_id`, `MAX_RECEIVES`), `tl_worker.delivery` (`deliver`, `deliver_all`), `python -m tl_worker provision \| enqueue-import --tenant T \| import-worker [--once] \| deliver-warehouse`; `QueuePort.extend` (visibility heartbeat); `CrmClientPort.events` (`CrmHttpClient.events`); env `CRM_CLIENT_SECRET` (OAuth client credentials, `client_id` = tenant; the file-based `CRM_AUTH_SECRET_REF` stays for static tokens); `import_jobs.error_class` values `transient`, `timeout`, `auth_failed`, `cursor_invalid`, `permanent_4xx`, `schema_invalid`, `unexpected`; `audit_log.action` `import.revision_conflict`; queues `tl-import`, `tl-import-dlq`, bucket `tl-artifacts`; compose services `localstack`, `localstack_init`, `worker`, crm_mock `GET /healthz`; `make smoke-import` / `tl smoke-import` (`scripts/smoke_import.py`). No migration. |
| B-review | Make/`tl` target `ac05-perf` (`scripts/e2e.* perf`: seeds 10,000 providers via `tests/e2e/bulk_seed.py` env `BULK_COUNT`, runs `web/e2e/ac05-perf.spec.ts` under env `AC05_PERF=1`, resets the demo data, writes `evidence/ac05/ac05-perf.json`; compose `playwright` mounts `evidence/`). |
| C4 | Package `tl_pipelines` modules `common`, `manifest` (`Manifest`, `ManifestRejected`, `validate`), `export` (`export_run`), `features` (DuckDB, `run_duckdb`, `rank_population`), `audit` (DataFusion, `run_datafusion`), `parity` (`compare`), `publish` (`stage`, `validate_staged`, `publish`, `rollback`, `StaleRelease`, `GenerationConflict`, `ValidationFailed`), `run` (`run_pipeline`, `ParityFailed`); CLI `python -m tl_pipelines run\|publish\|rollback`; Make/`tl` target `verify-pipeline`; port method `WarehousePort.export_events(tenant_id, known_through, prefix, store)`, `tl_platform.adapters.objectstore.put_once`, `tl_platform.adapters.warehouse.event_schema`; env `SNOWFLAKE_STAGE`, `SNOWFLAKE_STORAGE_INTEGRATION` (Snowflake unload through a stage built on a storage integration, no static keys), `TL_PARITY_FAULT` (demo/test only); `make_warehouse` (postgres) prefers `WORKER_DATABASE_URL` (`warehouse.events` is worker-only); manifest fields `encryption`, `parameters.{brand_id,policy_rules,feed_completeness,last_validated_sync_at}`; evidence objects `_evidence/{duckdb_explain_analyze.txt,datafusion_plans.txt,row_counts.json,parity_report.json,engines.json}`; `snapshots.coverage` keys `base_generation`, `parity_digest`, `evidence`; audit `details.code` values `PARITY`, `VALIDATION`, `STALE_RELEASE` and the `ManifestRejected` codes under `pipeline.run_rejected`; fixture `tests/fixtures/analytics_parity.yaml`. The demo seed builds the Monday snapshot through this pipeline (`tl_api.seed.seed(..., store=)`); `tl_api.facts.publish_snapshot` remains only as a test helper for extra generations. |
| C3 | `POST /v1/decisions`, `GET /v1/decisions/{decision_id}`, `POST /v1/outbox/{outbox_id}/retry` (module `tl_api.decisions`, schemas `DecisionRequest`, `Decision`, `Delivery`, `DeliveryRef`, `OutboxRetry`); `tl_api.testing` (`HOOKS`, `fire`, points `after_locks`, `before_insert`, `after_insert`, active only when `APP_ENV=test`); `tl_worker.outbox` (`Dispatcher`, `Lease`, `claim`, `deliver_one`, `finalize`, `run_once`, `reconcile`); `python -m tl_worker dispatcher [--once] \| reconcile [--resend \| --abandon]`; compose service `dispatcher` and volume `democlock`; env `CRM_NOTE_IDEMPOTENT` (default true; false selects the POST adapter variant, `CrmClientPort.supports_idempotent_upsert`), `DEMO_CLOCK_FILE` (demo/test only: shares the demo clock with the dispatcher; refused in production); `tl_platform.digest.event_digest` (the one CRM-event digest, used by the importer and the demo seed), `tl_platform.facts` (`Context`, `load_context`, `load_facts`, `evaluate_at`, moved from `tl_api.facts`); migration `0003` (grants `UPDATE (updated_at)` on `provider_state` and column `UPDATE` on `outbox` to `tl_app`; deferred constraint trigger `decisions_have_note`); `CrmHttpClient(idempotent=, retries=, timeout=)`; crm_mock `GET /v1/notes?external_ref=` (non-idempotent mode only) and `timeout_after_commit` on `POST /v1/notes`; `delivery_attempts.outcome` values `synced`, `transient`, `ambiguous`, `failed`, `deferred`, `reconciled`; `outbox.error_class` values `transient`, `timeout`, `unexpected`, `ambiguous_outcome`, `permanent_4xx`, `auth_failed`, `attempts_exhausted`, `blocked_before_dispatch`, `abandoned`; audit actions `decision.prioritize`, `decision.defer`, `outbox.retry`, `outbox.deferred`, `outbox.reconciled`; test fixtures `flow`/`make_flow`/`hooks` (`tests/integration/conftest.py`), web screen `DecisionStatus` and component `DecisionButtons`. |
| D1 | Endpoints `POST /v1/policies/{id}/drafts`, `PUT /v1/policies/{id}/drafts/{draft_id}` (`{id}` is the policy id = `brand_id`), `GET /v1/policies`, `POST /v1/policies/{id}/simulation`, `GET /v1/simulations/{result_id}`, `POST /v1/policies/{id}/publish` (module `tl_api.policies`; operation ids `listPolicies`, `createDraft`, `updateDraft`, `submitSimulation`, `getSimulation`, `publishPolicy`); token typ `sim` (the opaque `result_id`); error codes `population_too_large` (422), `too_many_requests` (429, more than 3 active simulations per brand); schemas `PolicyList`, `PolicyDraft`, `PublishedPolicy`, `DraftCreate`, `DraftUpdate`, `SimulationRequest`, `SimulationAccepted`, `SimulationView`, `SimulationResult`, `PublishRequest`, `PublishResult`; payload keys `from_status`, `to_status`; migration `0004` (`simulations.pins` jsonb, `simulations.leased_until`, `UPDATE (leased_until)` to `tl_worker`); `tl_worker.simulator` (`Simulator`, `Job`, `claim`, `compute`, `finish`, `fail`, `run_job`, `run_once`, `jaccard_bp`), `python -m tl_worker simulator [--once]`, compose service `simulator`; `audit_log.action` `policy.publish` (details `prior_version`, `new_version`, `draft_id`, `draft_version`, `checksum`, `reason`); simulation `error_class` values `timeout`, `evaluator_error`, `internal`; audit lock order for publish: draft row then `policy_pointer`; demo principal `op-south` (t-south operator); web `Policies` screen (routes `/policies`, `/policies/:policyId/simulate?draft=&result=`, `/policies/:policyId/publish?draft=&v=`). |
| Gate C review | Env `MIGRATION_DATABASE_URL` (owner role: Alembic and the demo seed/reset only), `S3_CONTRACT_ENDPOINT` (toolbox only: LocalStack URL for `tests/pipelines/test_s3_contract.py`; the test skips when unset); `snapshot.generation` in API responses is the pointer generation while the snapshot is live. |
| D3 | Handler `tl_scoring_lambda.handler` (`lambda_handler`, `handle`, `UnsupportedVersion`; accepts request `schema_version` 0 (the reserved N-1 slot, same shape as 1) and 1, echoes it; anything else is a `FunctionError` the API maps to `SCORER_UNAVAILABLE`); `scripts/build_lambda.py` / `make build-lambda` (`dist/scoring_lambda.zip`: `tl_scoring_lambda` + `tl_decision` only); `scripts/release_lambda.py release\|rollback` (alias `live`, Description `previous=<N>`, receipt `evidence/release/<id>/lambda.json`). Images `tl-api`, `tl-worker`, `tl-crm-mock` from `infra/docker/service.Dockerfile` (`--build-arg PACKAGE=tl-api\|tl-worker\|tl-crm-mock`, `RELEASE`; env `TL_RELEASE` baked in; uid 10001; Python 3.12.16-slim-bookworm); tools image `tl-k8s` (`infra/docker/k8s.Dockerfile`: kubectl v1.31.4, kind v0.25.0, docker CLI); kind cluster `tl-kind`; Kustomize `infra/k8s/{base,overlays/kind,overlays/aws}`; objects: ConfigMap `tl-config`, Secret `tl-secrets` (never in git), ServiceAccounts `tl-api`, `tl-worker`, `tl-batch`, Deployments `api`, `worker`, `dispatcher`, Jobs `migrate`, `snapshot`, `audit` (created `suspend: true`, started by patching), kind-only `provision`, `postgres`, `localstack`, `crm-mock`; targets `smoke-k8s`, `smoke-k8s-down`, `release-k8s` (host-side, `scripts/k8s_smoke.{sh,ps1}`, `k8s_smoke_host.sh`), `iac-validate` (`scripts/iac_validate.sh`, image `hashicorp/terraform:1.9.8`), `smoke-cloud` (`scripts/smoke_cloud.py`, env `TL_CLOUD_OK`, exit 3 = UNRUN), `destroy-cloud` (`scripts/destroy_cloud.py <env>`, env `TL_DESTROY_APPROVED`); Terraform `infra/terraform/modules/{network,eks,ecr,rds,lambda_scorer,queues,artifact_bucket,iam_irsa,guard}`, `envs/disposable` (vars `env_name`, `owner`, `expiry`, `eks_public_access_cidrs`, `scorer_zip_path`); tags `tl:disposable=true`, `tl:env`, `tl:owner`, `tl:expiry`, `Project`, `Environment`. |
