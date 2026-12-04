# 12 · Testing strategy, acceptance matrix and gates

## Purpose

Defines how every acceptance criterion is proven, where the evidence lands, how gates A–E open and close, how benchmarks are measured, and how status is reported. This doc owns the matrix for all AC-01..AC-23; other docs own the designs behind each AC.

## Scope / non-goals

In scope: test layers and tooling, matrix, gates, benchmark plan, handoff file format, root `CLAUDE.md` outline, reporting rule. Non-goals: test case design per feature (owning docs), cloud setup (11).

## 1. Test pyramid and tooling

```
              Playwright + axe (web/e2e, tests/e2e)      few, slow, user journeys
           integration on real PostgreSQL 17             many; migrations, RLS, races, outbox, import
        pipeline parity (DuckDB vs DataFusion, fixtures) 
      unit (pure): tl_decision, tl_pipelines, tl_api     most; hypothesis for properties
```

| Layer | Tooling | Location |
| --- | --- | --- |
| Unit | `pytest`, hand-calculated oracle in `tests/fixtures/golden.yaml`; `hypothesis` for scorer bounds (score in 0..100, monotonic in each feature, tie ordering total), window half-open invariant, cursor tamper round-trip, cache key sensitivity | `packages/decision/tests/`, `services/*/tests/unit/`, `pipelines/tests/unit/` |
| Integration | `pytest` with session fixture `pg` that connects to PostgreSQL 17 (`TEST_DATABASE_URL`; in CI a service container, locally the Compose `postgres`), creates a throwaway database per session via `tl_migrator`, runs `alembic upgrade head`, hands out `tl_app`/`tl_worker` connections; per-test isolation by truncating tenant data in a savepoint-free transaction pattern (committed paths are tested for real, so cleanup is `TRUNCATE ... CASCADE` in teardown); concurrency tests use real threads/processes, never mocks of the DB | `tests/integration/` |
| Pipeline/parity | pytest over `tests/fixtures/parquet/` (hand-built) and a generated ~1M-event set; DuckDB and DataFusion each compared to the oracle and to each other | `tests/pipelines/` |
| Contract | OpenAPI export compared to committed `services/api/openapi.json`; `openapi-typescript` output diffed against `web/src/api/schema.d.ts`; Lambda request/response JSON Schema checked on both sides | `tests/contract/` |
| E2E | Playwright against Compose; `@axe-core/playwright` on core screens; keyboard-only journeys | `web/e2e/`, `tests/e2e/` |
| Runtime | kind smoke, release/rollback, env gating, trace correlation | `tests/e2e/`, `scripts/smoke-*.{sh,ps1}` |

Rules: no wall clock in `tl_decision` tests (explicit `eval_time`/`known_cut`); expected values are written literally from the hand calculation, never computed with the code under test; flaky tests are fixed or removed, not retried; every test file carries the AC ID in a marker `@pytest.mark.ac("AC-08")` and `make verify` fails if any AC lacks at least one marked test or a documented `UNRUN` entry.

## 2. Acceptance matrix

Commands run from repo root. Evidence path is where the run's receipt (junit XML, JSON, trace, screenshots) is written; `make verify` writes `evidence/verify/<ISO-ts>/`. Gate is the gate that must be green for the AC to close.

