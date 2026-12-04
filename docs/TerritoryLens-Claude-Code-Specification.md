# TerritoryLens project specification

TerritoryLens is an original, synthetic territory planner for life-sciences field operations. A field rep can see the weekly ranking for an assigned territory, inspect a provider’s evidence, refresh the current recommendation, and record a decision. A brand operator can compare a policy change against a fixed population and publish it. The system reconstructs what it knew at decision time and delivers eligible informational notes to a synthetic CRM.

## 0. Start the complete build with Claude Code

Save this file as `TerritoryLens-Claude-Code-Specification.md` in the root of a dedicated local checkout. This file is the implementation specification. The developer will build, test and run the software from the checkout. No other blueprint is required.

In PowerShell, open the directory containing this file. If Claude Code is missing, run `winget install Anthropic.ClaudeCode`, then open a new terminal. Sign into Claude Code when prompted. A clean folder needs a Git baseline. Run the three Git lines below in a fresh folder, or commit this specification on a dedicated branch in an existing repository. Check that Docker is running before end-to-end verification. The build may install local dependencies as needed.

```powershell
git init -b main
git add -- TerritoryLens-Claude-Code-Specification.md
git commit -m "Add TerritoryLens project specification"
claude --model sonnet --permission-mode acceptEdits "Use TerritoryLens-Claude-Code-Specification.md. Start with sections 0 and 13. Read the requirements for each active gate as you reach it. Build and verify the complete project locally without pausing for milestone approval. Leave a tested repository and exact evidence."
```

