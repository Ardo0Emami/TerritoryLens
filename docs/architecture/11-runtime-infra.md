# 11 · Runtime, infrastructure, CI and observability

## Purpose

Defines how TerritoryLens runs locally (Compose), on Kubernetes (kind and EKS), and on AWS (Terraform), how it is released, rolled back, observed and operated. One business implementation (`tl_decision`) runs everywhere; only adapters differ.

## Scope / non-goals

In scope: Compose, env/config, Make and PowerShell entry points, Kustomize, Terraform, release/rollback, feature flags, preview cache rules, telemetry, alert, runbook, CI. Non-goals: business rules (03, 06), pipeline internals (08), benchmark method (12). No service mesh, no autoscaling beyond HPA bounds, no multi-region.

## 1. Compose topology (`infra/compose/compose.yaml`)

All published ports bind `127.0.0.1` only (local-only demo exposure). No AWS, Snowflake or model keys required.

```mermaid
flowchart LR
  subgraph host[127.0.0.1]
    web[web :8080]
    api[api :8000]
    crm[crm_mock :8081]
    jaeger[jaeger UI :16686]
    prom[prometheus :9090]
    ls[localstack :4566]
    pg[(postgres :5432)]
  end
  migrate[migrate job: alembic upgrade head] --> pg
  seed[demo-seed job: fixture replay + snapshot publish] --> pg
  seed --> ls
  seed -. waits .-> migrate
  web --> api
  api --> pg
  api -->|local adapter: in-process tl_decision| api
  worker[worker: import, outbox dispatcher, simulation runner] --> pg
  worker --> ls
  worker --> crm
  ls -->|SQS import queue + DLQ, S3 bucket| ls
  api & worker & crm --> otel[otel-collector :4317/4318]
  otel --> jaeger
  otel --> prom
```

| Service | Image / build | Port (host) | Volume | Healthcheck |
| --- | --- | --- | --- | --- |
| `postgres` | `postgres:17` | 5432 | `pgdata` | `pg_isready -U tl_migrator` |
| `localstack` | `localstack/localstack` (pinned digest), `SERVICES=sqs,s3,kms` | 4566 | `lsdata` | `GET /_localstack/health` all `running` |
| `migrate` | `services/api` image | none | none | one-shot; `service_completed_successfully` |
| `demo-seed` | `services/worker` image, `python -m tl_worker.demo_seed` | none | none | one-shot, idempotent; runs only when `APP_ENV` in `demo,test` |
| `api` | `services/api` | 8000 | none | `GET /readyz` |
| `worker` | `services/worker` | none (metrics `:9100` internal) | none | `GET :9100/readyz` |
| `crm_mock` | `services/crm_mock` | 8081 | none | `GET /health` |
| `web` | static build served by nginx | 8080 | none | `GET /` 200 |
| `otel-collector` | `otel/opentelemetry-collector-contrib` pinned | 4317, 4318 | `infra/compose/otel.yaml` | `GET :13133` |
| `jaeger` | `jaegertracing/all-in-one` pinned | 16686 | none | `GET /` |
| `prometheus` | `prom/prometheus` pinned | 9090 | `infra/compose/prometheus.yml`, `alerts.yml` | `GET /-/ready` |

- `docker compose up` order: `postgres`, `localstack` healthy → `migrate` → `demo-seed` → `api`, `worker`, `crm_mock`, `web`.
- Queue/bucket creation is performed by `demo-seed` via boto3 with `AWS_ENDPOINT_URL=http://localstack:4566`, the same code path as AWS.
- Local scorer: `SCORER_MODE=local` calls `tl_decision` in-process through the Lambda request/response schema.
- Stop/restart: `make demo-stop` keeps volumes; `make demo-reset` runs `compose down -v` then `make demo` (the deliberate reset; requires `APP_ENV=demo|test`).
- Fixture replay: `make demo-replay` re-runs `demo-seed --replay golden` (golden scenario from `tests/fixtures/golden.yaml`) without dropping data.

