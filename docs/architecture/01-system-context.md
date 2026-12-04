# 01 · System context and containers

## Purpose

Defines who uses TerritoryLens, where trust boundaries sit, which containers exist, how local and cloud differ only through adapters, and how the request path is kept apart from the batch path. It also fixes the tenant/brand/territory model and the synthetic data policy.

## Scope / non-goals

In scope: actors, boundaries, containers, ports/adapters, path separation, tenancy model, data policy. Not in scope: table DDL and time semantics (02), scoring rules (03), HTTP shapes (04), queue and CRM protocols (07), pipeline internals (08), infra manifests (11).

## 1. Actors and trust boundaries

| Actor | Identity | Allowed | Boundary |
| --- | --- | --- | --- |
| Field rep (`rep`) | OIDC user, resolved to `memberships` server-side | Browse assigned territories, inspect evidence, preview, prioritize/defer, see delivery status | Browser to API |
| Brand operator (`operator`) | OIDC user | Read assigned brand and territories, compare/publish policy, inspect simulation and release records. Rep actions need an additional `rep` membership | Browser to API |
| `svc_import` | Service identity | Import scoped source data via connector worker | Worker to CRM mock/CRM, to PostgreSQL as `tl_worker` |
| `svc_snapshot` | Service identity | Run and audit snapshots, write snapshot publication | Pipelines to S3/Snowflake, to PostgreSQL as `tl_worker` |
| `svc_delivery` | Service identity | Deliver scoped informational CRM notes | Outbox dispatcher to CRM |

Boundaries (each crossing authenticates and is logged with `tenant_id` and trace ID):

1. **Internet/browser to API.** OIDC token verified (signature, issuer, audience, expiry) in production. Local demo identity exists only with explicit config and the API refuses to start in production mode with it enabled. Browser demo accounts are fictional.
2. **API to PostgreSQL.** Role `tl_app`, non-owner, `NOBYPASSRLS`; tenant set per transaction (doc 02 section 6). The RLS setting guards against missed predicates; a compromised service credential needs a separate isolation decision and is outside this design.
3. **API to scorer.** Cloud: permitted versioned Lambda alias `live`, no DB or network in the handler. Local: in-process `tl_decision`. Same request/response schema.
4. **Worker to external CRM.** Network I/O only outside DB transactions.
5. **Batch plane to object store/warehouse.** Tenant-scoped prefixes and tenant-restricted jobs; the API role has no credentials for S3, Snowflake or Parquet.
6. **Migrator.** `tl_migrator` owns the schema; used by migration jobs only, never by a running service.

The product sends no outreach and recommends no clinical treatment. CRM writes are informational notes only.

## 2. Context diagram

```mermaid
C4Context
  title TerritoryLens - system context
  Person(rep, "Field rep", "Previews, prioritizes or defers planning items")
  Person(op, "Brand operator", "Compares and publishes policy")
  System(tl, "TerritoryLens", "Territory planning, readiness and ranked snapshots")
  System_Ext(oidc, "OIDC provider", "Token issuer")
  System_Ext(crm, "CRM (synthetic HTTP CRM in demo)", "Source events; receives informational notes")
  System_Ext(wh, "Snowflake", "Normalized event history")
  System_Ext(aws, "AWS", "S3, SQS/DLQ, Lambda, RDS")
  Rel(rep, tl, "HTTPS")
  Rel(op, tl, "HTTPS")
  Rel(tl, oidc, "Verify tokens")
  Rel(tl, crm, "Cursor-paged import; note delivery")
  Rel(tl, wh, "Batch export and upsert only")
  Rel(tl, aws, "Queue, objects, scoring")
```

## 3. Container diagram

```mermaid
flowchart LR
  subgraph Browser
    web["web (React 19 + TS)"]
  end
  subgraph Request path
    api["api (FastAPI, tl_api)"]
    scorer["scoring: Lambda alias live (cloud)\nlocal adapter = in-process tl_decision"]
  end
  subgraph Operational store
    pg[("PostgreSQL 17\nRLS, tl_app / tl_worker")]
  end
  subgraph Worker plane
    worker["worker (tl_worker)\nimport, outbox dispatcher, simulation runner"]
    crm["crm_mock (tl_crm_mock)\nor real CRM"]
    sqs[["SQS import queue + DLQ"]]
  end
  subgraph Batch path
    pipes["pipelines (tl_pipelines)\nexport, DuckDB features/ranks,\nDataFusion verify, publish"]
    s3[("S3: Parquet + manifest")]
    sf[("Snowflake\n(local: PG warehouse schema + local Parquet)")]
  end
  web -->|REST, generated client| api
  api --> pg
  api -->|ScoreRequest| scorer
  worker --> pg
  worker <--> sqs
  worker <-->|auth, cursor paging, faults| crm
  worker -->|warehouse_upsert| sf
  pipes --> sf
  pipes --> s3
  pipes -->|publish snapshot, flip snapshot_pointer| pg
```

`tl_decision` is a library linked into api, worker (simulation runner), pipelines (batch ranking) and scoring_lambda; it is not a container.

## 4. Ports and adapters

One implementation of business behavior; infrastructure differs only behind these ports (defined in `tl_api.ports` and `tl_worker.ports`, shared types in `tl_pipelines.ports` for batch ports).

