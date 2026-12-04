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
docker compose -f infra/compose/compose.yaml up -d api     # postgres -> migrate -> uvicorn on 127.0.0.1:8080
curl -s -XPOST localhost:8080/_demo/seed                    # golden scenario (POST /_demo/reset re-seeds from scratch)
curl -s -XPOST localhost:8080/_demo/clock -H 'content-type: application/json' -d '{"now":"2026-01-06T10:15:00Z"}'
curl -s -H 'X-Demo-Principal: rep-north' localhost:8080/v1/me
curl -s -H 'X-Demo-Principal: rep-north' 'localhost:8080/v1/territories/north-1/recommendations?limit=5'
curl -s -XPOST -H 'X-Demo-Principal: rep-north' -H 'content-type: application/json'   -d '{"territory_id":"north-1","snapshot_ref":"<ref from /v1/me>"}'   localhost:8080/v1/providers/1042/decision-preview
```

Demo principals: `rep-north`, `op-north`, `rep-south`, `rep-unassigned`, `no-membership`. The `/_demo/*` routes and the `X-Eval-Time` header (a per-request evaluation time, e.g. `2026-01-06T10:05:00Z`) exist only with `APP_ENV=demo|test` and `DEMO_CONTROLS=true`. The feed checkpoint is the Monday sync, so with the real clock readiness shows `FEED_STALE`; set the clock or `X-Eval-Time` to a golden cut (Mon 2026-01-05 to Wed 2026-01-07) to see the documented states. `SCORER_FAULT=timeout|unavailable` makes previews return `score_unavailable`. OpenAPI: `scripts/tl.sh openapi` rewrites `services/api/openapi.json` (a test fails when it drifts).

## Coming in later steps

- `demo` (seeded local product): placeholder, added in B5. Today it only prints a message.
- `verify-e2e` (browser tests): placeholder, added in B5.
- kind smoke test (`smoke-k8s`): not yet implemented.