| AC | Requirement (summary) | Doc | Test file(s) | Command | Evidence | Gate |
| --- | --- | --- | --- | --- | --- | --- |
| AC-01 | Independent scorer oracle: 72.5→73, ties, invalid ranges, restriction precedence, incomplete feed, cooldown boundaries | 03 | `packages/decision/tests/test_scoring_oracle.py`, `test_readiness.py`, `test_cooldown_boundary.py` | `uv run pytest packages/decision -m ac01` | `evidence/verify/*/unit.xml` | A |
| AC-02 | Two Tuesday cuts: snapshot and preview show rank, status, evidence ID, reevaluation time; Playwright flow; stale-feed test | 03, 05 | `tests/integration/test_golden_cuts.py`, `web/e2e/golden-late-touch.spec.ts`, `tests/integration/test_stale_feed_preview.py` | `make verify-int` ; `pnpm -C web exec playwright test golden-late-touch` | `evidence/verify/*/int.xml`, `web/e2e/report/` | B |
| AC-03 | 14-day window bounds, ingest-cut visibility, correction across boundary, tombstones, missing vs observed-zero | 03, 02 | `packages/decision/tests/test_window.py`, `tests/integration/test_event_revisions.py`, `tests/pipelines/test_features_golden.py` | `make verify-unit verify-int` | `evidence/verify/*/` | A (start), C (complete) |
| AC-04 | 50-row page, stable pagination across publication and ties, filters, bad cursors rejected; types cannot drift | 04, 05 | `tests/integration/test_pagination.py`, `tests/contract/test_openapi_drift.py`, `web/e2e/list-filters.spec.ts` | `make verify` | `evidence/verify/*/contract.json` | B |
| AC-05 | Keyboard-only journey, axe zero serious/critical, 10,000 providers returns ≤50 rows, payload and timing captured | 05 | `web/e2e/keyboard-journey.spec.ts`, `web/e2e/axe.spec.ts`, `tests/integration/test_page_cap_10k.py` | `pnpm -C web exec playwright test keyboard-journey axe` ; `uv run pytest tests/integration/test_page_cap_10k.py` | `evidence/verify/*/axe.json`, `evidence/verify/*/page10k.json` | B |
| AC-06 | Valid preview, typed outage, stale/blocked states; outage cannot enable prioritize; stale response ignored | 04, 05 | `tests/integration/test_preview_outage.py`, `web/e2e/preview-states.spec.ts`, `web/src/hooks/usePreview.test.ts` | `make verify-int` ; Playwright | `evidence/verify/*/` | B |
| AC-07 | Two tenants, overlapping IDs, zero cross-tenant read/write; pooled connection alternation incl. rollback; revocation; analytics input access | 02 | `tests/integration/test_rls_isolation.py`, `test_pooled_tenant_switch.py`, `test_membership_revocation.py`, `tests/pipelines/test_input_scope.py` | `uv run pytest tests/integration -m ac07` | `evidence/verify/*/int.xml` | D |
| AC-08 | Concurrent identical commits one decision/audit/outbox; conflict on different payload; no partial writes; races with publication and state; stale preview rejected | 06 | `tests/integration/test_commit_concurrency.py`, `test_commit_atomicity.py`, `test_commit_races.py` | `uv run pytest tests/integration -m ac08` | `evidence/verify/*/int.xml` | C |
| AC-09 | Reproducible prior decision with original versions; withheld event after state change; superseded lease cannot finalize | 06 | `tests/integration/test_decision_replay.py`, `test_outbox_withhold.py`, `test_lease_supersede.py` | `uv run pytest tests/integration -m ac09` | `evidence/verify/*/int.xml` | C |
| AC-10 | Duplicate/out-of-order pages, interrupted import keeps cut, inconsistent duplicate revision, warehouse replay after ambiguous success | 07 | `tests/integration/test_import_pages.py`, `test_import_interrupt.py`, `test_warehouse_replay.py` | `uv run pytest tests/integration -m ac10` | `evidence/verify/*/int.xml` | C |
| AC-11 | 429, timeout after commit, same-reference replay, two workers, one remote note, DLQ/exhaustion and recovery, no-idempotency adapter reconciliation | 07 | `tests/integration/test_crm_faults.py`, `test_crm_two_workers.py`, `test_crm_reconcile.py` | `uv run pytest tests/integration -m ac11` | `evidence/verify/*/int.xml`, `evidence/verify/*/crm-receipts.json` | C |
| AC-12 | Manifest validation, authorized inputs only, tamper detection, tested Snowflake export, S3 contract with credentialed smoke status | 08 | `tests/pipelines/test_manifest.py`, `test_snowflake_export.py`, `test_s3_contract.py` | `uv run pytest tests/pipelines -m ac12` ; `make smoke-cloud` | `evidence/verify/*/pipelines.xml`, `evidence/smoke-cloud/` | C |
| AC-13 | DuckDB and DataFusion match oracle; mismatch blocks publication, keeps pointer; concurrent/older releases cannot regress; rollback increments generation | 08 | `tests/pipelines/test_two_engine_parity.py`, `test_publish_pointer.py`, `test_rollback_generation.py` | `make verify-parity` | `evidence/verify/*/parity.json` | C |
| AC-14 | Thursday 48h/72h difference, identical reruns, draft change cannot alter result, UI shows job state/counts/overlap | 09 | `tests/integration/test_simulation_thursday.py`, `test_simulation_determinism.py`, `web/e2e/simulation.spec.ts` | `make verify-int` ; Playwright | `evidence/verify/*/` | D |
| AC-15 | Concurrent publishes: one success; scoped access; historical rank stable while preview sees v5 | 09 | `tests/integration/test_policy_publish_race.py`, `test_policy_scope.py`, `test_policy_history_stable.py` | `uv run pytest tests/integration -m ac15` | `evidence/verify/*/int.xml` | D |
| AC-16 | Seeded training reproducible; temporal split and maturity; batch/Lambda evaluator parity; shadow has zero live effect; published evaluation | 10 | `pipelines/tests/ml/test_training_repro.py`, `test_temporal_split.py`, `tests/integration/test_shadow_no_effect.py`, `tests/e2e/test_evaluator_parity.py` | `uv run pytest -m ac16` | `evidence/verify/*/`, `evidence/ml/eval-<ts>.json` | E |
| AC-17 | Invalid/out-of-scope evidence, timeout, schema failure → deterministic fallback; valid briefing path; no effect on decisions/CRM/tenants | 10 | `tests/integration/test_briefing_fallback.py`, `test_briefing_scope.py`, `test_briefing_no_writes.py` | `uv run pytest -m ac17` | `evidence/verify/*/int.xml` | E |
| AC-18 | Clean checkout starts, resets, repeats without keys; verify passes on real PostgreSQL; demo identities and fault/reset unavailable outside demo/test | 11 | `tests/e2e/test_local_workflow.py`, `tests/e2e/test_env_gating.py` | `make demo && make verify` ; `uv run pytest tests/e2e/test_env_gating.py` | `evidence/verify/*/`, `evidence/demo/` | D |
| AC-19 | CI validates code, OpenAPI drift, migrations, tests, builds, manifests; kind smoke; release and rollback incl. API/scorer compatibility | 11 | `.github/workflows/ci.yml`, `tests/e2e/test_release_compat.py`, `tests/contract/test_migrations_roundtrip.py` | `make smoke-k8s` ; `uv run pytest tests/e2e/test_release_compat.py` | `evidence/smoke-k8s/`, `evidence/release/` , CI run URL | D |
| AC-20 | Redacted trace for one normal and one degraded flow; one alert firing; documented recovery; authorized replay | 11 | `tests/e2e/test_trace_correlation.py`, `test_alert_outbox_stuck.py`, `test_replay_authz.py`, `test_log_redaction.py` | `uv run pytest tests/e2e -m ac20` | `evidence/observability/` | D |
| AC-21 | Credentialed AWS+Snowflake smoke when authorized; receipts; precise unrun steps otherwise | 11 | `scripts/smoke-cloud.*`, `tests/cloud/test_cloud_receipts.py` | `TL_CLOUD_OK=1 make smoke-cloud` | `evidence/smoke-cloud/`, `evidence/cleanup/` | D (UNRUN allowed) |
| AC-22 | Benchmarks reproducible; actual vs targets, misses and bottlenecks; unapproved cloud = `UNRUN` | 12 | `benchmarks/` harness, `tests/bench/test_bench_schema.py` | `make benchmark` | `evidence/benchmark/<run-id>/` | E |
| AC-23 | README reproduces demo and verification; clean diff; every AC has evidence and status; external dependencies identified | 12 | `tests/e2e/test_readme_commands.py`, `scripts/check_acceptance.py` | `uv run python scripts/check_acceptance.py` | `docs/acceptance-report.md`, `docs/implementation-status.md` | E |

