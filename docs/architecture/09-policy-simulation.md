# 09 · Policy simulation and publication

## Purpose

Defines how a brand operator drafts one cooldown change, simulates it against frozen inputs, and publishes the exact stored draft with a compare-and-swap on the current version. Fixes what a publish changes immediately (previews) and what it does not (snapshots, historical rank).

## Scope / non-goals

In scope: policy lifecycle, simulation job and result, determinism, publish, effect on previews and snapshots, Thursday fixture numbers. Not in scope: rule evaluation (doc 03, reused unchanged), HTTP shapes (04), UI (05), queue/lease mechanics shared with outbox (06), snapshot build (08). Only `cooldown_hours` is editable in a draft in v1 of this feature; `freshness_max_age_minutes` and `schema_version` are copied from the base version.

## Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Draft: operator creates from published vN (base_policy_version = vN)
    Draft --> Draft: edit (draft_version + 1, checksum recomputed)
    Draft --> Simulated: submit simulation (pins draft_version + checksum)
    Simulated --> Draft: edit (results of the old draft_version stay immutable)
    Draft --> Published: publish(expected_prior = N, draft_version, checksum) wins CAS
    Draft --> Stale: pointer moved past base_policy_version
    Published --> [*]: immutable policy_versions row vN+1, policy_pointer = vN+1
    Stale --> [*]: rebase by creating a new draft
```

| Object | Table | Mutability |
| --- | --- | --- |
| Draft | `policy_drafts` (`tenant_id, brand_id, draft_id, base_policy_version, draft_version, rules, checksum, author`) | edited in place; every edit increments `draft_version` and recomputes `checksum` via `tl_decision.policy` |
| Published version | `policy_versions` (`tenant_id, brand_id, policy_version, rules, checksum, published_by, published_at`) | immutable, insert-only |
| Pointer | `policy_pointer` (`tenant_id, brand_id, policy_version, pointer_version`) | the only mutable pointer; advanced only by the CAS below |

Versions are stored and exchanged as text `v{n}` (`v4`, `v5`); the integer `n` is used only to compute the next version. A draft whose `base_policy_version` no longer equals the pointer's `policy_version` is stale: it can still be simulated (the baseline is always the current published version at submit) but publish fails the CAS. Roles: `operator` creates, edits, simulates and publishes within its brand scope; `rep` has no access to drafts, simulations or publish. Every read and write is tenant/brand scoped (RLS plus explicit scope checks, doc 02/04); a foreign `simulation_id` or `draft_id` returns 404, not 403.

## Simulation job

### Submit and frozen inputs

`POST` creates one row in `simulations` in state `queued` after validating bounds. Everything the run needs is pinned in that row at submit; the runner reads nothing mutable except immutable stores.

```json
{
  "simulation_id": "sim-...", "tenant_id": "t-north", "brand_id": "br-north",
  "baseline": {"policy_version": "v4", "checksum": "sha256:db44e5de...492acb"},
  "candidate": {"draft_id": "dr-...", "draft_version": 3, "checksum": "sha256:c1717a52...6380f8",
                "rules": {"schema_version":1,"cooldown_hours":72,"freshness_max_age_minutes":1440}},
  "manifest_digest": "sha256:...", "feature_version": "f1", "decision_version": "d1", "model_version": "baseline-1",
  "as_of": "2026-01-05T12:00:00Z", "known_cut": "2026-01-08T11:00:00Z", "eval_time": "2026-01-08T11:00:00Z",
  "population": {"count": 11, "digest": "sha256:...", "territory_ids": ["north-1", "north-2"]},
  "state": "queued", "submitted_by": "principal-id"
}
```

The candidate rules are copied into the row (not read from `policy_drafts` at run time), so a draft edited after submit cannot change an existing or running result. The population is the manifest-bounded provider set visible in the operator's brand scope; `population.digest` is the sha256 of the sorted provider IDs. Baseline and candidate use the same manifest, population, `as_of`, `known_cut`, `eval_time`, `feature_version`, `model_version` and `decision_version`; only the policy rules differ. The feed checkpoint used is the latest validated sync `<= known_cut`, resolved once at submit and pinned (checkpoint ID, completeness and sync time live in `simulations.pins`, with the baseline rules, each territory's snapshot and `as_of`, and `top_k`). The population is read from the pinned snapshots' `snapshot_rows` (immutable); the runner re-checks the count and digest. Shortcut: provider restrictions are read from `provider_state` at run time, so a restriction applied between submit and run can differ; event revisions are immutable and cut-filtered.

### Bounds

| Bound | Value | On violation |
| --- | --- | --- |
| Population size | <= `SIM_MAX_POPULATION` (20,000, Q5) providers | submit rejected, 422 `population_too_large` |
| Active jobs per brand (`queued` + `running`) | <= 3 | submit rejected, 429 |
| Run wall time | <= 60 s per attempt | attempt fails, state `failed`, error class `timeout` |
| Attempts | <= 2 | then `failed` |
| Top-N | `SIM_TOP_K` (20, Q5), pinned in the job | not configurable per tenant |

### States

```mermaid
stateDiagram-v2
    [*] --> queued: submit
    queued --> running: tl_worker claims (lease + ownership token)
    running --> complete: result row written in same transaction as state change
    running --> queued: lease expired, attempts < 2
    running --> failed: attempts exhausted, timeout, or evaluator error
    complete --> [*]
    failed --> [*]
