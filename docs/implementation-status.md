# Implementation status
Updated: 2026-12-03T00:00:00Z · Commit: uncommitted · Gate: A (closed), B in progress
## Next unresolved item
A1 and A2 (decision core) done and reviewed; Gate A closed; B1 (schema + RLS) and B2 (config + adapters) done; B3 (API serving) done, next is B4 (web UI) and B5 (compose + make demo).
## Acceptance
| AC | Status | Command | Evidence |
| --- | --- | --- | --- |
| AC-01 | PASS | `powershell -File scripts/tl.ps1 lint typecheck verify-unit` | `packages/decision/tests/test_scoring_oracle.py`, `test_readiness.py`, `test_cooldown_boundary.py`, `test_policy.py`; fixture `tests/fixtures/golden.yaml` |
| AC-02 | UNRUN | `make verify-int` | UNRUN overall: core PASS (`packages/decision/tests/test_golden.py`); API part PASS via `powershell -File scripts/tl.ps1 verify-int` (`tests/integration/test_golden_cuts.py`, `test_stale_feed_preview.py`: Tue 10:05 eligible rank 3 / 73, 10:15 blocked `COOLDOWN_ACTIVE` `e-1042-dt1` until Thu 10:00, stale feed); Playwright part not implemented |
| AC-03 | UNRUN | `make verify-unit verify-int` | UNRUN overall: unit part done (`packages/decision/tests/test_window.py`, `test_golden.py`); DB and pipeline parts not implemented |
| AC-04 | UNRUN | `make verify` | UNRUN overall: API part PASS via `verify-int` (`tests/integration/test_pagination.py`, `test_api_authz.py`) and `verify-unit` (`tests/contract/test_openapi_drift.py`); web part (`list-filters.spec.ts`, generated types) not implemented |
| AC-05 | UNRUN | `pnpm -C web exec playwright test keyboard-journey axe` | UNRUN: not implemented yet |
| AC-06 | UNRUN | `make verify-int` | UNRUN overall: API part PASS via `verify-int` (`tests/integration/test_preview_outage.py`: timeout/unavailable/invalid response give `score_unavailable`, no preview row); commit-rejection part waits for `POST /v1/decisions` (doc 06); web part not implemented |
| AC-07 | UNRUN | `uv run pytest tests/integration -m ac07` | UNRUN overall: base part PASS via `powershell -File scripts/tl.ps1 verify-int` (`tests/integration/test_rls_isolation.py`, `test_pooled_tenant_switch.py`, catalog check in `test_migrations.py`); revocation and analytics-scope parts not implemented |
| AC-08 | UNRUN | `uv run pytest tests/integration -m ac08` | UNRUN: not implemented yet |
| AC-09 | UNRUN | `uv run pytest tests/integration -m ac09` | UNRUN: not implemented yet |
| AC-10 | UNRUN | `uv run pytest tests/integration -m ac10` | UNRUN: not implemented yet |
| AC-11 | UNRUN | `uv run pytest tests/integration -m ac11` | UNRUN: not implemented yet |
| AC-12 | UNRUN | `uv run pytest tests/pipelines -m ac12` | UNRUN: not implemented yet |
| AC-13 | UNRUN | `make verify-parity` | UNRUN: not implemented yet |
| AC-14 | UNRUN | `make verify-int` | UNRUN: not implemented yet |
| AC-15 | UNRUN | `uv run pytest tests/integration -m ac15` | UNRUN: not implemented yet |
| AC-16 | UNRUN | `uv run pytest -m ac16` | UNRUN: not implemented yet |
| AC-17 | UNRUN | `uv run pytest -m ac17` | UNRUN: not implemented yet |
| AC-18 | UNRUN | `make demo && make verify` | UNRUN: not implemented yet |
| AC-19 | UNRUN | `make smoke-k8s` | UNRUN: not implemented yet |
| AC-20 | UNRUN | `uv run pytest tests/e2e -m ac20` | UNRUN: not implemented yet |
| AC-21 | UNRUN | `TL_CLOUD_OK=1 make smoke-cloud` | UNRUN: not implemented yet |
| AC-22 | UNRUN | `make benchmark` | UNRUN: not implemented yet |
| AC-23 | UNRUN | `uv run python scripts/check_acceptance.py` | UNRUN: not implemented yet |
## Gates
A: closed | B: in progress (B1, B2, B3 done) | C: not started | D: not started | E: not started
## B3 notes
- Migration `0002`: `principals.home_tenant_id` (tenant discovery without a cross-tenant RLS read), `plan_assignments.plan_id/target_contacts` (the core needs them). Doc 04 sections 2, 3, 5, 7.2, 7.13, 8.1 adjusted; names registered in doc 00.
- Seed/reset run as the owner role (`MIGRATION_DATABASE_URL`, demo/test only); `tl_app` cannot write events, state or snapshot rows.
- The feed checkpoint is one row (Monday sync), so later golden syncs are not replayed; Thursday/Friday freshness cuts are not covered over HTTP yet.
- Not built here: `/readyz` migration-head and pointer checks, rate limiting (429), chunked-body cut, detail `delivery` (needs decisions), OTel spans (trace id is propagated, not exported).
- `tl_decision.rank_rows` walks its input twice, so it needs a list, not a generator.

## Decisions (material, one line each, link to ADR or doc)
- Toolchain runs only in the `toolbox` container (00 Toolchain decision); host needs Docker and Git.
## Environment notes (versions, ports, known local blockers)
- Pins: python 3.12, uv 0.9.5, node 22.11.0, pnpm 9.15.0, kind v0.25.0, docker CLI 27, postgres 17.2.
- Postgres published on 127.0.0.1:5432; Python venv lives in the container at /opt/venv.
- Run targets with `scripts/tl.ps1 <target>` (Windows) or `scripts/tl.sh <target>`.
## Resume
Prompt: "Resume from docs/implementation-status.md."
