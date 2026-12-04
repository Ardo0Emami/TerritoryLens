# Running TerritoryLens

Prerequisites: Docker Desktop (or Docker Engine with the Compose plugin) running, and Git. Nothing else is installed on the host; Python, uv, Node, pnpm and make all live in the `toolbox` container.

## Windows (PowerShell)

```powershell
git clone <repo-url> TerritoryLens
cd TerritoryLens
Copy-Item .env.example .env
docker compose -f infra/compose/compose.yaml build toolbox
powershell -File scripts/tl.ps1 verify-unit
```

## Linux / macOS

```sh
git clone <repo-url> TerritoryLens
cd TerritoryLens
cp .env.example .env
docker compose -f infra/compose/compose.yaml build toolbox
scripts/tl.sh verify-unit
```

Expected: all unit tests pass (decision-core oracle and golden scenario tests included) and the command exits 0. The first run builds the image and pulls PostgreSQL 17, so it takes a few minutes. If a registry download fails with `failed to copy`, run the command again.

Other targets use the same wrapper, for example `scripts/tl.sh lint typecheck`, or `verify` for everything. Run `docker compose -f infra/compose/compose.yaml down` to stop PostgreSQL (`down -v` also deletes its data).

## Switching to production

Environment only: no code change, no rebuild, same image. Copy `.env.production.example` to the deployment's environment (or `.env`), replace the placeholders, and supply secrets through the secret store. It selects `AUTH_MODE=oidc`, `SCORER_MODE=lambda`, `QUEUE_MODE=sqs`, `OBJECT_STORE_MODE=s3`, `WAREHOUSE_MODE=snowflake` and the real `CRM_BASE_URL`; leave `AWS_ENDPOINT_URL` unset. With `APP_ENV=production` startup refuses `AUTH_MODE=demo`, `DEMO_AUTH`, `DEMO_CONTROLS` and `SCORER_FAULT`. Cloud adapters are tested against moto and stubs; live AWS/Snowflake calls are `UNRUN` until credentials exist.

## Database migrations and integration tests

```sh
scripts/tl.sh migrate        # alembic upgrade head on the Compose postgres, as tl_migrator
scripts/tl.sh verify-int     # integration tests against Compose postgres
```

`migrate` is forward-only and safe to re-run. It creates the roles `tl_app` and `tl_worker` and sets their passwords from the passwords in `DATABASE_URL` and `WORKER_DATABASE_URL`. `verify-int` creates a throwaway `tl_test_*` database per session, migrates it, runs the tests as `tl_app`/`tl_worker`, then drops it.

## API in demo mode

```sh
docker compose -f infra/compose/compose.yaml up -d web     # postgres -> migrate -> api; nginx on 127.0.0.1:8080 proxies /v1 and /_demo to the api
curl -s -XPOST localhost:8080/_demo/seed                    # golden scenario (POST /_demo/reset re-seeds from scratch)
curl -s -XPOST localhost:8080/_demo/clock -H 'content-type: application/json' -d '{"now":"2026-01-06T10:15:00Z"}'
curl -s -H 'X-Demo-Principal: rep-north' localhost:8080/v1/me
curl -s -H 'X-Demo-Principal: rep-north' 'localhost:8080/v1/territories/north-1/recommendations?limit=5'
curl -s -XPOST -H 'X-Demo-Principal: rep-north' -H 'content-type: application/json'   -d '{"territory_id":"north-1","snapshot_ref":"<ref from /v1/me>"}'   localhost:8080/v1/providers/1042/decision-preview
```

Demo principals: `rep-north`, `op-north`, `rep-south`, `rep-unassigned`, `no-membership`. The `/_demo/*` routes and the `X-Eval-Time` header (a per-request evaluation time, e.g. `2026-01-06T10:05:00Z`) exist only with `APP_ENV=demo|test` and `DEMO_CONTROLS=true`. The feed checkpoint is the Monday sync, so with the real clock readiness shows `FEED_STALE`; set the clock or `X-Eval-Time` to a golden cut (Mon 2026-01-05 to Wed 2026-01-07) to see the documented states. `SCORER_FAULT=timeout|unavailable` makes previews return `score_unavailable`. OpenAPI: `scripts/tl.sh openapi` rewrites `services/api/openapi.json` (a test fails when it drifts).

## Web UI and browser tests

```sh
docker compose -f infra/compose/compose.yaml up -d --build web   # then seed (below)
curl -s -XPOST localhost:8080/_demo/seed
```

Open http://localhost:8080 and pick a demo identity (`rep-north` shows territory `north-1`). The seeded data is Monday's snapshot; with the real clock every provider reads `FEED_STALE`, so set the demo clock first (`/_demo/clock`, see above) to e.g. `2026-01-06T10:15:00Z`. The API is only reachable through that port (nginx); `api` publishes none.

```sh
powershell -File scripts/tl.ps1 web-gen web-check   # regenerate web/src/api/schema.d.ts; tsc + Vitest + client drift check
powershell -File scripts/tl.ps1 verify-e2e          # Playwright (needs the pinned image mcr.microsoft.com/playwright:v1.65.2-noble)
```

`verify-e2e` runs on the host through `scripts/e2e.ps1` / `scripts/e2e.sh` because it starts sibling compose services (the toolbox cannot bind-mount the repo for them). It rebuilds `web`, resets the demo data, adds 60 providers (`tests/e2e/bulk_seed.py`) and runs `web/e2e/*.spec.ts` in the `playwright` service (reports in `web/test-results/`). `tl.ps1 verify` runs the toolbox targets, then this. Do not run it while you depend on the demo data: it resets it.

## Coming in later steps

- `demo` (seeded local product): placeholder, added in B5. Today it only prints a message.
- Decisions and policy screens in the UI are inactive until C3 and D1.
- kind smoke test (`smoke-k8s`): not yet implemented.
