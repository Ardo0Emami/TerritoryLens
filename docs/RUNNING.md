# Running TerritoryLens

Everything runs in Docker. The host needs only Docker (Compose v2, running), Git and PowerShell (Windows) or a POSIX shell with `curl` (Linux/macOS). Python, uv, Node, pnpm, make and the browsers live in containers. Port `8080` (web) and `5432` (PostgreSQL) must be free on `127.0.0.1`.

Below, `tl` means `powershell -File scripts/tl.ps1` on Windows and `scripts/tl.sh` on Linux/macOS.

The `curl` and `docker compose ... sh -c '...'` snippets are POSIX shell. On Windows run them in Git Bash (installed with Git) and set `MSYS_NO_PATHCONV=1` first, otherwise Git Bash rewrites `/work/...` arguments into `C:/Program Files/Git/work/...`; Windows PowerShell 5.1 strips the double quotes inside JSON arguments and aliases `curl` to `Invoke-WebRequest`. The `tl` targets and plain `docker compose ... run` commands without quoted JSON work in both.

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

Builds the images (first run: several minutes), starts `postgres`, `migrate`, `api`, `web`, `crm_mock` and `dispatcher` (the outbox dispatcher that delivers CRM notes), waits for `/readyz`, seeds the golden dataset and prints:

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

`"sync": true` simulates a connector sync at that time (records a validated feed checkpoint; the import worker below does it for real). Without it the checkpoint stays at Monday and later cuts are `FEED_STALE`, which is the stale case. `X-Eval-Time: <iso>` on a request evaluates that single request at another time. The `/_demo/*` routes, `X-Eval-Time` and `sync` exist only when `APP_ENV` is `demo` or `test` and `DEMO_CONTROLS=true`.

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

### The import worker and LocalStack (C2)

`localstack` (Docker Hub `localstack/localstack:3.8.1`, SQS and S3 only, internal network) and the one-shot `localstack_init` (`python -m tl_worker provision`: DLQ `tl-import-dlq`, queue `tl-import` with a 300 s visibility timeout and a redrive policy of 5 receives, bucket `tl-artifacts`, all through boto3) are part of the stack, and so is `worker` (`python -m tl_worker import-worker`, `QUEUE_MODE=sqs`, `OBJECT_STORE_MODE=s3`, `AWS_ENDPOINT_URL=http://localstack:4566`, `CRM_BASE_URL=http://crm_mock:8081`, `APP_ENV=demo`). Start them with `docker compose -f infra/compose/compose.yaml up -d worker`. Production uses the same code with `AWS_ENDPOINT_URL` unset, `CRM_BASE_URL` set to the real CRM and its credentials in `CRM_CLIENT_SECRET` (OAuth client credentials, `client_id` = tenant id).

Trigger an import for a tenant (the job ID is `imp_<tenant>_crm_events_<cut>`; enqueueing the same cut again is a no-op):

```
docker compose -f infra/compose/compose.yaml run --rm worker uv run python -m tl_worker enqueue-import --tenant t-north
docker compose -f infra/compose/compose.yaml logs -f worker      # job progress, warehouse delivery
```

The worker pages the CRM under a fixed cut, stages pages under `staging/tenant=<id>/job=<id>/`, applies everything in one transaction, then advances `feed_checkpoints` (`crm_events`) and delivers `warehouse_upsert` rows (`warehouse_delivery` checkpoint). Status: `import_jobs`, `quarantined_records` (reason codes), `audit_log` (`import.revision_conflict`). The demo seed and the importer share one event digest (`tl_platform.digest`), so importing the golden events over a seeded database reports no conflicts.