```

State changes are conditional updates on `(simulation_id, state, lease_token)`; a worker that lost its lease cannot write a result. `complete` and `failed` are terminal. The result is written together with `state = 'complete'` in one transaction, so a `complete` job always has exactly one `simulation_results` row (unique on `tenant_id, simulation_id`). `failed` rows carry an error classification (`bounds`, `timeout`, `evaluator_error`, `internal`) and no result.

## Result contents

`simulation_results.payload` (canonical JSON, schema-versioned):

```json
{
  "denominator": 11,
  "baseline":  {"policy_version": "v4", "counts": {"eligible": 8, "blocked": 2, "needs_review": 1, "score_unavailable": 0},
                "reasons": {"RESTRICTION_ACTIVE": 2, "FEED_STALE": 0, "FEED_INCOMPLETE": 0, "EVIDENCE_MISSING": 1, "COOLDOWN_ACTIVE": 0}},
  "candidate": {"policy_version": "draft", "counts": {...}, "reasons": {...}},
  "delta": {"counts": {...}, "reasons": {...}},
  "top20": {"baseline": [{"rank": 1, "provider_id": 1008, "score": 90}], "candidate": [...]},
  "overlap": {"intersection": 7, "union": 8, "baseline_size": 8, "candidate_size": 7, "jaccard_bp": 8750},
  "changed_providers": [{"provider_id": 1042, "from_status": "eligible", "to_status": "blocked", "reason": "COOLDOWN_ACTIVE", "reevaluate_at": "2026-01-09T10:00:00Z"}]
}
```

- Denominator: the pinned population count. Every provider appears in exactly one status per policy, so `sum(counts) == denominator` for both sides (asserted before write).
- Counts per reason: all seven `ReasonCode` keys always present (zero when unused); status counts always present. Delta is `candidate - baseline` per key (signed integers).
- Top-20: eligible providers across the whole population ordered by `index` descending, `provider_id` ascending (doc 03 ranking), first 20, one list per policy. Ranks in each list are dense from 1.
- Jaccard: `|A ∩ B| / |A ∪ B|` over the two top-20 provider-ID sets. If both sets are empty it is defined as `1.0` (`jaccard_bp = 10000`, per 00). If exactly one is empty it is `0`. Computed with integers as `jaccard_bp = round_half_up(intersection * 10000, union)` and displayed as a decimal to 4 places, so no float enters the result. `intersection`, `union` and both sizes are shown so the UI states the denominator ("7 of 8").
- `changed_providers`: providers whose status or reason differs, ordered by `provider_id`; capped by the population bound.
- `result_digest`: sha256 of the canonical payload, stored beside it. The payload contains no timestamps, job IDs or worker identity.

## Determinism

The run is a pure function of the pinned row: `tl_decision.evaluate` per provider and policy, no wall clock, no randomness, stable provider order (ascending ID), integer arithmetic. Running the same row twice (two simulations with identical pins, or a retry after lease loss) yields byte-identical `payload` and equal `result_digest`. Two identical submits are allowed and each gets its own `simulation_id`. A completed result is immutable (no UPDATE grant to `tl_worker` on `simulation_results` after insert; `tl_app` reads only). Editing the draft after submit creates `draft_version + 1`; the old simulation keeps showing `candidate.draft_version = 3` and its own checksum.

## Publish

Request: `draft_id`, `candidate_draft_version`, `checksum`, `expected_prior_version`, `reason` (non-empty, <= 500 chars). Requires role `operator` in the brand scope. One transaction:

1. Load the draft `FOR UPDATE`. If `candidate_draft_version` or `checksum` differs from the stored draft, abort with `409 draft_version_conflict`: the exact stored draft is the only thing publishable.
2. Recompute and verify the checksum from stored rules via `tl_decision.policy`.
3. CAS: `UPDATE policy_pointer SET policy_version = :next, pointer_version = pointer_version + 1 WHERE tenant_id = :t AND brand_id = :b AND policy_version = :expected` (`:next` is `v` followed by n+1 of `:expected`). Zero rows -> abort with `409 policy_version_conflict` and no side effects; a publish never auto-rebases.
4. Insert the `policy_versions` row `:next` with the draft's rules and checksum, `published_by`, `published_at` (server clock, recorded only).
5. Insert `audit_log` row: action `policy.publish`, actor, tenant/brand, `prior_version`, `new_version`, `draft_id`, `draft_version`, checksum, `reason`.
6. Commit.

N concurrent publishes with the same `expected_prior_version` yield exactly one success; the rest get `409 policy_version_conflict` and write neither a version nor an audit row. A retry by the winner with the same body returns the same 409 (pointer already moved); clients re-read the pointer.

## Effect of publish

| Surface | After publishing v5 | Why |
| --- | --- | --- |
| New preview | uses v5 immediately | preview reads `policy_pointer` at creation and records `policy_version` |
| Existing v4 preview | cannot commit a new `prioritize` | the commit path compares the preview's `policy_version` with the current pointer (doc 06) |
| Persisted snapshot, rank, score | unchanged: generation `g` stays policy v4, rank 3, score 73 | snapshots and `snapshot_rows` are immutable and carry their `policy_version` |
| Next snapshot | built under v5 after validation and a pointer swap (doc 08) | only a replacement validated snapshot changes ranks |
| Past decisions, simulations | unchanged | immutable, version-stamped |

Cooldown affects readiness, not score: a v5 preview shows the Monday rank and score 73 with status `blocked` until Fri 2026-01-09T10:00Z. Rank changes (an unranked-versus-ranked effect) appear only in the next snapshot.

## Thursday fixture result (simulation of v4 vs draft v5)

Pins: tenant `t-north`, brand `br-north`, baseline v4 (`cooldown_hours 48`), candidate `cooldown_hours 72`, `as_of 2026-01-05T12:00Z`, `known_cut = eval_time = 2026-01-08T11:00Z`, feed latest sync Thu 09:30 (90 min, fresh), `f1`, `baseline-1`, `d1`. Population: providers of `north-1` and `north-2` per doc 03 fixture: 9 + 2 = **11** (t-south excluded by scope).

| Status / reason | v4 | v5 | Delta |
| --- | --- | --- | --- |
| eligible | 8 | 7 | -1 |
| blocked | 2 | 3 | +1 |
| needs_review | 1 | 1 | 0 |
| score_unavailable | 0 | 0 | 0 |
| `RESTRICTION_ACTIVE` | 2 (1051, 2002) | 2 | 0 |
| `EVIDENCE_MISSING` | 1 (1063) | 1 | 0 |
| `COOLDOWN_ACTIVE` | 0 | 1 (1042) | +1 |
| `FEED_STALE`, `FEED_INCOMPLETE`, `SCORER_*` | 0 | 0 | 0 |
| Sum (denominator 11) | 11 | 11 | 0 |

Why: 1042's touch (occurred Tue 10:00Z) ends under v4 at Thu 10:00Z (11:00 is after), under v5 at Fri 10:00Z (11:00 is before). No other provider has a touch. Scores are unchanged by policy.

| Rank | v4 top-20 (id, score) | v5 top-20 (id, score) |
| --- | --- | --- |
| 1 | 1008, 90 | 1008, 90 |
| 2 | 1015, 80 | 1015, 80 |
| 3 | 1042, 73 | 1077, 73 |
| 4 | 1077, 73 | 1090, 70 |
| 5 | 1090, 70 | 1120, 60 |
| 6 | 1120, 60 | 2001, 50 |
| 7 | 2001, 50 | 1099, 0 |
| 8 | 1099, 0 | |

Overlap: `|A ∩ B| = 7`, `|A ∪ B| = 8`, Jaccard `7/8 = 0.8750`. Changed providers: exactly one, 1042 `eligible -> blocked`, `COOLDOWN_ACTIVE`, `reevaluate_at 2026-01-09T10:00Z`. Jaccard unit cases: empty/empty `1.0000`; `{1}` vs `{}` `0.0000`; identical sets `1.0000`; `{1,2}` vs `{2,3}` `1/3 = 0.3333`.

Publishing v5 afterward (expected prior 4) creates `policy_versions` v5 with checksum `sha256:c1717a52...26380f8`, pointer 5, one audit row `prior 4 -> new 5`.

## Failure modes

| Failure | Behavior |
| --- | --- |
| Draft edited after submit | existing result unchanged; its payload shows the pinned `draft_version`/checksum |
| Draft edited between simulate and publish | publish `409 draft_version_conflict` (version/checksum mismatch) |
| Two publishers, one expected version | one commit, others 409, no partial rows |
| Worker dies mid-run | lease expires, job re-queued (attempt 2), identical result by determinism |
| Evaluator raises on a provider | job `failed` with `evaluator_error`; no partial result |
| Population over bound | 422 at submit, nothing queued |
| Cross-tenant or other-brand ID | 404; no existence leak |
| Pointer moved after submit | simulation still valid (it pinned its baseline); result labels `baseline.policy_version`; publish of a draft based on an older version fails CAS |

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-14 | `tests/integration/test_simulation_thursday.py`: the table above, denominator 11 on both sides; `test_simulation_determinism.py`: run twice and assert equal `result_digest` and payload bytes, edit the draft while the job is `running` (barrier in a fake runner) and assert the result still pins `draft_version 3`; `web/e2e/simulation.spec.ts` asserts state badge, counts and "7 of 8" overlap in the UI (doc 05) |
| AC-15 | `tests/integration/test_policy_publish_race.py`: N parallel publishes with `expected_prior_version=v4` -> 1 success, N-1 `policy_version_conflict`, 1 audit row, pointer v5; `test_policy_scope.py`: `t-south` operator and `rep` get 404/403 on `t-north` drafts, simulations, publish; `test_policy_history_stable.py`: old v4 preview rejected on prioritize after publish, new preview shows v5 `blocked` with `reevaluate_at 2026-01-09T10:00Z`, snapshot row still `policy_version 4`, rank 3, score 73 |

## Open questions

1. Is rejecting a stale-based draft at publish (versus auto-rebase) acceptable to product? This doc fixes reject.
2. Top-N and bounds are constants here; confirm they need no per-tenant override.