| Port (interface) | Local impl | Cloud impl |
| --- | --- | --- |
| `IdentityVerifier` | `DemoIdentityVerifier` (explicit config, refused in production mode) | `OidcIdentityVerifier` (JWKS, issuer, audience, expiry) |
| `ScoringPort` | `InProcessScoringAdapter` calls `tl_decision` | `LambdaScoringAdapter` invokes alias `live` via boto3 |
| `QueuePort` | boto3 SQS against LocalStack | boto3 SQS on AWS, DLQ via redrive policy |
| `ObjectStorePort` | boto3 S3 against LocalStack | boto3 S3 on AWS |
| `WarehousePort` | PostgreSQL `warehouse` schema + local Parquet writer | `snowflake-connector-python` |
| `CrmClientPort` | `crm_mock` over HTTP (same client code) | Authorized disposable CRM endpoint over HTTP |
| `Clock` | Injected; fixed in tests | System UTC; never read inside `tl_decision` |
| `Telemetry` | OTel to Collector, Jaeger, Prometheus | OTel to AWS-side collector |

Rules: adapters are selected by config at process start, never by branching in business code. Both implementations of a port must pass the same contract test (doc 12). The Lambda handler and local adapter share the `ScoreRequest`/`ScoreResponse` schema, versioned by `schema_version`.

## 5. Request path vs batch path

| | Request path | Batch path |
| --- | --- | --- |
| Components | web, api, scorer, PostgreSQL | pipelines, worker (import, simulation), S3, Snowflake |
| Reads | `snapshot_rows` via `snapshot_pointer`, `provider_state`, `policy_pointer`, `decisions`, `outbox` | Snowflake history, Parquet by manifest |
| Writes | `decisions`, `audit_log`, `outbox` in one transaction | `event_revisions`, `provider_state`, `snapshots`, `snapshot_rows`, pointer flip |
| Latency bound | Interactive; scorer timeout yields `SCORER_TIMEOUT` and `score_unavailable` | Scheduled / job based |
| Credentials | `tl_app` only | `tl_worker`, S3 prefix per tenant, Snowflake role per tenant |

Invariant: requests never contact Snowflake and never scan Parquet. The only bridge is publication: a verified, immutable snapshot is written to PostgreSQL and `snapshot_pointer` advances by `generation`. A request that needs data not in PostgreSQL returns an explicit missing/stale state (`FEED_STALE`, `FEED_INCOMPLETE`, `score_unavailable`), it does not fall back to the batch plane. This is enforced by network policy and credentials (api has neither) and by an import-lint test that `tl_api` imports no warehouse, DuckDB, DataFusion or PyArrow module.

## 6. Tenant, brand and territory model

- `tenants` are the isolation unit. Every tenant-owned row carries `tenant_id` and every PK/unique key leads with it.
- A tenant has brands; a brand has territories. Demo: `t-north` and `t-south`, one brand each, two territories each, at least one `rep` and one `operator` each.
- `principals` are verified identities (global, not tenant-owned). `memberships` bind principal, tenant, role and brand. `territory_assignments` bind a membership to allowed territories. Scope is resolved server-side from these tables on each request; no scope is read from the token or URL.
- `providers` are keyed `(tenant_id, provider_id)`; the same `provider_id` (e.g. 1042) exists in both tenants and refers to unrelated synthetic providers. `provider_territories` maps providers to territories (many-to-many per tenant).
- A principal with memberships in several tenants sends the active tenant explicitly; the API checks it against `memberships` and sets it as the transaction tenant. A revoked membership takes effect on the next request.

## 7. Synthetic data policy

- All providers, reps, operators, activity, CRM records and events are fictitious. No real provider, patient, employer or customer data enters the repo, fixtures, logs or cloud demo.
- Two datasets: a small human-readable `tests/fixtures/golden.yaml` and a seeded scale generator (seed is recorded in the snapshot manifest).
- Generated names are drawn from a fixed non-realistic word list and IDs are integers; no free-text fields that could hold personal data are accepted from the CRM mock.
- Browser demo accounts exist only in explicit local demo mode.
- Cloud resources are created only in an authorized disposable environment and tagged for teardown.
- Statements about ODAIA in the README use public information only and are attributed.

## Failure modes

| Failure | Behavior |
| --- | --- |
| Scorer unreachable or timeout | Preview returns `score_unavailable` with `SCORER_UNAVAILABLE` or `SCORER_TIMEOUT`; no decision can be committed from it |
| Snowflake/S3 outage | Request path unaffected; batch jobs fail to `failed`, `snapshot_pointer` unchanged |
| Queue unavailable | Imports stay `queued`; poison messages go to DLQ and are visible via `import_jobs` |
| CRM down | Outbox rows stay `pending`/`failed`; decisions already committed are unaffected |
| Demo identity enabled in production mode | API refuses to start |
| Adapter drift between local and cloud | Caught by shared port contract tests |

## Acceptance mapping

| AC | Satisfied by | Proof |
| --- | --- | --- |
| AC-07 (tenancy model, overlapping IDs) | Section 6 and the demo tenants; credential separation in section 1 | Isolation suite in 02/12 using `t-north`/`t-south` with provider 1042 in both; analytics input denial test using tenant-scoped S3 prefix credentials |
| AC-03 (replay) | Section 5: batch and request paths call the same `tl_decision` with explicit `eval_time` and `known_cut` | Golden replay test (03) run through `InProcessScoringAdapter` and `LambdaScoringAdapter` contract test |

## Open questions

1. Snowflake isolation granularity for cloud: one role per tenant versus one database per tenant. Default assumed: one role per tenant on shared tables with row access policy; decide in 11.
2. Whether a principal may hold memberships in more than one tenant in the demo. Default assumed: allowed by the model, not seeded.