`scripts/check_acceptance.py` parses `docs/acceptance-report.md` and the `ac` markers, fails if any AC lacks status, command and evidence path, if a `PASS` evidence file is missing, and scans the diff for secret patterns, `.env` files and generated clutter (AC-23).

## 3. Gates

```mermaid
flowchart LR
  A["A Decision core<br/>entry: repo + fixtures<br/>exit: AC-01 PASS, AC-02/03 started"] --> B["B Local product<br/>entry: A green<br/>exit: AC-02,04,05,06 PASS on seeded snapshot"]
  B --> C["C Data and decisions<br/>entry: B green<br/>exit: AC-03,08-13 PASS, real analytics demo"]
  C --> D["D Controls and runtime<br/>entry: C green<br/>exit: AC-07,14,15,18,19,20 PASS, AC-21 PASS or UNRUN"]
  D --> E["E Evidence and release<br/>entry: D green<br/>exit: AC-16,17,22,23 closed, full make verify rerun green"]
```

| Gate | Entry | Exit (all required) |
| --- | --- | --- |
| A | fixtures and `uv` workspace exist | `make verify-unit` green for `tl_decision`; oracle values literal; AC-01 PASS; AC-02/03 unit parts started |
| B | A exit | `make demo` serves seeded snapshot; AC-02, 04, 05, 06 PASS; production scope checks wired (401/403/404 tests pass) |
| C | B exit | CRM mock, import, outbox, adapters, both engines, publication done; seed-only path replaced by analytics-built snapshot; AC-03 and AC-08..13 PASS |
| D | C exit | RLS, simulation/publish, Lambda parity, kind, IaC `terraform validate`, CI, observability; AC-07, 14, 15, 18, 19, 20 PASS; AC-21 PASS or `UNRUN` with reason |
| E | D exit | challenger, briefing, benchmark, docs; AC-16, 17, 22, 23 closed; `make verify` rerun from clean checkout green |

