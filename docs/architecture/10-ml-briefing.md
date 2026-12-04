# 10 · Model challenger and read-only briefing

## Purpose

Defines an offline-trained logistic-regression challenger that runs in shadow beside the baseline, and a separate, read-only, model-assisted evidence briefing with a deterministic fallback. Neither can change eligibility, policy, CRM state or any write path. Satisfies spec §10.

## Scope / non-goals

In scope: synthetic data generator, label and split rules, training, artifact, shared evaluator in `tl_decision`, shadow mode and rollback, metrics report, selection-bias notes; briefing service, capability, validation, templates, fallback, flag.
Non-goals: promoting the challenger to live, online learning, calibration beyond Brier reporting, any provider SDK in Lambda or `tl_decision`, any claim of real-world lift (data is synthetic). This product feature is unrelated to Claude Code being used to build the repository.

## Challenger

### Synthetic quarterly generator

`pipelines/ml/generate.py`, `generate(seed: int, n_providers: int = 3000, quarters: int = 6) -> Dataset`. Uses `numpy.random.default_rng(seed)` (offline only; `tl_decision` stays stdlib). Default `seed = 20260105`. Per quarter, each provider receives 1-3 completed contacts at uniform random instants in the quarter. Per contact, the generator draws:

- latent features in `0..1`: `interest ~ Beta(2,3)`, `follow_up_due ~ Beta(2,2)`, `coverage_gap ~ Beta(2,4)`, quantized to basis points (`round`, `0..10000`) with the same semantics as `f1`;
- a hidden `rapport ~ N(0,1)` that is not a model feature;
- response probability `p = sigmoid(-1.4 + 2.2*interest + 0.8*follow_up_due - 0.5*coverage_gap + 0.6*rapport + drift_q)` with `drift_q` a small per-quarter shift in `[-0.15, 0.15]`;
- `response ~ Bernoulli(p)`, and `response_delay ~ Uniform(0, 21d)` for positives.

Contact timestamps, feature values and labels are generated in Parquet columns `contact_at, label_known_at, features_known_at`. Generator parameters are recorded in the artifact. Ground truth coefficients are documented in the generator, not given to the trainer.

### Target definition and label maturity

Target `y = 1` iff a meaningful response (an inbound reply or a booked follow-up) occurs within 14 days after a completed contact: `contact_at < response_at <= contact_at + 14d`. A label is mature only when `label_known_at = contact_at + 14d + 1d` (one-day ingest lag) `<= training_cut`; immature contacts are dropped from training and from evaluation, never labelled 0. Features are computed with the cut `features_known_at = contact_at`, so no event known after the contact enters its features. The generator emits features directly at that cut; a test asserts `features_known_at <= contact_at` for every row.

### Temporal split