## 2. Configuration and environment

Config is loaded once at startup by `tl_platform.config.Settings` (pydantic-settings); invalid combinations fail fast with exit code 2.

| Variable | Values / default | Notes |
| --- | --- | --- |
| `APP_ENV` | `demo` (Compose default), `test`, `production` | no default in K8s/AWS overlays; must be set |
| `DATABASE_URL` | `postgresql+psycopg://tl_app:…@postgres/tl` | worker uses `tl_worker`; migrations use `tl_migrator` via `MIGRATION_DATABASE_URL` |
| `DATABASE_PASSWORD_SECRET_ARN` / `*_FILE` | unset locally | production reads secrets from file mount or Secrets Manager reference only |
| `SCORER_MODE` | `local` \| `lambda` | `lambda` requires `SCORER_LAMBDA_ALIAS_ARN` (alias `live`) |
| `SCORER_TIMEOUT_MS` | `2000` | exceeded → `SCORER_TIMEOUT` |
| `PREVIEW_TTL_SECONDS`, `CURSOR_TTL_SECONDS` | `120`, `900` | registered in 00; test-only overrides |
| `QUEUE_URL`, `DLQ_URL`, `ARTIFACT_BUCKET`, `AWS_ENDPOINT_URL` | LocalStack locally; unset in AWS | |
| `CRM_BASE_URL`, `CRM_AUTH_SECRET_REF` | `http://crm_mock:8081` | |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector:4317` | unset disables export |
| `WEB_ORIGIN` | `http://127.0.0.1:8080` | CORS allow-list, no wildcard |
| `FLAG_DEFAULTS_JSON` | `{}` | flags default off; per-tenant values live in `feature_flags` |

Production hard-disables, enforced in code and not only by absent routes:

| Control | `demo` | `test` | `production` |
| --- | --- | --- | --- |
| Demo identities (`demo-rep`, `demo-operator` header/login shortcut) | on | on | router not mounted; `Settings` raises if `DEMO_AUTH` is set |
| Fault controls (`/_demo/faults`, CRM mock fault scripts) | on | on | router not mounted; `crm_mock` refuses to start |
| Reset (`/_demo/reset`, `make demo-reset`) | on | on | router not mounted; seed job exits 0 with "skipped" |
| Fixed secrets | allowed (documented dev values) | allowed | startup fails if any secret equals a known dev value |

Production identity is OIDC bearer tokens validated against `OIDC_ISSUER`/`OIDC_AUDIENCE`. AC-18 proof: `tests/e2e/test_env_gating.py` boots the app with `APP_ENV=production` and asserts 404 on demo/fault/reset routes, startup failure with demo secrets, and that demo tokens yield 401.

## 3. Make targets and PowerShell mirror

Each `make X` is a thin wrapper over `scripts/X.sh`; `scripts/X.ps1` implements the same steps (no WSL, Docker Desktop only). Make is not required on Windows.