A gate may not close while any of its ACs is `FAIL`. `UNRUN` is permitted at a gate only for ACs that depend on credentials, authorization or unapproved cloud runs, and each such entry carries the precise missing step.

## 4. Benchmark plan (`make benchmark`, `benchmarks/`)

Fixed seeds in `benchmarks/config.yaml`; environment (CPU, RAM, OS, Docker version, commit SHA, Compose or cloud) recorded in every run. Targets are proposals to validate; numbers are never claimed without a raw result file.

| Experiment | Method | Target | Evidence |
| --- | --- | --- | --- |
| Serving | `benchmarks/serving.py` (asyncio HTTP load, open-loop) at 20 combined rps for 600 s; mix 60% list, 30% preview, 10% detail; fixture with 10,000 providers; warm/cold cohorts separated (first 30 s after restart or Lambda cold start tagged cold) | warm p95 ≤ 350 ms list, ≤ 700 ms preview, unexpected errors < 1%; report p50/p95/p99, mix, cohort sizes, location; cache-off vs cache-on only if `preview_cache` enabled | `serving.json` (per-request latencies), `serving-summary.md` |
| Batch | generator `pipelines/bench/gen_events.py --events 1000000 --seed 42`; layouts: sorted/compacted vs unsorted Parquet (row-group size, sort key `tenant_id,provider_id,occurred_at`); run each layout in DuckDB and DataFusion on the same files, same CPU/memory limits; 5 repetitions, cold and warm file cache, concurrency 1 and 4; same oracle check on output | no pass/fail target; report elapsed, peak RSS, scanned bytes/row groups where exposed, layout metadata (files, row groups, sizes) | `batch.json`, `batch-summary.md` |
| Cost | `benchmarks/cost.py` reads Lambda billed duration and memory from invoke receipts (cloud) and applies recorded unit prices with date and region; separate lines for live scores per 1,000, infrastructure, warehouse, transfer, logs, storage; Snowflake credits only from measured authorized runs | report only; local runs mark cost `UNRUN` | `cost.json` |
| Resilience | scripted: stale feed, scorer outage, parity mismatch, retry exhaustion; per scenario record user-visible state (screenshot/API payload), telemetry (metric, trace id), recovery steps, and measured decision-to-sync time with retry/conflict counts | each scenario shows state, telemetry and recovery | `resilience.json`, `evidence/observability/` |
| Human workflow | `docs/walkthrough.md` script with timed steps (choose eligible candidate, identify blocking reason, verify sync); n and conditions recorded; one video or reproducible script showing weekly-to-current change, policy publish and durable retry | recorded only; no claim beyond sample | `human-workflow.json` |

