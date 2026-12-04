# Running TerritoryLens

Everything runs in Docker. The host needs only Docker (Compose v2, running), Git and PowerShell (Windows) or a POSIX shell with `curl` (Linux/macOS). Python, uv, Node, pnpm, make and the browsers live in containers. Port `8080` (web) and `5432` (PostgreSQL) must be free on `127.0.0.1`.

Below, `tl` means `powershell -File scripts/tl.ps1` on Windows and `scripts/tl.sh` on Linux/macOS.

## 1. Clone and configure

```powershell
git clone <repo-url> TerritoryLens
cd TerritoryLens
Copy-Item .env.example .env      # Linux/macOS: cp .env.example .env
```

`.env` holds local defaults (no real secrets). The scripts also work without it.

## 2. Start the demo

```
tl demo
```

Builds the images (first run: several minutes), starts `postgres`, `migrate`, `api` and `web` (`crm_mock` starts with `docker compose up`; the demo script does not need it until C2), waits for `/readyz`, seeds the golden dataset and prints:

```
TerritoryLens demo: http://127.0.0.1:8080
Principals ...: rep-north, op-north, rep-south, rep-unassigned, no-membership
```

Open http://127.0.0.1:8080 and pick a demo identity. `rep-north` sees territory `north-1`; `op-north` sees `north-1` and `north-2`; `rep-south` sees `south-1`; `rep-unassigned` and `no-membership` see nothing. The API is reachable only through that port (nginx).

The seed is Monday 2026-01-05 data. With the real clock every provider reads `FEED_STALE` (the feed was last synced in January 2026), so move the demo clock to a golden cut first:

```sh
curl -s -XPOST localhost:8080/_demo/clock -H 'content-type: application/json' \
  -d '{"now":"2026-01-06T10:15:00Z","sync":true}'
curl -s -H 'X-Demo-Principal: rep-north' localhost:8080/v1/me
curl -s -H 'X-Demo-Principal: rep-north' 'localhost:8080/v1/territories/north-1/recommendations?limit=5'
```

`"sync": true` simulates a connector sync at that time (records a validated feed checkpoint; the real connector arrives in C2). Without it the checkpoint stays at Monday and later cuts are `FEED_STALE`, which is the stale case. `X-Eval-Time: <iso>` on a request evaluates that single request at another time. The `/_demo/*` routes, `X-Eval-Time` and `sync` exist only when `APP_ENV` is `demo` or `test` and `DEMO_CONTROLS=true`.

### The CRM mock

`crm_mock` (port 8081) is on the internal Compose network only, not published. `api` and the future worker reach it as `CRM_BASE_URL=http://crm_mock:8081`. Start it with `docker compose -f infra/compose/compose.yaml up -d crm_mock`. It serves the golden events per tenant (`client_id` = tenant id) and idempotent notes. Its `/_fixtures` and `/_faults` controls exist only when `APP_ENV` is `demo`/`test` and `CRM_MOCK_CONTROLS=true`, and need `X-Control-Token`. Script a fault from the toolbox (the dev token and secret are in `.env.example`):

```sh
docker compose -f infra/compose/compose.yaml run --rm toolbox sh -c '
  H="X-Control-Token: dev-crm-control-token"
  curl -s -XPUT http://crm_mock:8081/_faults -H "$H" -H "content-type: application/json"     -d "{\"rules\":[{\"match\":{\"method\":\"PUT\",\"path\":\"/v1/notes/*\",\"nth\":[1]},\"action\":{\"type\":\"status\",\"status\":429,\"headers\":{\"Retry-After\":\"2\"}}}]}"
  curl -s http://crm_mock:8081/_fixtures/state -H "$H"      # notes, events, call counts
  curl -s -XDELETE http://crm_mock:8081/_faults -H "$H"     # clear the script
  curl -s -XPOST http://crm_mock:8081/_fixtures/reset -H "$H"'
```

Actions: `status`, `expire_auth`, `delay`, `repeat_events`, `reorder_events`, `timeout_after_commit` (doc 07 section 2).

## 3. Replay the golden timeline