**DLQ redrive.** A message that is received 5 times without being acknowledged moves to `tl-import-dlq`. Inspect `import_jobs.error_class` for the job, fix the cause (credentials, CRM outage, code), then move the messages back (`redrive` receives each DLQ message, sends the same body to `tl-import`, then deletes it, and prints the count; LocalStack 3.8's `StartMessageMoveTask` fails after returning a handle, so it is not used):

```
docker compose -f infra/compose/compose.yaml run --rm worker uv run python -m tl_worker redrive
```

(On AWS the same call works without an endpoint.) Never build new job IDs for a redrive. `tl smoke-import` is the Compose-level check: it needs LocalStack and `crm_mock`, runs the real worker process against its own throwaway database and queues, enqueues an import for `t-south` and expects the checkpoint at the vendor cut (6) and six warehouse rows; it does not touch the demo data.

### Prioritize, watch delivery, script CRM faults, retry (C3)

Friday journey in the UI (policy `v4`; the v5 publication arrives in D1): set the clock to the Friday sync, then to 10:05, and sign in as `rep-north`.

```sh
curl -s -XPOST localhost:8080/_demo/clock -H 'content-type: application/json' -d '{"now":"2026-01-09T10:00:00Z","sync":true}'
curl -s -XPOST localhost:8080/_demo/clock -H 'content-type: application/json' -d '{"now":"2026-01-09T10:05:00Z"}'
```

Open territory `north-1`, provider 1042, click Preview (eligible), then Prioritize and Record prioritize. The app opens Delivery status: the CRM note shows Pending, then Synced with the CRM receipt (it polls every 3 seconds while pending). Defer is available for any provider, needs no preview and sends no CRM note. The same flow through the API: `POST /v1/providers/1042/decision-preview`, then `POST /v1/decisions` with an `Idempotency-Key` header (8-64 characters) and the body `{action, provider_id, territory_id, snapshot_ref, preview_ref}` (`preview_ref` from the preview; defer sends none); `GET /v1/decisions/{id}` shows `delivery` (`state`, `attempts`, `last_attempt_at`, `receipt_id`). Repeating the request with the same key and body returns the original decision (`Idempotent-Replayed: true`); the same key with a different body is `409 idempotency_key_reuse`; a changed policy, provider state or feed since the preview is `409 dependency_changed` with `details.changed`.

The dispatcher is the `dispatcher` Compose service (`python -m tl_worker dispatcher`; add `--scale dispatcher=2` for two, leases make that safe). It shares the demo clock with the API through the `democlock` volume (`DEMO_CLOCK_FILE`), so its pre-dispatch recheck evaluates at the demo time; leases and backoff use the wall clock. Logs: `docker compose -f infra/compose/compose.yaml logs -f dispatcher`.

Script a CRM fault before prioritizing, for example a 429 and then a lost answer after the note was stored (the control token is in `.env.example`):

```sh
docker compose -f infra/compose/compose.yaml run --rm toolbox sh -c '
  H="X-Control-Token: dev-crm-control-token"
  curl -s -XPUT http://crm_mock:8081/_faults -H "$H" -H "content-type: application/json" -d "{\"rules\":[
    {\"match\":{\"method\":\"PUT\",\"path\":\"/v1/notes/*\",\"nth\":[1]},\"action\":{\"type\":\"status\",\"status\":429,\"headers\":{\"Retry-After\":\"5\"}}},
    {\"match\":{\"method\":\"PUT\",\"path\":\"/v1/notes/*\",\"nth\":[1]},\"action\":{\"type\":\"timeout_after_commit\",\"hold_ms\":15000}}]}"
  curl -s http://crm_mock:8081/_fixtures/state -H "$H"   # notes: exactly one per decision'
```

The CRM client retries inside one attempt (429 honours Retry-After, a lost answer is retried with the same `external_ref`), so the note still lands once; the Delivery status screen shows the attempts. Backoff between attempts is 5 s doubling to 15 min, with at most 8 attempts, then the item is `failed` (`attempts_exhausted`). To see that, script a permanent `503` (`"status":503`, no `nth`), prioritize, and wait. An operator (`op-north`) retries a failed item with the Retry delivery button on Delivery status or `POST /v1/outbox/{outbox_id}/retry` (`outbox_id` is in the decision's `delivery`); clear the fault first (`curl -XDELETE http://crm_mock:8081/_faults -H "$H"`), then it returns to `pending` and the dispatcher delivers it.

A state change between commit and dispatch (for example a restriction applied to the provider) makes the dispatcher withhold the note: delivery is `deferred` with the reason, the decision is untouched. A CRM that ignores `external_ref` is the `CRM_NOTE_IDEMPOTENT=false` variant (with the mock started as `NOTE_MODE=non_idempotent`): a timeout after send leaves the item `unknown` and it is never resent blindly; settle it with `docker compose -f infra/compose/compose.yaml run --rm dispatcher uv run python -m tl_worker reconcile` (finds the note by decision id, then `synced`), adding `--resend` or `--abandon` when none was found.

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
tl smoke-import    # C2: enqueue-import against LocalStack + crm_mock + a worker process
```

- `verify-unit`: decision core, adapters, contracts. `verify-int`: PostgreSQL integration tests (RLS, API, golden cuts, demo clock sync, decision commit and races, outbox delivery with scripted CRM faults and two dispatchers); each session creates and drops a throwaway `tl_test_*` database as `tl_app` / `tl_worker`.
- `web-check`: tsc, Vitest, and a check that the generated client `web/src/api/schema.d.ts` matches the API.
- `verify-e2e`: runs on the host. It rebuilds `web`, resets the demo data, adds 60 providers (`tests/e2e/bulk_seed.py`), then runs the Playwright specs (the perf spec is skipped here) in the `playwright` service (image built from `infra/docker/playwright.Dockerfile` on Docker Hub's `node:22-bookworm`; no Microsoft registry needed). It resets the demo data, so do not run it while you depend on it. First run builds the image (about 7 minutes); reports are in `web/test-results/`. `ac05-perf` does the same with 10,000 providers, runs only `ac05-perf.spec.ts`, resets the demo data again afterwards and rewrites the small committed evidence file.

`scripts/tl.sh openapi` rewrites `services/api/openapi.json` (a test fails when it drifts). `tl migrate` runs Alembic on the Compose postgres (forward-only, safe to re-run).

## 5b. Analytics pipeline (C4)

The demo seed already builds the Monday snapshot through it: seed events go to `warehouse.events`, are exported as Parquet under `tenant=<id>/run=<run_id>/` of the object store (`OBJECT_STORE_ROOT`, default `/tmp/tl-object-store` inside the container), validated against the `m1` manifest, aggregated by DuckDB and independently by DataFusion, compared, staged and published (pointer generation 1). Run it by hand against the Compose database (needs `.env`, section 1, and a seeded or migrated database):

```
docker compose -f infra/compose/compose.yaml run --rm -e OBJECT_STORE_ROOT=/work/evidence/object-store toolbox   uv run python -m tl_pipelines run --tenant t-north --brand br-north   --as-of 2026-01-05T12:00:00Z --known-through 2026-01-05T12:00:00Z          # add --publish to go live
... python -m tl_pipelines publish  --tenant t-north --brand br-north --run-id <run_id>
... python -m tl_pipelines rollback --tenant t-north --brand br-north --territory north-1       --target-snapshot <snapshot_id> --expected-generation <current> --reason "why"
```

`run` stops at a validated staged snapshot unless `--publish`; evidence (EXPLAIN plans, row counts, `parity_report.json`) lands under `<run prefix>/_evidence/`. A parity mismatch or stale release exits non-zero, writes an `audit_log` row and leaves the pointer alone. It uses `WORKER_DATABASE_URL`, `WAREHOUSE_MODE` and `OBJECT_STORE_MODE` only: `WAREHOUSE_MODE=snowflake` unloads with `COPY INTO @$SNOWFLAKE_STAGE/tenant=<id>/run=<run_id>/events/` (stage created with a storage integration; `SNOWFLAKE_STORAGE_INTEGRATION`), `OBJECT_STORE_MODE=s3` reads the same prefix from the artifact bucket (both `UNRUN` live). Tests: `tl verify-pipeline` (also part of `verify-unit` / `verify-int`).

## 6. Troubleshooting

- `failed to copy`, `EOF` or `failed to resolve source metadata` during a build or pull: transient registry failure; run the same command again. Only Docker Hub is used.
- `port is already allocated` / `address already in use` on 8080 or 5432: stop the other process or container (`docker ps`), or run `tl demo-stop` for a previous TerritoryLens stack.
- `/readyz` never turns green: `docker compose -f infra/compose/compose.yaml logs migrate api`.
- Everything shows `FEED_STALE`: the clock is real time; set the clock with `"sync": true` (section 2) or run `tl demo-replay`.
- Playwright cannot reach `web`: another `docker compose down` removed it; rerun `tl verify-e2e` (it starts `web` itself).

## Switching to production

Environment only: no code change, no rebuild, same image. Copy `.env.production.example` to the deployment's environment (or `.env`), replace the placeholders, and supply secrets through the secret store. It selects `AUTH_MODE=oidc`, `SCORER_MODE=lambda`, `QUEUE_MODE=sqs`, `OBJECT_STORE_MODE=s3`, `WAREHOUSE_MODE=snowflake` and the real `CRM_BASE_URL`; leave `AWS_ENDPOINT_URL` unset. With `APP_ENV=production` startup refuses `AUTH_MODE=demo`, `DEMO_AUTH`, `DEMO_CONTROLS` and `SCORER_FAULT`. Cloud adapters are tested against moto and stubs; live AWS/Snowflake calls are `UNRUN` until credentials exist.

## Not yet available

Policy screens (D1), observability services (D gate) and the kind smoke test.