Evidence format: each run directory `evidence/benchmark/<run-id>/` holds `meta.json` (`{run_id, git_sha, started_at_utc, env:{cpu, ram_gb, os, docker, location}, seeds, config_hash}`), raw files, `summary.md` with a table of `metric | target | observed | status (PASS/FAIL/UNRUN) | note`, and for each FAIL a bottleneck and a follow-up hypothesis. Cloud-dependent rows are `UNRUN` unless `smoke-cloud` receipts exist. No clinical or commercial lift claims; data is synthetic.

## 5. `docs/implementation-status.md` (under 80 lines)

```
# Implementation status
Updated: <UTC ts> · Commit: <sha> · Gate: <A-E current>
## Next unresolved item
<single line: item, blocker or next command>
## Acceptance
| AC | Status | Command | Evidence |
(23 rows: PASS | FAIL | UNRUN; evidence path or "UNRUN: <missing step>")
## Gates
A: closed <date> | B: ... (one line each)
## Decisions (material, one line each, link to ADR or doc)
## Environment notes (versions, ports, known local blockers)
## Resume
Prompt: "Resume from docs/implementation-status.md."
```

Rules: rows are rewritten in place, no history log; at most 5 decision lines and 5 environment lines; the table is the only place status lives; command output is never pasted, only paths. A gate closure updates both Gates and Acceptance in the same edit.

## 6. Root `CLAUDE.md` outline (short, durable rules and pointers; does not import the spec)

1. Project one-liner and pointer to `docs/architecture/00-index-and-conventions.md` (canonical names) and the spec path.
2. Commands: `make demo`, `make verify`, focused `verify-*`, PowerShell mirrors.
3. Durable rules: `tl_decision` is pure (no I/O, no clock, stdlib only); integer basis-point arithmetic only; all instants UTC; every tenant table leads with `tenant_id` and uses RLS; app roles are non-owner `NOBYPASSRLS`; no ORM sessions in commit paths; never hardcode secrets; demo/fault/reset routes only under `APP_ENV=demo|test`.
4. Testing rules: real PostgreSQL for integration; hand-calculated literals for oracles; mark tests with `ac` marker; repair failing checks before marking PASS.
5. Reporting rule (section 7) and handoff file maintenance.
6. Boundaries: no cloud provisioning, live credentials, or GitHub publication without explicit authorization; `make smoke-cloud` and `destroy-cloud` are opt-in.
7. Context hygiene: read only active line ranges; keep command output to failures and summaries; one primary session.

## 7. PASS / FAIL / UNRUN rule

- `PASS`: the exact command in the matrix ran in this checkout, exited 0, and the evidence file exists and is referenced with its timestamp and commit SHA.
- `FAIL`: the command ran and a check failed, or evidence is missing/contradicts the claim. A FAIL is repaired before any PASS is recorded; it is never relabeled UNRUN.
- `UNRUN`: the command was not executed (missing credentials, authorization, unavailable external service, or measurement not yet taken). Each carries the precise missing step and the command to run when available.
- A partial result is `FAIL` unless the AC explicitly splits local and credentialed parts, in which case the local part is `PASS` and the credentialed part is listed `UNRUN` on its own row in `docs/acceptance-report.md`.
- Every final report lists all `FAIL` and `UNRUN` items first. Local emulation never upgrades a credentialed check to PASS.

## Failure modes

- Evidence rot: `check_acceptance.py` verifies file existence and that the recorded SHA matches `HEAD` or marks the row stale.
- Flaky concurrency tests: use barriers and fixed iteration counts, assert on final DB state, not timing.
- Benchmark noise: report repetitions and spread; a single run never closes AC-22 alone.
- Playwright/Compose startup race: tests wait on `/readyz` via the Compose `--wait`.

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-22 | `tests/bench/test_bench_schema.py` validates evidence format; `make benchmark` run record in `evidence/benchmark/` |
| AC-23 | `scripts/check_acceptance.py`, `tests/e2e/test_readme_commands.py`, final `docs/acceptance-report.md` |
| AC-01..21 | Matrix in section 2 (owning docs hold the designs) |

## Open questions

1. Whether `scripts/check_acceptance.py` should be a CI required check (assumed yes at gate E only).
2. Human-workflow sample size is limited to the owner and any volunteers; recorded as n, not generalized.