Quarters Q1-Q6, `training_cut = end of Q6 + 15d`. Train on contacts in Q1-Q4. Evaluate on Q6 contacts. Q5 is a purge gap so no train label window or lagged label overlaps the evaluation period. Splitting is by `contact_at`, never random; the report prints both date ranges and the maximum `label_known_at` in train (must be `<` first evaluation `contact_at`'s decision time; asserted).

### Fixed features

Exactly `interest`, `follow_up_due`, `coverage_gap` (feature_version `f1`, basis points). The model input is `f_bp / 10000.0`. No feature selection, no interaction terms, no tenant or provider identifiers.

### Training

`pipelines/ml/train.py`: `sklearn.linear_model.LogisticRegression(penalty="l2", C=1.0, solver="lbfgs", tol=1e-10, max_iter=1000, random_state=seed)`. scikit-learn and numpy live only in the `ml` uv dependency group; neither is installed in the Lambda image or imported by `tl_decision`. Run `uv run -m tl_pipelines.ml.train --seed 20260105 --out artifacts/lr.json`.

### Artifact schema

Compact JSON, schema `tl.model/ma1`, Pydantic model `ModelArtifact` in `tl_decision.model`:

```json
{
  "schema_version": "ma1",
  "model_version": "lr-3f9a1c2e",
  "feature_version": "f1",
  "features": ["interest", "follow_up_due", "coverage_gap"],
  "feature_scale": 10000,
  "intercept": -1.38412077,
  "coefficients": [2.17030612, 0.79211540, -0.48817934],
  "training": { "dataset_seed": 20260105, "training_cut": "2026-10-16T00:00:00Z",
                "train_range": ["2026-01-01T00:00:00Z", "2026-10-01T00:00:00Z"],
                "n_train": 5120, "positive_rate": 0.386, "sklearn": "1.7.x" },
  "digest": "sha256:..."
}
```

Coefficients are rounded to 8 decimals before hashing. `digest` is SHA-256 of canonical JSON (sorted keys, no whitespace, digest omitted); `model_version = "lr-" + digest[:8]`. The evaluator refuses an artifact whose digest does not verify. The artifact is stored in the repo under `packages/decision/models/` for the default and referenced by digest in `feature_flags`.

### One evaluator, batch and Lambda

```python
# tl_decision.model
def evaluate(artifact: ModelArtifact, features_bp: Mapping[str, int]) -> ModelScore: ...
class ModelScore(TypedDict):  # same schema in batch and Lambda
    model_version: str; probability: float; score: int            # score = round_half_up(100 * p)
    contributions: dict[str, float]                               # coefficient * (f_bp / 10000), log-odds
    intercept: float
```

`probability = 1 / (1 + exp(-(intercept + Σ contributions)))` using `math.exp` only. Per-feature log-odds contributions are returned and stored. The challenger is the one place floating point is permitted; it never feeds eligibility, rank or the integer baseline score. Batch (`tl_pipelines`) and `tl_scoring_lambda` both call `tl_decision.model.evaluate` with the identical request/response schema; the Lambda request gains an optional `shadow_model` block, the response gains `shadow` (never read by the decision path).

### Shadow mode, flag and rollback

`feature_flags` key `challenger`, per tenant, values `off | shadow`, default `off` (00); there is no `live` value in this release. The flag row also holds `model_version`/digest. In shadow, the scorer computes baseline normally, then `evaluate` for the challenger; the result is stored in the decision/snapshot row evidence under `shadow_model` (score, probability, contributions, `model_version`) and in the report, and is excluded from status, rank, reason codes, outbox and CRM payloads. Rollback is setting `challenger = off` (audited) or repointing `model_version` to the previous artifact; takes effect on the next evaluation with no deploy. An evaluator exception in shadow is caught, logged, recorded as `shadow_model.error`, and never alters the decision.

### Metrics report

`pipelines/ml/report.py` writes `docs/ml-report.md` and `artifacts/report.json` from the held-out Q6 set. Both models score the same eligible evaluation population (rows that baseline `ReadinessStatus` marks `eligible` under `v4`); the report states `n_eval`, `n_eligible`, positive rate, and `K`.

| Metric | Definition |
| --- | --- |
| precision@K | `K = 100` and `K = 10%` of `n_eligible`; top-K by score with ties broken by provider ID ascending, same rule as rank |
| PR-AUC | average precision over the full eligible set |
| Brier | challenger probabilities only, plus the constant train-base-rate reference; baseline score is not a probability and gets no Brier |
| Ablation | refit and evaluate with `coverage_gap` removed, and with each feature removed in turn; report PR-AUC and precision@K delta vs the full challenger; the artifact's per-feature contributions are summarized as mean absolute contribution |

The report also prints the baseline-vs-challenger comparison with bootstrap 95 percent intervals (1000 resamples, seed fixed), and the limitations below. Reported numbers are whatever the run produces; the doc makes no lift claim.

### Selection bias and generator assumptions

- Labels exist only for contacts that reps chose to make; real data would be biased toward providers already judged promising. The generator contacts providers uniformly at random, so it removes this bias and overstates how well the model transfers.
- The hidden `rapport` term creates unobserved confounding; coefficients on observed features are biased relative to the generator's true values by design.
- Features are independent Betas; real features correlate and are non-stationary.
- Evaluating on baseline-eligible rows conditions on a baseline decision, so the result describes ranking among eligible providers only.
- Synthetic results are a pipeline and method check, not evidence of business impact.

### Reproducibility

Same seed, same pinned library versions, same platform: byte-identical artifact. Across platforms the declared tolerance is `abs(Δcoefficient) <= 1e-6` and `abs(Δintercept) <= 1e-6`; `test_training_repro.py` compares two runs under that tolerance and the digest-after-rounding check on one platform.

## Read-only briefing

### Flow

Route (owned by doc 04: `POST /v1/decisions/{decision_id}/briefing`) in `tl_api`, read-only (no DB writes except an optional audit row of the outcome, no outbox). The server loads one existing decision under RLS for the caller's tenant, derives evidence, calls the provider at most once, validates, and renders.

```mermaid
sequenceDiagram
  participant B as Browser (rep)
  participant API as tl_api briefing service
  participant DB as PostgreSQL (RLS)
  participant M as Model provider
  B->>API: briefing request (decision_id)
  API->>DB: load decision + evidence (tenant from principal)
  DB-->>API: decision or not found
  API->>API: check flag briefing (off gives 403 feature_inactive, no model call), build Evidence set {ev_1..ev_n}
  alt no credential
    API->>API: deterministic summary (reason provider_unavailable)
  else credential present
    API->>M: prompt + one capability read_decision_evidence, deadline 2.0s total
    M->>API: tool call read_decision_evidence()
    API-->>M: evidence items for this decision only
    M-->>API: {"evidence_ids":[...],"focus":"..."}
    alt timeout, 5xx or exception
      API->>API: deterministic summary (provider_error or timeout)
    else schema invalid or output over limit
      API->>API: deterministic summary (invalid_schema)
    else any id not in server set, duplicates, or count over 5
      API->>API: deterministic summary (unknown_ids)
    else valid
      API->>API: render server-owned templates for selected ids
    end
  end
  API-->>B: {source: "model"|"fallback", fallback_reason, items:[template text + evidence refs]}
```

### Evidence set and capability

The server mints opaque IDs `ev_1..ev_n` from one decision's stored evidence: `status`, each `ReasonCode`, the three feature values with their window inputs, last qualifying touch, snapshot rank/score and `policy_version`. IDs are per-request and map server-side to evidence kinds; the model never sees tenant, provider or snapshot identifiers beyond display values in the items.

One typed capability, bound to the already-loaded decision (the model cannot pass a decision ID):

```json
{ "name": "read_decision_evidence", "description": "Return the evidence items for the current decision.",
  "input_schema": { "type": "object", "properties": {}, "additionalProperties": false } }
```

Final model output schema (`BriefingSelection`, Pydantic, `extra="forbid"`): `{"evidence_ids": [str, ...] (1..5, unique, pattern ^ev_[0-9]{1,2}$), "focus": "readiness"|"engagement"|"follow_up"}`.

### Bounds

| Bound | Value |
| --- | --- |
| Tool calls | 1 |
| Provider round trips | 2 |
| Input size | evidence items capped at 20, each text field 200 chars |
| Output tokens | 300; raw response body capped at 2 KiB |
| Overall deadline | 2.0 s monotonic, covering all provider round trips and validation (`asyncio.timeout(2.0)`); cancellation counts as timeout |
| Concurrency | one in-flight provider call per request; per-tenant rate limit from doc 04 |

### Validation, templates, fallback

Order: parse JSON, validate schema, check every ID is in the server-owned set and unique, enforce count. Only then render. Templates are server-owned strings keyed by evidence kind (e.g. `reason.COOLDOWN_ACTIVE`: "Contact is on cooldown until {until}."), filled from stored values; model text is never rendered. Deterministic fallback: the top 3 evidence items by fixed priority (reason codes in evaluation order, then feature values by weight, then last touch), rendered through the same templates, response `source = "fallback"` with `fallback_reason` in `provider_unavailable | provider_error | timeout | unknown_ids | invalid_schema`. Flag `briefing` off is not a fallback: the route returns `403 feature_inactive` (doc 04) and makes no model call. The fallback also serves the valid path's shape so the UI has one contract. Unknown decision, or decision outside the caller's tenant/territory scope: `404` with no model call.

### Flag and credential

`feature_flags` key `briefing`, per tenant, values `on | off`, default `off`, independent from `challenger`. The provider credential is read only by `tl_api` from its secret (env var `TL_BRIEFING_API_KEY`; AWS Secrets Manager in cloud); it is absent from Lambda, worker, browser bundle, logs and responses. With no credential the service always falls back; provider execution is optional in local development, and tests use a fake provider (`FakeProvider(mode=valid|timeout|bad_ids|bad_schema|error)`). The briefing code path has no access to the outbox, `policy_*` tables or any write session, enforced by constructing it with a read-only repository interface.

## Failure modes

| Failure | Outcome |
| --- | --- |
| Challenger artifact digest mismatch | shadow disabled for the process, error logged, decisions unaffected |
| Shadow evaluator exception | `shadow_model.error` recorded, baseline result unchanged |
| Provider timeout, 5xx, bad JSON, unknown or duplicate IDs | deterministic fallback with reason |
| Provider returns prose in IDs or injected instructions | schema or ID validation rejects; text never rendered |
| Credential missing | fallback, no outbound call |
| Flag `briefing` off | `403 feature_inactive`, no outbound call |
| Cross-tenant decision ID | `404`, no provider call |

## Acceptance mapping

| AC | Proof |
| --- | --- |
| AC-16 | `pipelines/tests/ml/test_training_repro.py` (same seed, tolerance 1e-6); `pipelines/tests/ml/test_temporal_split.py` (no immature label, no `features_known_at > contact_at`, train precedes eval with purge gap); `tests/e2e/test_evaluator_parity.py` (batch vs Lambda handler on 500 vectors, identical output); `tests/integration/test_shadow_no_effect.py` (v4 golden decisions and snapshot ranks byte-identical with `challenger` off vs shadow; no outbox rows); `docs/ml-report.md` committed with actual results and the limitations above |
| AC-17 | `tests/integration/test_briefing_fallback.py` (parametrized: unknown ID, out-of-scope ID, duplicate IDs, timeout via slow fake, invalid schema, oversized output, no credential; plus `::test_valid_path` with authorized synthetic evidence, `source = "model"`, templates only); `test_briefing_scope.py` (`t-south` decision from a `t-north` principal gets 404 and no provider call; flag off gives `403 feature_inactive`); `test_briefing_no_writes.py` (decisions, policy, outbox, CRM mock unchanged) |

## Open questions

- Resolved: route and flags (`challenger`, `briefing`) are registered in 00 and 04; `ma1` is registered in 00 (Schemas); the `shadow_model` evidence key and `ModelArtifact` class name are not yet in 00.
- Provider choice and model identifier for the optional briefing are left to implementation configuration.