```
tl demo-replay
```

Resets the data, then moves the demo clock (with sync) through each cut and prints provider 1042's status under policy `v4`:

```
Mon snapshot  2026-01-05T12:00:00Z  provider 1042 (policy v4): eligible []
Tue 10:05     2026-01-06T10:05:00Z  provider 1042 (policy v4): eligible []
Tue 10:15     2026-01-06T10:15:00Z  provider 1042 (policy v4): blocked ['COOLDOWN_ACTIVE'] until 2026-01-08T10:00:00Z
Thu 10:00     2026-01-08T10:00:00Z  provider 1042 (policy v4): eligible []
Thu 11:00     2026-01-08T11:00:00Z  provider 1042 (policy v4): eligible []
```

The v5 policy (72 h cooldown, blocked at Thu 11:00) needs policy publication, which arrives in D1.

## 4. Reset and stop

```
tl demo-reset     # wipes and reseeds the golden data (the demo clock keeps its value)
tl demo-stop      # docker compose down (data volume kept; add `down -v` by hand to delete it)
```

## 5. Tests

```
tl lint typecheck verify-unit verify-int web-check
tl verify-e2e
tl verify          # all of the above
tl ac05-perf       # AC-05: 10,000 providers, writes evidence/ac05/ac05-perf.json
```

- `verify-unit`: decision core, adapters, contracts. `verify-int`: PostgreSQL integration tests (RLS, API, golden cuts, demo clock sync); each session creates and drops a throwaway `tl_test_*` database as `tl_app` / `tl_worker`.
- `web-check`: tsc, Vitest, and a check that the generated client `web/src/api/schema.d.ts` matches the API.
- `verify-e2e`: runs on the host. It rebuilds `web`, resets the demo data, adds 60 providers (`tests/e2e/bulk_seed.py`), then runs the Playwright specs (the perf spec is skipped here) in the `playwright` service (image built from `infra/docker/playwright.Dockerfile` on Docker Hub's `node:22-bookworm`; no Microsoft registry needed). It resets the demo data, so do not run it while you depend on it. First run builds the image (about 7 minutes); reports are in `web/test-results/`. `ac05-perf` does the same with 10,000 providers, runs only `ac05-perf.spec.ts`, resets the demo data again afterwards and rewrites the small committed evidence file.

`scripts/tl.sh openapi` rewrites `services/api/openapi.json` (a test fails when it drifts). `tl migrate` runs Alembic on the Compose postgres (forward-only, safe to re-run).

## 6. Troubleshooting

- `failed to copy`, `EOF` or `failed to resolve source metadata` during a build or pull: transient registry failure; run the same command again. Only Docker Hub is used.
- `port is already allocated` / `address already in use` on 8080 or 5432: stop the other process or container (`docker ps`), or run `tl demo-stop` for a previous TerritoryLens stack.
- `/readyz` never turns green: `docker compose -f infra/compose/compose.yaml logs migrate api`.
- Everything shows `FEED_STALE`: the clock is real time; set the clock with `"sync": true` (section 2) or run `tl demo-replay`.
- Playwright cannot reach `web`: another `docker compose down` removed it; rerun `tl verify-e2e` (it starts `web` itself).

## Switching to production

Environment only: no code change, no rebuild, same image. Copy `.env.production.example` to the deployment's environment (or `.env`), replace the placeholders, and supply secrets through the secret store. It selects `AUTH_MODE=oidc`, `SCORER_MODE=lambda`, `QUEUE_MODE=sqs`, `OBJECT_STORE_MODE=s3`, `WAREHOUSE_MODE=snowflake` and the real `CRM_BASE_URL`; leave `AWS_ENDPOINT_URL` unset. With `APP_ENV=production` startup refuses `AUTH_MODE=demo`, `DEMO_AUTH`, `DEMO_CONTROLS` and `SCORER_FAULT`. Cloud adapters are tested against moto and stubs; live AWS/Snowflake calls are `UNRUN` until credentials exist.

## Not yet available

Decisions and policy screens (C3, D1), localstack, worker and observability services (C and D gates), and the kind smoke test.