Claude Code can make edits in this mode and may still request permission for shell commands. On macOS, Linux or WSL use the same launch command after installing Claude Code for that environment. [Claude Code quickstart](https://code.claude.com/docs/en/quickstart) · [CLI reference](https://code.claude.com/docs/en/cli-reference)

### Execution instructions for Claude Code

1. Inspect the repository and toolchain. Use existing compatible conventions. Implement in the order in §13, keep working through failures, and continue to the next independent gate if an environment dependency blocks one check. Complete the real adapters, deployment configuration and command entry points even if credentials are unavailable. Ask for input only when a consequential decision or missing permission prevents further useful work. Use local services and deterministic adapters by default. Cloud provisioning, use of live credentials and GitHub publication require explicit authorization.
2. Maintain `docs/implementation-status.md` as a compact handoff, preferably under 80 lines. Record gate and acceptance IDs, status, test commands and evidence paths, material decisions, and the first unresolved item. Use `rg -n "^## " TerritoryLens-Claude-Code-Specification.md` or the shell equivalent to locate sections. Read only the active line ranges and touched files. Keep command output to targeted failures and summaries. Use one primary session. Keep any additional review focused on concrete invariants or a small diff. If the session hits a usage or context limit, continue from the handoff. Write a short root `CLAUDE.md` with durable rules and pointers, without importing this file wholesale.
3. Exercise each feature through its normal entry point. Verify migrations, retries and relevant concurrency against real PostgreSQL. Use independent hand-calculated assertions for the scoring and analytics fixtures. Avoid approval pauses for routine local changes. Repair failing checks before marking them passed. Record `PASS`, `FAIL`, or `UNRUN` with the command and observed evidence for every acceptance ID. Credentialed smoke, optional integrations and targets awaiting measurement must be visible in the final report. Keep owner review examples and resume claims grounded in actual evidence.
4. Finish with the runnable repo, startup and verification commands, a demo script, and a report of any remaining blockers. Inspect the diff for secrets, generated clutter, unexpected changes and unsupported claims. Leave results in the checkout. Print a short completion summary with exact commands, checks run and evidence locations.

Use `acceptEdits` for the sustained implementation. If the session exits before completion, restart using the same command and add “Resume from docs/implementation-status.md.” Use `/context` and `/usage` to inspect the session and use focused compaction when context grows. [Anthropic guidance on context and costs](https://code.claude.com/docs/en/costs)

## 1. Scope and ownership

| Actor | Allowed workflow |
| --- | --- |
| Field rep | Browse assigned territories, inspect the evidence for a provider, preview current eligibility, prioritize or defer a planning item, and see its CRM delivery status. |
| Brand operator | See assigned brand and territory data, compare a bounded draft policy, publish with an expected prior version, and inspect simulation and release records. A rep role is required for rep actions. |
| Service identity | Import scoped source data, run and audit snapshots, and deliver scoped informational CRM notes under separate service roles. |

Use two tenants, one synthetic brand per tenant, two territories per tenant, and at least one rep and operator in each. Include repeated provider IDs across tenants to make isolation tests meaningful. Use one small human-readable dataset and a seeded scale generator. All actors, providers, activity and CRM records are fictitious. The product never sends outreach or recommends clinical treatment. Do not use real provider, patient, employer or customer data. Browser demo accounts are fictional and confined to explicit local demo mode.

Demonstrate a complete local workflow as well as actual integrations that can be exercised in an authorized disposable cloud environment. Create original UI, schema, scoring rules and fixture values. Statements about ODAIA should be limited to public product or engineering information and attributed in the README when included.

## 2. Architecture and repository

| Boundary | Required implementation |
| --- | --- |
| Web | React and TypeScript. Typed client generated from FastAPI OpenAPI. URL filters, query cache for remote state, accessible semantic table, details and policy comparison. |
| Serving | Python and FastAPI. PostgreSQL serves weekly rank, versioned live state, policy, decisions and outbox. API orchestrates authorization and typed scoring. Requests do not contact Snowflake or scan historical Parquet. |
| Decision | Pure, versioned Python library shared by local preview, batch ranking and AWS Lambda. Lambda handles calculations without DB or network access inside the handler. FastAPI calls a permitted versioned Lambda alias in the cloud, and invokes the same package through a local adapter for development. |
| Ingestion | Kubernetes connector workers process SQS import jobs with a DLQ. Use a synthetic HTTP CRM with auth, cursor paging and scripted faults. Persist live event application and downstream outbox atomically. |
| Analytics | Snowflake holds normalized event history. Export tenant-scoped immutable Parquet files and a manifest to S3. DuckDB generates historical features and staged ranks. DataFusion independently verifies counts and latest touch before PostgreSQL publication. |
| Runtime | Docker Compose locally, kind for Kubernetes validation, and Terraform or equivalent IaC for AWS EKS, ECR, RDS PostgreSQL, Lambda, SQS/DLQ, S3 and IAM. Scope cloud resources explicitly to a disposable environment. |
| ML and briefing | Offline synthetic logistic-regression challenger runs in shadow by default. An independent feature flag controls a bounded model-assisted evidence briefing. Neither changes eligibility or causes external writes. |

Suggested layout is `web/`, `services/{api,worker,crm_mock,scoring_lambda}/`, `packages/decision/`, `pipelines/`, `infra/`, `tests/fixtures/`, and `docs/`. Use locked dependencies and versioned migrations. Choose supported runtime versions, document them, and pin reproducible package, image and CI action versions. Reuse one implementation for local and cloud business behavior. Use explicit adapters for infrastructure differences.

## 3. Data contracts and time semantics

Use tenant-qualified primary or unique keys, relationships and indexes for tenant-owned data. Scope provider identity to at least tenant and provider ID. Store instants in UTC. Track rule, decision, schema, feature and model versions where applicable. Immutable records store or reference enough authorized evidence to replay a result.

| Record | Required fields and invariants |
| --- | --- |
| Membership and assignment | Tenant, verified principal, role, brand and allowed territory. Resolve current scope server-side. |
| Event revision | Tenant, stable source event ID, source revision, provider, source event kind and schema version, occurred-at, known-at or monotonic known sequence, and optional tombstone. Repeated delivery of the same event/revision is idempotent. Conflicting payload for the same event/revision is detected and surfaced. |
| Current state | Tenant, brand, provider, monotonic state version, valid restrictions, latest qualifying touch and evidence references. Source watermark/data time and last validated sync time are separate. Incomplete or stale feed state is explicit. |
| Policy | Tenant, brand, immutable published version, canonical rules and checksum, actor and publication time. A draft is versioned separately. Publishing advances a current pointer under a compare against the expected prior version. |
| Snapshot and ranked row | Tenant, brand, territory, source cut and as-of, manifest digest, feature/model/decision/policy versions, generation, coverage, provider ID, score, rank and evidence. Rank by integer score descending and provider ID ascending after documented inclusion rules. Snapshot rows are immutable. |
| Decision | Tenant, actor, scoped idempotency key and canonical payload digest, action, provider/territory, snapshot ID/row, current decision inputs or durable replay reference, policy/model/state versions, evidence IDs and recorded UTC time. Immutable after commit. |
| Outbox and jobs | Operation type, tenant, stable event key, state, attempt count, next attempt, leased-until, lease ownership token, scoped job or decision ID, remote receipt and error classification. Expose durable status through authorized API reads. |

For a historical calculation, take a manifest-bounded population and a known-at/ingest cut first. Of the revisions visible at the cut, choose the newest source revision per stable event ID and suppress tombstones. Apply the corrected occurrence time and the half-open 14-day feature window `[as_of - 14 days, as_of)` after resolving revisions. Define behavior for duplicate delivery, late corrections, missing timestamps and empty groups in code and tests. Reject or quarantine structurally invalid records explicitly. Distinguish the current live decision from a historical replay by passing evaluation time and data cut as explicit inputs.

## 4. Scoring, readiness and golden demo

### Baseline decision

Authorize before loading facts or evaluating business rules. Within the evaluator, first check known restrictions, next feed freshness/completeness and required evidence, then the digital-touch cooldown. An active restriction yields `blocked` even if feed freshness is unknown. Incomplete or stale data yields `needs_review`. A live timeout is represented as score unavailable with historical context still visible. For a qualifying digital touch, the cooldown applies until the occurrence time plus the policy duration. At that exact boundary the cooldown has elapsed. A touch is usable only if known at the evaluation cut. Record typed reason codes and the relevant evidence and times. Return the earliest reevaluation time when derivable.

For an eligible provider, calculate the ordinal index with normalized inputs and fixed-point half-up rounding.

```text
round_half_up(100 × (0.50 × interest + 0.35 × follow_up_due + 0.15 × coverage_gap))
```

Represent features internally as basis points or an equivalent fixed-point type, validate the range and avoid binary float tie ambiguity. Expose the input values and exact weighted contributions independently of the rounded index and show evidence coverage separately. An eligible provider may have score zero. Use a documented quarterly synthetic data generator for model training and a much smaller readable fixture for the main demo. Define and version the feature rules, including qualifying event types, clip thresholds and what constitutes missing versus observed zero. If there is no domain convention in the repository, use defaults of inbound responses in the 14-day window divided by 5, elapsed time since the last completed outreach in the window divided by 7 days, and unmet assigned-plan contact target divided by a target of 4 plan-specific completed outreach events in that window. The assigned-plan population is versioned in its own synthetic source. General outreach that lacks the plan reference contributes to follow-up due and does not satisfy the plan target. Clamp to [0,1], quantize half-up, and use 1 for follow-up due when complete data proves no qualifying outreach occurred in the window. Unknown source completeness yields `needs_review`.

### Replayable scenario

Use Monday 2026-01-05 12:00 UTC for weekly snapshot generation under v4, with Provider 1042 in rank 3. Set the scoped fixtures to produce features 0.80, 0.50 and 1.00 using the declared feature contract. Include four qualifying inbound responses, a qualifying general outreach 3.5 days before the snapshot, and zero completed plan-specific outreach events toward the assigned target of four. Use at least two higher-ranked rows. Reproduce 72.5 → 73 with an independent assertion. Seed a separate provider with the same score and a higher ID for the tie-break test.

On Tuesday 2026-01-06 a digital touch occurs at 10:00 and is first known at 10:10. At 10:05 it is invisible. At 10:15 v4 reports `blocked` until Thursday 2026-01-08 10:00. The list and detail retain weekly rank 3 and score 73. At Thursday 10:00, v4 allows reevaluation. At Thursday 11:00, simulate extending 48h to 72h. The provider is eligible under v4 and blocked until Friday 2026-01-09 10:00 under v5. Publish v5 after creating a v4 preview and show that the old preview cannot commit a new prioritize. Keep freshness explicitly valid during all cooldown checks. Include a separate stale-source case.

After Friday’s cooldown boundary, preview and prioritize. Script CRM throttling and a later timeout after its first successful write. Reuse the same external reference on retry. Show one local decision, exactly one external note, a persisted CRM receipt and visible delivery status. Make replay, fixture setup, clock advancement and reset reproducible. Restrict those controls to local demo and test environments.

**Acceptance**

- **AC-01.** An independent unit test covers 72.5 rounding to 73, ties, invalid ranges, restriction precedence, incomplete feeds, and just-before/exact cooldown boundaries.
- **AC-02.** At the two Tuesday cuts, the persisted snapshot and the typed preview show the asserted rank, status, evidence ID and reevaluation time. Playwright reproduces the flow using the local fixture mechanism. A separate test covers stale feeds.
- **AC-03.** Unit/integration tests prove lower inclusion and upper exclusion of the 14-day window, visibility at ingest cut, correction moving an event across the boundary, tombstones, and distinct handling of missing and observed-zero data.

## 5. HTTP and browser workflow

Use stable data schemas, consistent structured errors, bounded filters and input sizes, and a request or trace ID. Check current access on every read, preview, commit, job result, idempotent response and cache hit. Use actor-scoped routes or server-side resource lookups to establish tenant. Scope identifiers, including cursor and preview tokens, to the caller’s authorized context. Return (403) for disallowed operations and use a consistent (404) strategy for out-of-scope resources whose existence must remain private. Document normal responses and recoverable conflicts in OpenAPI.

| Endpoint | Contract |
| --- | --- |
| `GET /v1/territories/{id}/recommendations` | First page pins the active snapshot. Default and normal maximum are 50 rows. Support territory and specialty filtering. Signed, expiring keyset cursor binds tenant, territory, snapshot, sort and normalized filters. Use `score < S OR (score = S AND provider_id > P)` for default ordering. Recheck authorization on later pages. Join current readiness badges while preserving snapshot order. Return a documented restart signal for expired cursor or removed snapshot. |
| `GET /v1/providers/{id}/recommendation-detail` | Accept a scoped snapshot reference and return historical rank, score, versions, contribution evidence, source timestamps and coverage. Expose the latest recorded readiness and delivery state where applicable. A response must not infer a live score from an old snapshot. |
| `POST /v1/providers/{id}/decision-preview` | Resolve verified actor and scope, build a bounded typed package, invoke the local or Lambda scorer, and validate its schema/version. Return status, evidence, contributions and timestamps. Issue a short-lived, scoped preview reference bound to dependency versions and validity. On timeout/unavailable scorer, return timestamped historical context and a typed unavailable state. A stale or failed preview cannot authorize prioritize. |
| `POST /v1/decisions` and `GET /v1/decisions/{id}` | Prioritize requires a valid eligible preview and idempotency key. Defer records a human planning action against a scoped snapshot with an optional bounded reason and performs no CRM write. Return a conflict on a changed dependency or reuse of an idempotency key with a different canonical request. Expose delivery state and timestamps on authorized reads. |
| `POST /v1/policies/{id}/simulation` and result read | Operator-only, asynchronous and bounded, with an opaque scoped result ID. Pin candidate draft, manifest, model, evaluation time and population. Show denominator, absolute counts by reason, count deltas and top-20 comparison. Define Jaccard as intersection divided by union and specify the empty/empty case. |
| `POST /v1/policies/{id}/publish` | Operator-only. The candidate draft version and expected prior published version are required. Publish audited rules and advance the pointer atomically. The next live preview uses the new policy. Existing weekly snapshots keep their original policy and ordering. |
| `POST /v1/decisions/{id}/briefing` | Independently flagged, read-only, scoped to a decision. Use the controls in §10. |

Support the list, detail, live refresh, prioritize/defer, delivery status, policy comparison and publish workflows from the browser. Use a semantic table with keyboard support, responsive layout, visible focus, and focus restoration after closing an overlay. Show loading, empty, errors, missing permission, stale data, conflict/retry and inactive feature states. Keep filters in the URL and cache keys scoped by scope and filters. Discard stale responses when filters change. Surface rank and current readiness as distinct concepts with UTC times and clear evidence labels.

**Acceptance**

- **AC-04.** HTTP and UI tests prove a 50-row page, stable pagination across publication and ties, filter changes, and rejection of expired, tampered or cross-scope cursors. Generated TypeScript types cannot drift from OpenAPI in CI.
- **AC-05.** A keyboard-only journey completes core workflows. Axe reports zero serious or critical findings on core screens. With 10,000 providers in one tenant, the response contains at most 50 requested rows. Capture payload and measured browser timing with environment details.
- **AC-06.** Demonstrate valid preview, typed outage and stale/blocked states. An outage retains timestamped snapshot context and cannot enable prioritize. A stale response during a filter change does not replace newer results.

## 6. Authorization, concurrency and transactional delivery

Verify OIDC token signature and permitted issuer, audience and expiration in production. Resolve current membership and assigned roles server-side. Local demo identity must be enabled by explicit configuration and unavailable when production mode starts. Apply row-level security to tenant tables using transaction-local tenant context, policies with appropriate read/write checks and a non-owner, non-bypass application role. Keep migrations and workers scoped and isolated. Use least-privilege tenant-specific identities or explicitly tenant-restricted jobs and designated object prefixes for analytics. The app’s RLS setting protects against missed predicates. A compromised service credential calls for a separate isolation decision.

For prioritize, gather a preview outside the commit transaction. In the transaction, reauthorize and check current scope, active policy/model and provider/feed state, versions and time validity. Serialize rechecks with concurrent changes through consistent lock order or an equivalent tested mechanism. Define and enforce a validity limit at the earliest applicable boundary, including preview TTL and freshness. Keep network I/O outside the transaction. Commit the immutable decision, payload digest/idempotency, audit and outbox in one transaction. Use a unique key across tenant, actor and idempotency key. A duplicate request with an identical payload returns the original still-authorized result. A different payload conflicts. Failed validation or rollback leaves no successful decision/outbox pair.

Use durable leasing and fenced worker updates so a superseded lease cannot record a stale receipt. Recheck policy and provider/feed state before dispatching a queued prioritize note. Updated blocking state moves delivery to deferred, preserving the historical decision. A change during the external call is possible. Carry the historical decision ID, time and version on the informational note. Define pending, synced, deferred and failed states, plus unknown result when an adapter cannot safely retry.

**Acceptance**

- **AC-07.** Two tenants with overlapping IDs prove zero cross-tenant reads/writes. Test changed URL/ID/cursor, direct row access under the app role, alternating tenants on the same pooled connection including rollback, membership revocation, and disallowed analytics input access.
- **AC-08.** Execute concurrent identical commits and assert one decision, audit entry and outbox item. Assert different-payload conflict. Inject transaction failure and assert zero partial writes. Race policy publication and provider-state updates against commit. A stale preview is rejected with an actionable refresh conflict and no successful mutation.
- **AC-09.** Persist a reproducible prior decision with its original versions and evidence. Verify one event withheld after state changes before dispatch and one superseded lease that cannot finalize a receipt.

## 7. Connector, queue and CRM failure handling

Provide a dedicated synthetic HTTP service that implements authenticated event reads, tenant-scoped opaque cursors, stable IDs and revisions, bounded page sizes, and informational note upsert by external reference. Expose deterministic scripts for 429 with Retry-After, 503, expired auth, delayed or repeated event delivery, and a timeout after commit. Expose test-only fixture inspection and fault controls. Treat every response from this service as untrusted input.

Use SQS import jobs with stable job IDs, bounded retries, timeouts, visibility management and a DLQ. Make duplicate and out-of-order queue deliveries harmless. Stage and validate paged input under a fixed vendor cut, change token or bounded overlap strategy. In one PostgreSQL transaction, apply live updates and append warehouse-ingest outbox entries. Persist the successful feed checkpoint only after applying the complete cut. Keep feed and Snowflake delivery watermarks independent. Deliver Snowflake upserts by stable event/revision so a crash after warehouse success can replay safely. Document the reconciliation and DLQ redrive process. [Amazon SQS standard queue delivery semantics](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/standard-queues.html)

Honor bounded Retry-After, time out connections and reads, add bounded jitter for transient retries, and classify permanent 4xx responses separately. Allow one credential refresh per operation. For CRM notes use the decision ID as the remote external reference and persist the returned receipt. After an ambiguous outcome, retry only with the same idempotent reference, or mark unknown and reconcile if the adapter has no such guarantee. Expose delivery state in the UI. A service failure must leave enough durable state for operators to replay or reconcile safely.

**Acceptance**

- **AC-10.** An integration test replays duplicate and out-of-order import pages, interrupts a partial import without moving the successful feed cut, detects an inconsistent duplicate revision, and demonstrates warehouse replay after an ambiguous success.
- **AC-11.** With transient faults and at least two workers, the golden demo records 429, timeout after commit and a successful same-reference replay. Assert one remote note, one decision, durable attempts, surviving lease expiry, and a visible receipt. Exercise permanent failure, DLQ or retries exhausted, and recovery. Simulate an adapter with no idempotency support and verify reconciliation rather than a blind retry.

## 8. Analytical pipeline and publication

Export an immutable, tenant/date-scoped Snowflake cut to an encrypted S3 run prefix. Specify provider population, as-of time and known-through cut. After upload, publish a validated manifest containing schema/version, tenant and run IDs, creation time, population reference, exact object keys and versions or hashes, expected counts, source watermarks and input parameters. Reject missing, unexpected, malformed or cross-scope inputs. Use the same schema and manifest checks with local Parquet or a local object-store adapter. Verify retry/resume behavior without replacing objects in an accepted manifest.

Use DuckDB to generate 14-day engagement features, reachability and latest qualifying digital touch. Stage candidate rows using the shared decision library. Independently use DataFusion to recompute per-provider eligible event count and latest included qualifying touch. Each engine implements the same contract from manifest inputs through its own query. Compare canonical counts and UTC instants for the full selected audit partition, including zero-event providers. Define the null timestamp representation. Keep execution evidence such as engine plans and row counts. Verify both engines against one hand-calculated fixture with a late correction, tombstone and null group so a shared misunderstanding cannot pass solely through agreement.

Stage output, validate completeness, schema, counts, known scopes, versions, parity and reproducible rank order. Publish the active pointer with an audit event in one transaction. Check the prior generation and source cut so a delayed or retried old job cannot replace a newer release. Make reapplying the exact current release harmless. Provide a controlled audited rollback to a previous immutable snapshot with a new generation. Rollback preserves today’s live eligibility policy. Record failed audit evidence and retain the last good snapshot for readers. Do not infer file ordering from an unload query. Inspect actual Parquet metadata when comparing data layouts. [Snowflake COPY INTO location reference](https://docs.snowflake.com/en/sql-reference/sql/copy-into-location)

**Acceptance**

- **AC-12.** A pipeline test produces or loads a valid manifest, uses only declared authorized inputs and detects tampered counts, invalid schema, missing objects and disallowed prefixes. Include a tested Snowflake export and an S3 integration contract with explicit credentialed smoke status.
- **AC-13.** DuckDB and DataFusion independently match the hand-calculated aggregate fixture. A deliberate mismatch blocks publication and retains the prior pointer. Concurrent releases or an older retry cannot regress the pointer. An explicit rollback restores only historical ranking and increments generation.

## 9. Policy simulation and publication

A brand operator prepares one change to the synthetic cooldown and queues a simulation. Evaluate the current and candidate policies over the same frozen manifest, population, time, feature and model versions. Display sample size, counts and deltas for each readiness reason, and top-20 overlap with a clear denominator. Rank ties deterministically. Limit job work and expose queued, running, failed and complete states. A draft changed after submission cannot change an existing result. Publishing the exact stored draft requires role and an expected current version. Store the prior/new version, actor and reason in an auditable record. Rep previews observe the new policy immediately, while rank changes wait for a replacement validated snapshot.

**Acceptance**

- **AC-14.** The Thursday fixture produces the 48h/72h eligibility difference on the same denominator. Running twice produces identical results. A changed draft during execution cannot alter a completed result. The UI shows job state, counts and overlap.
- **AC-15.** Concurrent publishes against one expected prior version yield one success. Unauthorized actors cannot see or modify other scoped simulations or policies. Historical rank and policy remain stable while a new preview sees v5.

## 10. Model challenger and read-only briefing

Train a small logistic regression using a synthetic, documented target such as a meaningful response within 14 days of a completed contact. Include label maturity, temporal train/evaluation split, reproducible dataset seed and fixed features. Avoid exposure to future known-at data. Store feature schema, intercept, coefficients, training cut and version/digest in a compact artifact. Keep training libraries off the Lambda deployment. Use one evaluator with the same input schema in batch and Lambda. Evaluate baseline and challenger against the same eligible evaluation population and report sample sizes, precision@K, PR-AUC, at least one feature ablation, and Brier score if reporting probabilities. Store per-feature log-odds contributions for the challenger and document synthetic selection bias and generator assumptions. Default to shadow with an explicit feature flag and rollback.

Build a separate read-only briefing with a server-owned set of authorized evidence IDs derived from one existing decision. Give the model one typed capability for that decision and bounded calls, response/output size and a two-second overall deadline. It may select evidence IDs. Render server-owned templates after validation. Return a deterministic summary when the optional provider is off or fails, times out, or returns unknown IDs or invalid data. Keep any provider credential server-side and treat provider execution as optional during local development. This product feature is separate from using Claude Code to implement the repository.

**Acceptance**

- **AC-16.** Repeated seeded training emits the same artifact within a declared reproducibility tolerance. Tests prove temporal split and maturity, batch/Lambda evaluator parity and zero effect on live V1 policy or eligibility in shadow. Publish actual evaluation results and limitations.
- **AC-17.** Invalid or out-of-scope evidence IDs, provider timeout and schema failure produce the deterministic fallback. An authorized synthetic briefing demonstrates the valid response path. Tests show no impact on decisions, policy, CRM or cross-tenant data.

## 11. Delivery, reliability and observability

Provide Docker Compose with real local PostgreSQL, migrations, seeded demo, HTTP CRM mock, local queue or compatible emulator, local Parquet/object storage and shared scoring. Start cleanly without AWS, Snowflake or paid model keys. Provide local Bash/Make and PowerShell-compatible equivalents. Commands must document ports, prerequisites, fixture replay, stop/restart and deliberate demo reset. Avoid fixed secrets in production modes and default to local-only demo exposure.

Build the API and connector as Kubernetes Deployments, batch and audit as Jobs with a small coordinator. Validate locally in kind. Supply versioned IaC, independent image and Lambda alias releases, constrained service identities, encryption, secret references, bounded scaling and job limits, deployment rollbacks and disposable environment teardown. AWS smoke includes EKS execution, ECR image and Lambda artifact/alias, RDS, queue and DLQ, encrypted S3 and a Snowflake export. Use immutable references, scoped S3 access and short-lived CI identities. Rollbacks should allow compatible previous/current request schemas and independent rollback of API, Lambda and snapshot. Feature-flag cache, challenger and briefing per tenant, all initially off for production baseline. If enabling preview cache, use versioned tenant/brand/provider/model/policy/input keys with a bounded UTC bucket and cap TTL by freshness and rule validity. Reauthorize each hit and repeat commit validation. Record the evidence that justifies enabling it.

Add structured logs, trace propagation across API, Lambda, connector, queue, batch and CRM, and metrics for latency distributions, cold starts or cohorts, scoring timeouts, sync freshness lag, oldest outbox age, DLQ count, parity failures and bounded reason outcomes. Avoid direct provider or patient identifiers in logs/metric labels and refrain from high-cardinality IDs as labels. Include one configured alert and a runbook with diagnosis and replay/reconciliation for stale feeds, Lambda outage, parity mismatch and retry exhaustion. Provide health/readiness checks and make degraded modes inspectable.

| Command | Required result |
| --- | --- |
| `make demo` | Starts the Compose stack from checkout and seeds the synthetic browser demo with no cloud credentials. |
| `make verify` | Runs format/lint/type/contract checks, unit and PostgreSQL integration tests, two-engine parity, connector fault/race and isolation tests, and Playwright/axe checks. Include focused commands for reruns. |
| `make smoke-k8s` | Provisions or uses a designated kind cluster, deploys manifests and verifies the API and batch/audit Jobs with the local fixture. |
| `make smoke-cloud` | Explicit opt-in against disposable resources. Perform real Snowflake unload, parse AWS/S3 artifacts with both engines, capture Lambda cold/warm cohorts and exercise CRM retry. Retain redacted evidence. |
| `make benchmark` | Produces reproducible fixture-based serving and analytics benchmarks, raw results and a human-readable summary. |
| `make destroy-cloud` | Removes the designated disposable resources after approval and verifies residual objects, S3 versions, Snowflake objects, logs, compute and network resources. Refuses to tear down an unrecognized target. |

**Acceptance**

- **AC-18.** A clean checkout starts, resets and repeats the full local workflow without external keys. The documented verification succeeds against real PostgreSQL and the local adapters. Prove that demo-only identities and fault/reset controls are unavailable outside demo/test configuration.
- **AC-19.** CI validates code, OpenAPI drift, migrations, tests, container builds and manifests. Kind smoke exercises API and real batch/audit Jobs. Demonstrate a tested release and rollback with evidence, including API and scorer compatibility.
- **AC-20.** Show a redacted trace or linked correlated records for one normal and one degraded flow, one alert firing and the documented recovery. Test authorized replay.
- **AC-21.** Run a credentialed AWS and Snowflake smoke only when authorized. Retain versioned artifact and release receipts, cloud invocations, warehouse execution and cleanup receipts. Record precise unrun steps when credentials or authorization are missing. Local emulation satisfies separate local checks.

## 12. Measures, deliverables and completion

Treat targets as proposed values to validate. Do not publish a measured claim without the reproducible evidence or claim clinical or commercial lift from synthetic data.

| Experiment | Measurement and acceptance target |
| --- | --- |
| Human workflow | Time to choose an eligible candidate, identify the blocking reason and verify sync. Record sample size and test conditions. Demonstrate one weekly-to-current change, policy publish and durable retry in a short video or reproducible walkthrough script. |
| Serving | At a declared 20 combined requests/sec for 10 minutes, report endpoint mix, p50/p95/p99, unexpected error rate and warm/cold cohorts. Initial warm p95 targets are ≤350 ms for list and ≤700 ms for preview with <1% unexpected errors. State where each run took place and cohort size. Compare cache-off and cache-on only if cache is enabled. |
| Batch | Small hand-calculated fixture and approximately one million reproducibly generated events. Compare sorted/compacted and unsorted layout within each engine, then compare DuckDB and DataFusion on the same files and resources. Report elapsed time, memory, scan information where available, layout metadata, repetitions, concurrency, and cache state. |
| Cost | Report date, region, assumed traffic, and measured Lambda billed units where available. Estimate per 1,000 live scores separately from infrastructure, warehouse, transfer, logs and storage. State Snowflake credits from measured runs where authorized. |
| Resilience | Document stale feed, scorer outage, parity mismatch and exhausted retry. For each show user-visible state, telemetry evidence and recovery. Document observed decision-to-sync and whether retries or conflicts were prevented. |

Repository deliverables are implementation and lockfiles, versioned database migrations, original accessible UI, fixtures and generators, OpenAPI schema and generated types, test suites, Compose/Kubernetes/IaC, CI, benchmark scripts/results, a compact handoff and acceptance matrix, and a README/runbook. In the README place the user workflow, local run steps, an architecture diagram, a short demo link or walkthrough and verified results near the top. Include lightweight design records for historical/live serving, snapshot publication, two-engine verification, CRM idempotency, tenancy, and model boundaries. Each record includes the considered alternative, failure implications and when to revisit. Save a short agent-work log with actual scope, diff/evidence, and a real correction if one is observed. Keep claims suitable for a public GitHub portfolio and distinguish project outputs from measured results.

**Acceptance**

- **AC-22.** Benchmark and evaluation commands run reproducibly on the declared environment. Report actual numbers compared with the targets, including misses and bottlenecks with follow-up hypotheses. Mark measurements requiring unapproved cloud runs as `UNRUN`.
- **AC-23.** From the README a reviewer can reproduce the local full demo and verify the acceptance report. The diff has no secrets, unsupported employer claims, generated clutter or unneeded infrastructure. Every AC ID carries check evidence and status. Leave a reproducible release candidate and identify precisely which evidence still depends on authorized external execution.

## 13. Dependency order and verification gates

| Gate | Implement and verify before moving on |
| --- | --- |
| A · Decision core | UTC data fixtures, versioned fixed-point scorer, reason/evidence types, unit oracle and time boundaries. Start AC-01–03. |
| B · Local product | Compose, PostgreSQL migrations, FastAPI preview/list and React detail. A seeded immutable snapshot is acceptable here. Wire production scope checks as the serving contract is established. Prove the browser rank/late-touch flow and pagination. Continue AC-02–07. |
| C · Data and decisions | Mock CRM, import, durable warehouse and CRM deliveries, executable Snowflake/S3 adapters, DuckDB and DataFusion, validated publication and immutable commit/outbox. Replace the initial seed-only snapshot path with a real analytics demo. Complete AC-03 and AC-08–13. |
| D · Controls and runtime | Policy simulation/publish, RLS isolation, local and Lambda parity, kind and cloud IaC, CI and observability. Verify AC-07, AC-14–15 and AC-18–21. |
| E · Evidence and release | Shadow challenger, flagged briefing, benchmark, public-facing docs and complete acceptance report. Run the full local verification again and close AC-16–17 and AC-22–23. |

After the final local verification, leave credentialed cloud smoke as an explicit opt-in and complete it only with the owner’s authorization and disposable credentials. Publish no repository on the owner’s behalf without authorization. When external verification is pending, the handoff must still include all source, tests, commands and local receipts needed to run it.