| Make | PowerShell | Does |
| --- | --- | --- |
| `make demo` | `scripts/demo.ps1` | `compose up -d --build --wait`; runs migrate and demo-seed; prints URLs and demo logins |
| `make demo-stop` / `demo-replay` / `demo-reset` | `scripts/demo-*.ps1` | stop keep data / replay golden fixture / wipe volumes and restart |
| `make verify` | `scripts/verify.ps1` | ruff format+check, mypy (strict on `tl_decision`), `tsc --noEmit`, OpenAPI export + `git diff --exit-code web/src/api/schema.d.ts`, unit, PostgreSQL integration (Compose `postgres` or testcontainers-free fixture, see 12), parity, connector fault/race, isolation, Playwright+axe. Focused: `verify-unit`, `verify-int`, `verify-parity`, `verify-e2e` |
| `make smoke-k8s` | `scripts/smoke-k8s.ps1` | create or reuse kind cluster `tl-kind`, build and load images, `kubectl apply -k infra/k8s/overlays/kind`, run `migrate`, wait for rollout, `/readyz`, run `snapshot` and `audit` Jobs on the golden fixture, assert provider 1042 rank 3 through the API, write `evidence/smoke-k8s/` (implemented as `scripts/k8s_smoke.sh` inside the `tl-k8s` tools container; `smoke-k8s-down` deletes the cluster; `release-k8s` runs the api v1 to v2 to `rollout undo` check) |
| `make smoke-cloud` | `scripts/smoke_cloud.py` | requires `TL_CLOUD_OK=1`, valid AWS and Snowflake credentials and a tagged disposable environment; Terraform apply, image push, Lambda publish and alias, Snowflake unload, both engines parse S3 artifacts, cold/warm Lambda cohorts, CRM retry; writes redacted `evidence/smoke-cloud/` |
| `make benchmark` | `scripts/benchmark.ps1` | runs serving, batch, cost harness from 12; writes `evidence/benchmark/<run-id>/` |
| `make destroy-cloud` | `scripts/destroy_cloud.py` | tag-guarded teardown (section 5), requires `TL_DESTROY_APPROVED=<env-name>`; the residual sweep and cleanup receipt are not built yet |

Missing prerequisites make the target print `UNRUN: <reason>` and exit 3 (distinct from failure, exit 1).

## 4. Kubernetes (`infra/k8s/`)

```
base/            deployments, jobs, coordinator, services, configmap, networkpolicy, hpa
overlays/kind/   local images, LocalStack + CRM mock + Postgres in-cluster, 1 replica
overlays/aws/    ECR image digests, IRSA service accounts, external secrets refs, RDS endpoint
```

| Workload | Kind | Replicas | Requests / limits | Probes |
| --- | --- | --- | --- | --- |
| `api` | Deployment | 2 (HPA 2–6, CPU 70%) | 250m/256Mi, 1 CPU/512Mi | startup `/healthz`; readiness `/readyz` (DB, pointers, migration head); liveness `/healthz` |
| `worker` | Deployment | 2 (HPA 2–4 on queue depth, fixed in kind) | 250m/256Mi, 1 CPU/512Mi | readiness/liveness on `:9100` |
| `snapshot` | Job (`backoffLimit: 2`, `activeDeadlineSeconds: 3600`, `ttlSecondsAfterFinished: 86400`) | 1 | 1 CPU/2Gi, 2 CPU/4Gi | exit code; heartbeat to `import_jobs` |
| `audit` | Job (`backoffLimit: 1`, `activeDeadlineSeconds: 900`) | 1 | 250m/256Mi, 500m/512Mi | exit code |
| `coordinator` | Deployment | 1 | 100m/128Mi, 250m/256Mi | readiness `:9100` |

- Not built in D3 (deferred, with HPA and NetworkPolicy): the coordinator. Snapshot and audit Jobs are created `suspend: true` and started by an operator or the smoke script, with the golden cut as arguments; kind's CNI does not enforce NetworkPolicy. Workers have no `:9100` endpoint yet: their readiness probe is an exec that imports `tl_worker`. The `dispatcher` runs as its own Deployment, and the Jobs use the `tl-api` image (it carries `tl_pipelines` and the migrations). Design of the coordinator:
- The coordinator (package `tl_worker.coordinator`, entry `python -m tl_worker.coordinator`) creates snapshot and audit Jobs from `import_jobs` rows in `queued`, enforces at most one active snapshot Job per tenant and a global cap of 2 concurrent Jobs, marks `failed` on Job failure, and never writes snapshot pointers itself (the Job publishes via doc 08).
- Pods run non-root, read-only root FS, `allowPrivilegeEscalation: false`, seccomp `RuntimeDefault`; NetworkPolicy default deny with explicit egress to RDS/SQS/S3 endpoints and the CRM.
- `PodDisruptionBudget` `minAvailable: 1` for `api`. Rolling update `maxUnavailable: 0`, `maxSurge: 1`; rollback with `kubectl rollout undo` (section 6).
- Images referenced by digest in `overlays/aws`; tags are informational.

