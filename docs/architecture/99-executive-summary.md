# 99 · Executive summary

## What it is

TerritoryLens is a planner for life-sciences field teams. Field reps see a ranked list of healthcare providers to contact in their territory, with a plain reason when one is blocked (for example, contacted too recently). Brand operators compare and publish the rules ("policy") that drive the ranking. All data is synthetic, and the system never sends outreach to anyone and never gives clinical advice: its only outward write is an informational note to a CRM, and in the demo that CRM is a mock.

## Architecture at a glance

```mermaid
flowchart LR
  U[Reps and operators] --> WEB[Web app]
  WEB --> API[API]
  API --> SC[Scoring<br/>tl_decision]
  API <--> PG[(PostgreSQL<br/>row-level security)]
  API -->|decision + outbox row, one transaction| PG
  PG --> OB[Outbox dispatcher]
  OB -->|idempotent note| CRM[CRM]
  CRM -->|events| IMP[Import worker]
  IMP --> PG
  WH[(Warehouse)] --> PQ[Parquet export]
  PQ --> DK[DuckDB engine]
  PQ --> DF[DataFusion engine]
  DK --> PAR{Parity check}
  DF --> PAR
  PAR --> SNAP[Published snapshot]
  SNAP --> PG
```

The top half is the live request path. The bottom half is the batch path that builds the ranked snapshots the API serves. The two are kept apart (doc 01).

## Key decisions

1. **Historical vs live serving.** The list is served from an immutable published snapshot; the live path only previews and commits a single decision against it. Reason: the list stays fast and reproducible, and only the one provider being decided needs fresh evaluation (docs 01, 06, 08).
2. **Fixed-point scoring.** Features and weights are integer basis points; the score is `round_half_up(sum(w x f) / 1,000,000)` using integers only, in a pure library with no I/O and no clock. Reason: the same inputs give the same score on every engine and every re-run, with no float drift (doc 03).
3. **Tenant isolation by row-level security.** Every tenant table leads with `tenant_id` and has an RLS policy; app roles are non-owner and cannot bypass it; the tenant is set per transaction. Reason: isolation is enforced by the database, not by every query remembering a filter (doc 02).
4. **Transactional outbox and idempotent CRM.** The decision, its audit entry and the CRM note are written in one transaction; a separate worker delivers the note with leases, retries and a stable external reference. Reason: no network call inside a transaction, no lost or duplicated notes (docs 06, 07).
5. **Two-engine verification.** DuckDB builds features and ranks; DataFusion independently audits counts and latest touches; the snapshot is published only if they agree, via a compare-and-swap pointer with rollback. Reason: one engine's bug cannot silently reach users (doc 08).
6. **Environment-only switching.** Every external dependency (identity, scorer, queue, object store, warehouse, CRM, briefing) has a local implementation in the same image, chosen from `.env`. Moving to AWS/Snowflake changes configuration only, with no code change and no rebuild (doc 00, doc 11).
7. **Shadow ML and read-only briefing.** A learned challenger model runs beside the baseline and is only compared, never used to rank. The optional briefing summarises a decision from stored evidence, cannot change anything, and falls back to a deterministic summary. Reason: learn about a model safely without letting it affect decisions (doc 10).
8. **Demo controls cannot reach production.** Demo identity, fault injection, clock and reset exist only when `APP_ENV` is `demo` or `test`; routes are not mounted in production and startup aborts if any is on. Reason: test conveniences are not an attack surface (docs 04, 11).

## Golden demo scenario

All times UTC, policy `v4` (48-hour cooldown) unless stated.

- **Rank 3.** At the snapshot of Mon 2026-01-05 12:00Z, provider 1042 ranks third; a second provider with the same score and a higher ID ranks right after it.
- **Score 73.** Features 8000, 5000 and 10000 bp with weights 5000, 3500 and 1500 give 72,500,000, i.e. 72.5, rounded half up to 73.
- **Late touch blocks until Thu.** A digital touch on Tue 10:00Z becomes known at 10:10Z. It is invisible at 10:05 and the provider is `blocked` at 10:15, until Thu 2026-01-08 10:00Z.
- **Policy v4 to v5.** Operator publishes `v5` (72-hour cooldown). At Thu 11:00 the provider is eligible under `v4` but still blocked under `v5` until Fri 10:00Z, and the simulation shows the difference.
- **CRM retry, one note.** The CRM mock fails or delays the first delivery; the outbox retries and the CRM ends up with exactly one note for the decision.

## Delivery approach

Work is split into five gates, each closed only when its tests pass:

- **A, decision core:** pure scoring, readiness and ranking library proven on the golden fixture.
- **B, local product:** schema with RLS, API, web UI and `make demo`.
- **C, data and decisions:** CRM mock, import worker, commit with outbox, analytics pipeline.
- **D, controls and runtime:** policy simulation and publish, tenant-isolation suite, Lambda/Kubernetes/Terraform, observability and CI.
- **E, evidence and release:** shadow challenger, briefing, benchmarks, acceptance report.

There are 23 acceptance criteria (AC-01 to AC-23). Each is reported as `PASS`, `FAIL` or `UNRUN`, with the command and evidence path, in `docs/implementation-status.md`. Nothing is marked `PASS` without a run, and a commit follows only after its tests pass.

## Risks and what is unverified

- **No cloud yet.** AWS and Snowflake adapters (Lambda scorer, SQS, S3, Snowflake warehouse, OIDC, RDS) are implemented and contract-tested against the same port tests as the local ones, but live calls stay `UNRUN` until credentials exist. Local mocks (LocalStack, PostgreSQL warehouse, mock CRM) may differ from the real services in latency, limits and error behaviour.
- **Cloud-dependent evidence.** Serving and batch benchmarks, cost figures, Lambda/batch parity on real Lambda, and Terraform apply are `UNRUN` in the cloud.
- **Real CRM behaviour.** Idempotency and retry are proven only against the mock's fault scripts, not a real CRM's rate limits or semantics.
- **Briefing provider.** The `anthropic` provider path is untested live; the deterministic fallback is the tested path.
- **Process.** Many parallel work packages raise integration risk; gates are the control. No cloud provisioning, live credentials or publication happen without explicit authorization.

## Documents

- [00 Index and conventions](00-index-and-conventions.md)
- [01 System context and containers](01-system-context.md)
- [02 Data model, tenancy and time semantics](02-data-model.md)
- [03 Decision core and golden scenario](03-decision-core.md)
- [04 HTTP API contracts](04-api-contracts.md)
- [05 Web UI](05-web-ui.md)
- [06 Decisions, concurrency and outbox delivery](06-decisions-outbox.md)
- [07 Ingestion, queue and CRM integration](07-ingestion-crm.md)
- [08 Analytics pipeline and snapshot publication](08-analytics-pipeline.md)
- [09 Policy simulation and publication](09-policy-simulation.md)
- [10 Model challenger and read-only briefing](10-ml-briefing.md)
- [11 Runtime, infrastructure, CI and observability](11-runtime-infra.md)
- [12 Testing strategy, acceptance matrix and gates](12-testing-acceptance.md)
- [13 Architecture decision records](13-adrs.md)