## 5. Terraform (`infra/terraform/`)

```
modules/{network,eks,ecr,rds,lambda_scorer,queues,artifact_bucket,iam_irsa,guard}/
envs/disposable/{main.tf,variables.tf,backend.tf}   # the only env defined
```

```mermaid
flowchart TB
  gha[GitHub Actions OIDC role, short-lived] --> ecr[(ECR api, worker repos immutable tags + scan)]
  gha --> tf[Terraform]
  subgraph vpc[VPC private subnets]
    subgraph eks[EKS]
      api[api Deployment SA tl-api IRSA]
      worker[worker Deployment SA tl-worker IRSA]
      jobs[snapshot and audit Jobs SA tl-batch IRSA]
    end
    rds[(RDS PostgreSQL 17, KMS, no public access)]
  end
  api -->|lambda:InvokeFunction live alias only| lam[Lambda scorer + alias live, no VPC, no env secrets]
  worker --> sqs[SQS import queue] --> dlq[SQS DLQ]
  worker --> crm[CRM external]
  jobs --> s3[(S3 artifacts: SSE-KMS, versioning, block public, prefix tenant/)]
  api & worker & jobs --> rds
  jobs --> sf[Snowflake unload to S3 via storage integration]
  lam --> cw[CloudWatch logs and EMF metrics]
```

Least privilege (IRSA, one role per service account, no wildcards on resources):

| Role | Allowed |
| --- | --- |
| `tl-api` | `lambda:InvokeFunction` on the `live` alias ARN only; `secretsmanager:GetSecretValue` on its DB secret; KMS decrypt for that secret |
| `tl-worker` | `sqs:ReceiveMessage/DeleteMessage/SendMessage/GetQueueAttributes` on import queue and DLQ; `s3:GetObject/PutObject` on `staging/*` (the importer's staging prefix, Q9); its DB secret |
| `tl-batch` | `s3:GetObject/PutObject` on `tenant=*` (run prefixes, doc 08) and `staging/*` (no `DeleteObject`, no `s3:*`); `kms:Decrypt/GenerateDataKey` on the bucket key; its DB secret |
| CI deploy | OIDC trust limited to `repo:<owner>/TerritoryLens:ref:refs/heads/main` and environment `disposable`; `ecr:Push` to named repos, `lambda:UpdateFunctionCode/PublishVersion/UpdateAlias` on the scorer; Terraform state bucket access; no IAM admin outside a permissions boundary |

- S3: SSE-KMS with a CMK, bucket versioning on, bucket policy denies non-TLS and requests not using KMS, block-public-access all four.
- SQS: DLQ via redrive policy `maxReceiveCount = 5`, SSE-KMS, DLQ retention 14 days.
- Lambda: Python 3.12, artifact zip in S3 with `source_code_hash`, `publish = true`, alias `live` pointing at a numeric version, reserved concurrency 20, timeout 3 s, memory 512 MB, no DB/VPC/network egress required.
- RDS: single-AZ in disposable env, encrypted, `deletion_protection = false` only in `disposable`, `tl_migrator`/`tl_app`/`tl_worker` roles created by migration `0001`.
- EKS: managed node group min 2 / max 3, `t3.medium`, private endpoint plus restricted public CIDR variable.

**Disposable guard** (`modules/guard`): every resource carries (provider `default_tags`) `tl:disposable=true`, `tl:env=<name>`, `tl:owner=<var>`, `tl:expiry=<YYYY-MM-DD var>`, `Project=TerritoryLens`, `Environment=disposable`. `scripts/destroy_cloud.py` refuses unless `TL_DESTROY_APPROVED` equals the env name and every resource tagged `tl:env=<name>` (at least one) also has `tl:disposable=true`. After `terraform destroy` it verifies, by tag query and by name: no ECR repos, S3 buckets with all versions and delete markers purged, no log groups, no EKS/ENIs/NAT/EIPs/load balancers, no RDS snapshots, Lambda versions removed; and lists Snowflake objects created by the smoke (`TL_SMOKE_*` prefix) and drops them. Output: `evidence/cleanup/<ts>.json`.

## 6. Release and rollback

| Unit | Release | Rollback | Evidence |
| --- | --- | --- | --- |
| API / worker image | build → push by digest → `kubectl set image` (overlay digest bump) | `kubectl rollout undo deployment/api` | `evidence/release/<id>/api.json` (digest, rollout status, health) |
| Scorer Lambda | publish version N+1, smoke by version, then move alias `live` | `aws lambda update-alias --function-version N` (seconds, no API redeploy) | alias before/after receipt, invoke receipts |
| Snapshot | publish new generation (doc 08) | explicit rollback restores prior ranking and increments `generation` (never decrements) | pointer history from `snapshot_pointer` |

Compatibility rules (enforced by `tests/e2e/test_release_compat.py`, which runs API(N) against scorer(N-1) and API(N-1) against scorer(N)):
1. Scorer request carries `schema_version`; response echoes it. Scorer N accepts `schema_version` N and N-1 (while N=1, version 0 is the reserved N-1 slot with the same shape); API N accepts responses N and N-1.
2. Changes to request/response are additive only within a major; new fields optional with defaults; removal requires two releases.
3. Database migrations are expand/contract: release N may only add nullable columns/tables/indexes; destructive changes ship in N+1 after API N-1 is gone. API N must run against schema N and N-1 (`migration head` check in readiness permits `head` or `head-1`).
4. `decision_version`, `feature_version`, `policy_version` on stored records are never rewritten; an old API must tolerate unknown newer versions by returning `SCORER_UNAVAILABLE` rather than guessing.
5. Rolling back the Lambda alias must not require a snapshot or API change; the API sends `decision_version` and the scorer returns a typed `unsupported_version` error handled as `SCORER_UNAVAILABLE`.

## 7. Feature flags and preview cache

`feature_flags(tenant_id, flag, value, model_version, model_digest, updated_by, updated_at, evidence_ref)` (doc 02); flags and values per 00: `preview_cache` (off|on), `challenger` (off|shadow), `briefing` (off|on). Missing row = off. Production baseline: all off. Only `operator` may change a flag (audited in `audit_log`). Enabling `preview_cache` requires `evidence_ref` pointing to a benchmark run (12) showing cache-on vs cache-off p95 and zero decision-parity differences; the API refuses to enable without it.

Preview cache (in-process LRU per API pod, max 10,000 entries; no shared store):

```
key = sha256(
  "pc1", tenant_id, brand_id, provider_id,
  model_version, policy_version, decision_version, feature_version,
  snapshot_generation, input_hash,            # hash of provider_state version + known_cut-visible touches
  utc_bucket                                  # floor(eval_time to 60 s)
)
ttl = min(60 s, seconds_to_feed_staleness_boundary, seconds_to_next_rule_boundary)
```

- `seconds_to_next_rule_boundary` is the soonest cooldown expiry or window edge affecting this provider; if it is ≤ 0, bypass the cache.
- Every hit re-runs authorization (membership, territory assignment, RLS-scoped provider fetch). Commit never trusts the cache: it re-validates versions, `known_cut`, and the preview fingerprint against live state (doc 06).
- Flag off, or any key component missing → no cache read or write. Metrics `tl_preview_cache_total{result=hit|miss|bypass}`.

## 8. Observability

Structured JSON log fields (every line): `ts`, `level`, `service`, `env`, `msg`, `trace_id`, `span_id`, `request_id`, `tenant_hash` (HMAC-SHA256 of `tenant_id`, truncated to 8 hex), `route`, `status`, `duration_ms`, `decision_version`, `policy_version`, `model_version`, `reason_code`, `error_class`. Never logged: provider IDs, patient identifiers, note bodies, tokens. A log scrubber test (`tests/e2e/test_log_redaction.py`) seeds provider 1042 and asserts the string does not appear in logs or metric labels. Operational drill-down uses `decision_id` (opaque UUID) and `outbox_id`, which appear in logs but never as metric labels.

Trace propagation: W3C `traceparent`. API span → Lambda invocation (traceparent in the request payload `meta.traceparent`; handler creates a child span, or emits it as EMF/log correlation in the cloud) → `outbox` row stores `traceparent` at commit → worker dispatcher span (link, not parent, because delay is unbounded) → SQS message attribute `traceparent` → connector span → CRM request header `traceparent` (crm_mock records it on the stored note). Batch Jobs start a root span and record `trace_id` in `import_jobs`.

```mermaid
sequenceDiagram
  participant U as Web
  participant A as API
  participant L as Lambda scorer
  participant P as PostgreSQL outbox
  participant W as Worker
  participant Q as SQS
  participant C as CRM
  U->>A: request (traceparent)
  A->>L: invoke (meta.traceparent)
  L-->>A: score
  A->>P: commit decision + outbox (traceparent stored)
  W->>P: lease outbox row
  W->>C: POST note (traceparent, Idempotency-Key)
  W->>Q: import jobs carry traceparent attr
```

Metrics (OTel → Prometheus; label sets fixed and bounded):

| Metric | Type | Labels (allowed values) |
| --- | --- | --- |
| `tl_http_request_duration_seconds` | histogram | `route` (templated), `method`, `status_class` |
| `tl_scorer_duration_seconds` | histogram | `mode` (local\|lambda), `cohort` (cold\|warm) |
| `tl_scorer_cold_starts_total` | counter | none |
| `tl_scorer_timeouts_total` | counter | `mode` |
| `tl_decision_outcomes_total` | counter | `status` (ReadinessStatus), `reason` (ReasonCode or `none`) |
| `tl_sync_freshness_lag_seconds` | gauge | `source` (crm_import\|warehouse) |
| `tl_outbox_oldest_age_seconds` | gauge | `op` (crm_note\|warehouse_upsert) |
| `tl_outbox_deliveries_total` | counter | `op`, `state` (delivery states) |
| `tl_dlq_messages` | gauge | `queue` (import) |
| `tl_parity_failures_total` | counter | `check` (count\|latest_touch\|schema\|manifest) |
| `tl_preview_cache_total` | counter | `result` |
| `tl_snapshot_generation` | gauge | none |

No `tenant`, `provider`, `user` or ID labels anywhere. Per-tenant views come from SQL, not metrics.

Alert (the one configured, `infra/compose/alerts.yml`, also `PrometheusRule` in k8s): `OutboxStuck` fires when `max(tl_outbox_oldest_age_seconds) > 900` for 5 m, severity `page`, annotation links runbook section "Retry exhaustion". Demo trigger: `make demo-fault OUTBOX=stuck` (demo/test only) pauses the CRM and the alert shows firing in Prometheus within about 6 minutes (test uses a 10 s `for` override via `ALERT_FOR_OVERRIDE`).

Health and degraded modes:
- `/healthz`: process up. `/readyz`: DB reachable, migration head compatible, `snapshot_pointer` present; returns 200 with `degraded` list, 503 only when serving is impossible.
- `GET /health/status` (authenticated `operator`) returns typed degraded modes: `scorer_unavailable` (preview returns `score_unavailable`/`SCORER_UNAVAILABLE`, prioritize disabled), `feed_stale` (`FEED_STALE`), `crm_unavailable` (outbox backlog growing, commits still succeed), `dlq_nonempty`, `parity_blocked` (publication held, prior pointer kept). The web UI renders this banner from the same payload.

## 9. Runbook outline (`docs/runbook.md`)

Each entry: symptom → detect (query/metric/UI) → diagnose → recover → verify → record.

| Incident | Detect | Diagnose | Recover |
| --- | --- | --- | --- |
| Stale feed | `FEED_STALE` outcomes rise; `tl_sync_freshness_lag_seconds` high | `feed_checkpoints` age, last `import_jobs` state, DLQ | rerun import job; DLQ redrive (`make replay-dlq`, `operator` only, audited); results stay `blocked` until cut advances |
| Lambda outage | `SCORER_UNAVAILABLE/TIMEOUT` outcomes; `tl_scorer_timeouts_total` | CloudWatch errors, alias target, recent alias change | move alias to previous version; or `SCORER_MODE=local` break-glass is not permitted in production; verify with a preview |
| Parity mismatch | `tl_parity_failures_total`, `parity_blocked` | parity report in `snapshots` staging row, manifest hash | fix export or engine, rerun; pointer unchanged until parity passes; never force-publish |
| Retry exhaustion | `OutboxStuck` alert, deliveries `failed`/`unknown` | `delivery_attempts`, CRM idempotency support, lease expiry | authorized replay with the same idempotency reference; for `unknown` run reconciliation read first (doc 07); no blind retry |

Authorized replay test: `tests/e2e/test_replay_authz.py` (operator can replay, rep cannot, cross-tenant 404).

## 10. CI pipeline (`.github/workflows/ci.yml`)

All actions pinned by SHA; `permissions: contents: read`; cloud jobs use OIDC and environment `disposable` with manual approval and are not triggered by forks.

```mermaid
flowchart LR
  pr[push / PR] --> lint[lint, format, types]
  pr --> oa[OpenAPI export + generated types drift]
  lint --> unit[unit + hypothesis]
  oa --> unit
  unit --> int[PostgreSQL 17 service: migrations empty-to-head and N-1 to N, integration, RLS, races]
  int --> par[two-engine parity + connector fault]
  par --> e2e[Compose + Playwright + axe]
  pr --> build[container builds, scan, SBOM]
  build --> man[kustomize build + kubeconform + terraform fmt/validate]
  e2e --> kind[kind smoke: API + snapshot/audit Jobs + release/rollback]
  man --> kind
  kind --> ok[required checks green]
  ok -. manual approval .-> cloud[smoke-cloud, disposable env]
```

## Failure modes

- Compose start with port conflict: `make demo` preflight checks ports and fails with the conflicting port.
- Seed job re-run: idempotent via fixed fixture UUIDs; `--replay` is safe.
- Migration not at head: API readiness 503; worker refuses to start.
- Terraform partial apply: re-run; `destroy-cloud` works from state and by tag sweep.
- Lambda alias moved to incompatible version: caught by smoke-by-version before alias move; runtime typed error path otherwise.
- Telemetry backend down: export drops, requests unaffected (batch processor with bounded queue).

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-18 | `tests/e2e/test_local_workflow.py` (clean `make demo`, reset, replay, no keys), `tests/e2e/test_env_gating.py` (production disables demo identities, faults, reset) |
| AC-19 | `.github/workflows/ci.yml` run; `scripts/smoke-k8s.*` evidence; `tests/e2e/test_release_compat.py` (release, rollback, API/scorer N/N-1) |
| AC-20 | `tests/e2e/test_trace_correlation.py` (normal + degraded flow, redacted trace export), `tests/e2e/test_alert_outbox_stuck.py`, `tests/e2e/test_replay_authz.py` |
| AC-21 | `make smoke-cloud` receipts in `evidence/smoke-cloud/` and `evidence/cleanup/`; status `UNRUN` with the precise missing step when `TL_CLOUD_OK` is unset |

## Open questions

1. Snowflake unload auth: storage integration (assumed) vs. access keys; confirm owner account supports it.
2. Alert delivery target in cloud (SNS vs. none): only rule evaluation is in scope until the owner decides.
