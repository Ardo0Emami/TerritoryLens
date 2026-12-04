# 03 · Decision core and golden scenario

## Purpose

Defines `tl_decision` (`packages/decision`): the pure, deterministic library that turns events, state and policy into features, readiness, score and rank, plus the golden fixture that proves it. Everything here is stdlib Python with explicit time inputs. Callers (API, worker, Lambda, simulation) never re-implement any rule in this doc.

## Scope / non-goals

In scope: types, feature contract `f1`, evaluator, `baseline-1` scorer, ranking, policy rule schema/checksum, revision resolution, the full golden fixture and the AC-01/AC-03 oracle tables. Out of scope: persistence (doc 02), HTTP (04), authorization (04/06), snapshot publication (08), challenger model (10), simulation orchestration (09). `SCORER_UNAVAILABLE` and `SCORER_TIMEOUT` exist as `ReasonCode` members but the evaluator never emits them; the service layer builds that result with `score_unavailable_result()`.

## Module layout

```
packages/decision/src/tl_decision/
  types.py      enums + frozen dataclasses (below)
  rounding.py   round_half_up(n, d)
  replay.py     resolve_events(revisions, known_cut) -> list[Event]
  features.py   compute_features(...)  contract f1
  readiness.py  evaluate_readiness(...)  restriction -> feed -> evidence -> cooldown
  scoring.py    score_baseline(features) -> ScoreBreakdown   (model_version "baseline-1")
  ranking.py    rank_rows(rows) -> list[RankedRow]
  policy.py     PolicyRules, validate_rules, canonical_json, checksum
  evaluate.py   evaluate(EvaluationInput) -> Evaluation   (the one entry point)
  errors.py     InvalidFeatureError, InvalidEventError, ConflictingRevisionError, InvalidPolicyError
packages/decision/tests/   oracle tests (this doc), property tests, golden replay vs tests/fixtures/golden.yaml
```

No module imports `datetime.now`, `time`, `random`, `os`, `socket`. A lint test greps for them.

## Typed inputs and outputs

All dataclasses are `frozen=True, slots=True`. Instants are timezone-aware UTC `datetime`; naive datetimes raise `ValueError`.

```python
class ReadinessStatus(StrEnum):  eligible; blocked; needs_review; score_unavailable
class ReasonCode(StrEnum):       RESTRICTION_ACTIVE; FEED_STALE; FEED_INCOMPLETE; EVIDENCE_MISSING;
                                 COOLDOWN_ACTIVE; SCORER_UNAVAILABLE; SCORER_TIMEOUT
class Completeness(StrEnum):     complete; incomplete; unknown

@dataclass EventRevision:  event_id: str; revision: int; provider_id: int; kind: str; schema_version: int
                           occurred_at: datetime | None; known_at: datetime; tombstone: bool = False
                           plan_ref: str | None = None
@dataclass Restriction:    restriction_id: str; starts_at: datetime; ends_at: datetime | None
@dataclass PlanAssignment: plan_id: str; target_contacts: int; valid_from: datetime; valid_to: datetime | None
@dataclass FeedState:      completeness: Completeness; last_validated_sync_at: datetime | None
@dataclass ProviderFacts:  provider_id: int; revisions: tuple[EventRevision, ...]
                           restrictions: tuple[Restriction, ...]; plan: PlanAssignment | None; feed: FeedState

@dataclass EvaluationInput:
    tenant_id: str; brand_id: str
    facts: ProviderFacts
    eval_time: datetime      # readiness clock: cooldown, restriction, freshness age
    known_cut: datetime      # visibility: only revisions with known_at <= known_cut exist
    as_of: datetime          # feature window anchor: [as_of - 14d, as_of)
    policy: PolicyRules; feature_version: str = "f1"; model_version: str = "baseline-1"

@dataclass FeatureVector:    interest_bp: int | None; follow_up_due_bp: int | None; coverage_gap_bp: int | None
                             # each 0..10000 or None (missing); None only when status cannot be eligible
@dataclass EvidenceRef:      kind: str; event_id: str; revision: int; occurred_at: datetime; known_at: datetime
@dataclass EvidenceCoverage: inbound_n: int; outreach_n: int; plan_outreach_n: int; plan_target: int | None
                             window_start: datetime; window_end: datetime
@dataclass Readiness:        status; reason_codes: tuple[ReasonCode, ...]; evidence_refs: tuple[EvidenceRef, ...]
                             reevaluate_at: datetime | None
@dataclass Contribution:     feature: str; weight_bp: int; value_bp: int; micro: int   # micro = weight_bp * value_bp
@dataclass ScoreBreakdown:   contributions: tuple[Contribution, Contribution, Contribution]
                             raw_micro: int        # sum of micro; index points x 1_000_000, exact
                             index: int            # round_half_up(raw_micro, 1_000_000), 0..100
@dataclass Evaluation:       readiness: Readiness; features: FeatureVector; coverage: EvidenceCoverage
                             breakdown: ScoreBreakdown | None   # None unless status == eligible
                             versions: Versions                  # feature/decision("d1")/policy/model/schema
```

Rules: `breakdown` is present only for `eligible`; contributions are stored and exposed separately from `index`; `index` is never an input to anything except ranking. `eligible` with `index == 0` is valid. The decision version is the constant `d1`; any change to evaluator order, reason semantics or rounding bumps it.

## Revision resolution (`replay.py`)

Order is fixed: (1) drop revisions with `known_at > known_cut`; (2) per `(event_id, revision)` identical payloads collapse to one, differing payloads raise `ConflictingRevisionError` (ingestion surfaces it, doc 07); (3) per `event_id` keep the highest `revision` (source revision, not arrival order); (4) drop events whose kept revision is a tombstone; (5) a non-tombstone revision with `occurred_at is None` raises `InvalidEventError` (ingestion quarantines such records before they reach here). Only then is `occurred_at` compared to the window. A correction can therefore move an event across the window edge in either direction, and a tombstone known after the cut does not hide the event.

## Feature contract f1

| Item | Rule |
| --- | --- |
| Window | `occurred_at` in `[as_of - 14d, as_of)`: lower bound included, upper excluded |
| Qualifying kinds | `inbound_response` (interest); `outreach_completed` (follow-up; plan target when `plan_ref` matches); `digital_touch` (cooldown only, never a feature input). All other kinds ignored |
| Plan reference rule | An `outreach_completed` counts toward the plan target only if `plan_ref == plan.plan_id` and the plan assignment is valid at `as_of`. Outreach with null or different `plan_ref` counts for follow-up only |
| interest | `n_in = count(inbound_response in window)`; `min(n_in, 5) / 5` |
| follow_up_due | last = max `occurred_at` of `outreach_completed` in window; `min(elapsed, 7d) / 7d`, `elapsed = as_of - last`. No such outreach and `completeness == complete` -> `1` (10000). No outreach and completeness not `complete` -> not computed, see below |
| coverage_gap | `unmet = max(0, target - n_plan_out)`; `unmet / target`, `target = plan.target_contacts` (4 in the fixture). No plan assignment valid at `as_of` -> missing |
| Quantization | `bp = round_half_up(num * 10000, den)`, then clamp to `[0, 10000]`; time arithmetic in integer microseconds; no floats anywhere |
| Missing vs observed zero | Observed zero: complete feed, zero qualifying events -> `interest_bp = 0`. Missing: no plan assignment -> `coverage_gap` missing -> `EVIDENCE_MISSING`. Unknown or incomplete completeness never yields observed zero or the follow-up `1` rule |
| Completeness | `unknown` or `incomplete` -> `needs_review` with `FEED_INCOMPLETE` (feed stage, before any feature is trusted) |

Feature values are validated on entry to `score_baseline`: `type(v) is int` (bool and float rejected) and `0 <= v <= 10000`, else `InvalidFeatureError`.

## Evaluator order (`readiness.py`)

Short-circuit at the first failing stage; a stage may emit several codes.

1. Restriction: any restriction with `starts_at <= eval_time` and (`ends_at is None` or `eval_time < ends_at`) -> `blocked`, `[RESTRICTION_ACTIVE]`, `reevaluate_at = ends_at` (null if open-ended). Runs even when feed freshness or completeness is unknown.
2. Feed: `completeness != complete` -> `FEED_INCOMPLETE`; `last_validated_sync_at is None` or `eval_time - last_validated_sync_at > freshness_max_age_minutes` -> `FEED_STALE` (age exactly equal is fresh). Either -> `needs_review`, `reevaluate_at = null`.
3. Evidence: plan missing -> `needs_review`, `[EVIDENCE_MISSING]`, `reevaluate_at = null`.
4. Cooldown: among resolved `digital_touch` events with `occurred_at <= eval_time`, take the latest `occurred_at`; `until = occurred_at + cooldown_hours`. `eval_time < until` -> `blocked`, `[COOLDOWN_ACTIVE]`, `reevaluate_at = until`, evidence = that touch. `eval_time == until` is eligible.
5. Otherwise `eligible`, `reevaluate_at = null`, score computed.

`eval_time` and `known_cut` are independent: a touch is usable only if `known_at <= known_cut` and `occurred_at <= eval_time`. Freshness age uses the latest validated sync with `validated_at <= known_cut` (chosen by the caller from `feed_checkpoints`).

## Scoring (`baseline-1`) and rounding

```python
def round_half_up(n: int, d: int) -> int:      # n >= 0, d > 0, integers only
    return (2 * n + d) // (2 * d)
WEIGHTS_BP = {"interest": 5000, "follow_up_due": 3500, "coverage_gap": 1500}   # sum 10000
raw_micro = sum(w * v for w, v in ...)         # exact; 1_000_000 micro = 1 index point
index = round_half_up(raw_micro, 1_000_000)
```

Checks: `round_half_up(72_500_000, 1_000_000) = (145_000_000 + 1_000_000) // 2_000_000 = 73`; `round_half_up(72_499_999, 1_000_000) = (144_999_998 + 1_000_000) // 2_000_000 = 72`.

## Ranking (`ranking.py`)

Inclusion: only `eligible` rows are ranked (rank starts at 1, dense, no gaps). `blocked`, `needs_review`, `score_unavailable` rows are listed unranked (`rank = null`) with their reason codes. Order: `index` descending, then `provider_id` ascending (integer compare). Ranking is per territory in snapshots (doc 08) and per brand population in simulations (doc 09). Input order must not matter (property test shuffles).

## Policy rules, canonical JSON, checksum (`policy.py`)

```json
{"schema_version": 1, "cooldown_hours": 48, "freshness_max_age_minutes": 1440}
```

| Field | Type / range |
| --- | --- |
| `schema_version` | integer, must be `1` |
| `cooldown_hours` | integer 0..720 |
| `freshness_max_age_minutes` | integer 1..10080 |

Unknown keys, missing keys, floats, booleans and out-of-range values raise `InvalidPolicyError`. Canonical form: `json.dumps(rules, sort_keys=True, separators=(",", ":"), ensure_ascii=True)` encoded UTF-8. Checksum: `"sha256:" + sha256(canonical_bytes).hexdigest()`. Weights and feature thresholds are not policy; they belong to `baseline-1` and `f1`.

| Version | Canonical JSON | Checksum |
| --- | --- | --- |
| v4 | `{"cooldown_hours":48,"freshness_max_age_minutes":1440,"schema_version":1}` | `sha256:db44e5de3e97a3c5fbc6db61ef8b62e979556b76fe46c5fb29ea5ba081492acb` |
| v5 | `{"cooldown_hours":72,"freshness_max_age_minutes":1440,"schema_version":1}` | `sha256:c1717a5220cf9a4576e74de3f3b9b8c5bff10438d0d70dd38d01f27f826380f8` |

## Golden fixture

Source file `tests/fixtures/golden.yaml` is generated from these tables; the tables win. Weekly snapshot: `as_of = known_cut = eval_time = 2026-01-05T12:00:00Z` (Monday), policy v4, `baseline-1`, `f1`. Window `[2025-12-22T12:00Z, 2026-01-05T12:00Z)`. Every plan assignment is `PLAN-7` (north) or `PLAN-S1` (south), `target_contacts = 4`, valid from `2025-10-01`. Unless stated, `known_at = occurred_at + 5 min`.

### Tenants, brands, territories

| Tenant | Brand | Territory | Providers in territory |
| --- | --- | --- | --- |
| `t-north` | `br-north` | `north-1` | 1008, 1015, 1042, 1051, 1063, 1077, 1090, 1099, 1120 |
| `t-north` | `br-north` | `north-2` | 2001, 2002 |
| `t-south` | `br-south` | `south-1` | 1008, 1042 |
| `t-south` | `br-south` | `south-2` | 1700 |

Provider IDs 1008 and 1042 exist in both tenants as different providers (key is `(tenant_id, provider_id)`). Each tenant has its own pointer starting at v4.

### Feed checkpoints (both tenants identical)

Validated syncs, all `complete`: Mon 2026-01-05T11:30Z, Tue 2026-01-06T10:10Z, Thu 2026-01-08T09:30Z, Fri 2026-01-09T09:30Z. `freshness_max_age_minutes = 1440`.

### Features and hand-calculated scores, `t-north`

`micro` = weight x feature. Weights 5000 / 3500 / 1500.

| Territory | Provider | Basis | interest | follow_up_due | coverage_gap | c_interest | c_follow | c_gap | raw_micro | Score | Status | Rank |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| north-1 | 1008 | 4 in; no outreach (complete) ->1; 0 plan | 8000 | 10000 | 10000 | 40,000,000 | 35,000,000 | 15,000,000 | 90,000,000 | 90 | eligible | 1 |
| north-1 | 1015 | 3 in; no outreach ->1; 0 plan | 6000 | 10000 | 10000 | 30,000,000 | 35,000,000 | 15,000,000 | 80,000,000 | 80 | eligible | 2 |
| north-1 | **1042** | 4 in; outreach 3.5d ago; 0 plan | 8000 | 5000 | 10000 | 40,000,000 | 17,500,000 | 15,000,000 | 72,500,000 | **73** | eligible | **3** |
| north-1 | 1077 | 3 in; outreach 5d14h24m ago; 0 plan | 6000 | 8000 | 10000 | 30,000,000 | 28,000,000 | 15,000,000 | 73,000,000 | 73 | eligible | 4 (tie, higher ID) |
| north-1 | 1090 | window edges, see events | 4000 | 10000 | 10000 | 20,000,000 | 35,000,000 | 15,000,000 | 70,000,000 | 70 | eligible | 5 |
| north-1 | 1120 | revisions, see events | 2000 | 10000 | 10000 | 10,000,000 | 35,000,000 | 15,000,000 | 60,000,000 | 60 | eligible | 6 |
| north-1 | 1099 | 0 in; 4 plan outreach, last 1 s ago | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | eligible | 7 |
| north-1 | 1051 | restriction `r-1051` open-ended | n/a | n/a | n/a | | | | | | blocked `RESTRICTION_ACTIVE` | null |
| north-1 | 1063 | no plan assignment | 0 | 10000 | missing | | | | | | needs_review `EVIDENCE_MISSING` | null |
| north-2 | 2001 | no events (complete: observed zero) | 0 | 10000 | 10000 | 0 | 35,000,000 | 15,000,000 | 50,000,000 | 50 | eligible | 1 |
| north-2 | 2002 | restriction `r-2002` open-ended | n/a | n/a | n/a | | | | | | blocked `RESTRICTION_ACTIVE` | null |

Hand checks. 1042: `4/5 = 0.8 -> 8000`; elapsed `3.5 d = 302,400 s`, `302,400 x 10000 / 604,800 = 5000`; plan unmet `(4 - 0)/4 = 1 -> 10000`; `40,000,000 + 17,500,000 + 15,000,000 = 72,500,000 -> 72.5 -> 73`. 1077: elapsed `5 d 14 h 24 min = 483,840 s`, `483,840 x 10000 / 604,800 = 8000` exactly; `30,000,000 + 28,000,000 + 15,000,000 = 73,000,000 -> 73.0 -> 73`; ties with 1042 by a different path, `1042 < 1077` so 1042 ranks first. 1008: `4/5 -> 8000`, no outreach in a complete feed -> follow-up 10000, `5000 x 8000 = 40,000,000`. 1015: `3/5 = 6000`. 1090: `2/5 = 4000`; its outreach at exactly `as_of - 14 d` gives `1,209,600 s / 604,800 s = 2.0 -> clamp 10000`. 1120: one counted inbound `1/5 = 2000`. 1099: last outreach 1 s before `as_of`: `1 x 10000 / 604,800 = 0.0165 -> 0`; plan outreach `4 = target` -> unmet 0 -> 0; no inbound, complete feed -> observed zero 0. 2001: zero events is observed zero because the feed is complete. Ranked list north-1: 1008, 1015, 1042, 1077, 1090, 1120, 1099 (7 ranked of 9 providers).

### Features and scores, `t-south`

| Territory | Provider | Basis | interest | follow_up_due | coverage_gap | c_interest | c_follow | c_gap | raw_micro | Score | Rank |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| south-1 | 1042 | 5 in; outreach 1 d ago with `plan_ref=PLAN-S1`; 1 plan of 4 | 10000 | 1429 | 7500 | 50,000,000 | 5,001,500 | 11,250,000 | 66,251,500 | 66 | 1 |
| south-1 | 1008 | no events | 0 | 10000 | 10000 | 0 | 35,000,000 | 15,000,000 | 50,000,000 | 50 | 2 |
| south-2 | 1700 | no events | 0 | 10000 | 10000 | 0 | 35,000,000 | 15,000,000 | 50,000,000 | 50 | 1 |

South 1042: `86,400 x 10000 / 604,800 = 1428.57 -> 1429`; `3500 x 1429 = 5,001,500`; `(4 - 1)/4 = 7500`; `66,251,500 -> 66.25 -> 66`. South has no digital touch, so south 1042 stays eligible at every Tuesday-Friday cut (tenant isolation check).

### Event list (revisions)

`known_at` is `+5m` unless shown. All kinds are `inbound_response` (in) or `outreach_completed` (out) unless noted. `Counted` is the f1 result at the Monday snapshot.

| Event ID | Rev | Tenant / provider | Kind | plan_ref | occurred_at | known_at | Tombstone | Counted |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| e-1042-1 | 1 | north 1042 | in | | 2025-12-29T09:00Z | +5m | no | yes |
| e-1042-2 | 1 | north 1042 | in | | 2025-12-31T09:00Z | +5m | no | yes |
| e-1042-3 | 1 | north 1042 | in | | 2026-01-02T09:00Z | +5m | no | yes |
| e-1042-4 | 1 | north 1042 | in | | 2026-01-04T09:00Z | +5m | no | yes |
| e-1042-5 | 1 | north 1042 | out | null | 2026-01-02T00:00Z | +5m | no | yes (3.5 d) |
| e-1042-dt1 | 1 | north 1042 | digital_touch | | **2026-01-06T10:00Z** | **2026-01-06T10:10Z** | no | after snapshot |
| e-1008-1..4 | 1 | north 1008 | in | | 2025-12-24, 12-27, 12-30, 2026-01-02, each T09:00Z | +5m | no | yes (4) |
| e-1015-1..3 | 1 | north 1015 | in | | 2025-12-26, 12-30, 2026-01-03, each T09:00Z | +5m | no | yes (3) |
| e-1077-1..3 | 1 | north 1077 | in | | 2025-12-28, 12-31, 2026-01-03, each T09:00Z | +5m | no | yes (3) |
| e-1077-4 | 1 | north 1077 | out | null | 2025-12-30T21:36Z | +5m | no | yes (5 d 14 h 24 min) |
| e-1090-1 | 1 | north 1090 | in | | 2025-12-22T11:59:59Z | +5m | no | no (below lower edge) |
| e-1090-2 | 1 | north 1090 | in | | 2025-12-22T12:00:00Z | +5m | no | yes (lower edge included) |
| e-1090-3 | 1 | north 1090 | in | | 2026-01-03T09:00Z | +5m | no | yes |
| e-1090-4 | 1 | north 1090 | in | | 2026-01-05T12:00:00Z | 2026-01-05T12:00:00Z | no | no (upper edge excluded) |
| e-1090-5 | 1 | north 1090 | out | null | 2025-12-22T12:00:00Z | +5m | no | yes (14 d, clamped) |
| e-1120-a | 1 | north 1120 | in | | 2026-01-02T10:00Z | +5m | no | superseded |
| e-1120-a | 2 | north 1120 | in | | 2026-01-02T10:00Z | 2026-01-04T08:00Z | **yes** | suppressed |
| e-1120-b | 1 | north 1120 | in | | 2025-12-21T10:00Z | +5m | no | superseded (outside) |
| e-1120-b | 2 | north 1120 | in | | 2025-12-23T10:00Z | 2026-01-02T09:00Z | no | yes (correction moves in) |
| e-1099-1..3 | 1 | north 1099 | out | PLAN-7 | 2025-12-24, 12-28, 2026-01-02, each T09:00Z | +5m | no | yes |
| e-1099-4 | 1 | north 1099 | out | PLAN-7 | 2026-01-05T11:59:59Z | 2026-01-05T12:00:00Z | no | yes (known_at == cut, visible) |
| e-s1042-1..5 | 1 | south 1042 | in | | 2025-12-24, 12-27, 12-30, 2026-01-02, 2026-01-04, each T09:00Z | +5m | no | yes (5) |
| e-s1042-6 | 1 | south 1042 | out | PLAN-S1 | 2026-01-04T12:00Z | +5m | no | yes (1 d) |

Restrictions: `r-1051` (north 1051) and `r-2002` (north 2002), `starts_at 2025-12-01T00:00Z`, `ends_at null`. 1063 has no `plan_assignments` row. All other providers have one.

### Stale-source case

Cut `2026-01-07T12:00:00Z` (Wednesday), `t-north`, `eval_time = known_cut`. Latest validated sync <= cut is Tue 10:10Z; age `25 h 50 min = 1550 min > 1440` -> `FEED_STALE`. Expected: 1042 `needs_review [FEED_STALE]`, `reevaluate_at = null` (stage 2 precedes the cooldown, which is still active until Thursday), 1063 `needs_review [FEED_STALE]` (stage 3 not reached), 1051 and 2002 `blocked [RESTRICTION_ACTIVE]` (stage 1 precedes feed). The stored Monday rank 3 / score 73 remains visible. The Thu 09:30 sync restores freshness.

### Mon to Fri timeline, provider 1042 in `t-north`

```mermaid
timeline
    title Provider 1042 (t-north), weekly snapshot rank 3, score 73 kept throughout
    Mon 01-05 12:00 : snapshot v4 : eligible, rank 3, score 73
    Tue 01-06 10:00 : digital touch occurs (known 10:10)
    Tue 10:05 : cut before known_at : touch invisible : eligible
    Tue 10:15 : v4 : blocked COOLDOWN_ACTIVE, evidence e-1042-dt1, reevaluate_at Thu 10:00
    Wed 01-07 12:00 : stale source case : needs_review FEED_STALE
    Thu 01-08 10:00 : v4 boundary : eligible
    Thu 11:00 : v4 eligible : v5 blocked until Fri 10:00 : publish v5 after v4 preview
    Fri 01-09 10:00 : v5 boundary : eligible, preview and prioritize allowed
```

| Cut (`eval_time = known_cut`) | Policy | Latest sync (age) | Touch visible | Status | Reason | `reevaluate_at` | Snapshot rank / score |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Mon 2026-01-05T12:00Z | v4 | Mon 11:30 (30 min) | no touch | eligible | | | 3 / 73 |
| Tue 2026-01-06T10:05Z | v4 | Mon 11:30 (1355 min) | no (`known_at` 10:10 > cut) | eligible | | | 3 / 73 |
| Tue 2026-01-06T10:15Z | v4 | Tue 10:10 (5 min) | yes | blocked | `COOLDOWN_ACTIVE` | 2026-01-08T10:00Z | 3 / 73 |
| Wed 2026-01-07T12:00Z | v4 | Tue 10:10 (1550 min) | yes | needs_review | `FEED_STALE` | null | 3 / 73 |
| Thu 2026-01-08T10:00Z | v4 | Thu 09:30 (30 min) | yes | eligible (`eval_time == until`) | | | 3 / 73 |
| Thu 2026-01-08T11:00Z | v4 | Thu 09:30 (90 min) | yes | eligible | | | 3 / 73 |
| Thu 2026-01-08T11:00Z | v5 | Thu 09:30 (90 min) | yes | blocked | `COOLDOWN_ACTIVE` | 2026-01-09T10:00Z | 3 / 73 |
| Fri 2026-01-09T09:59:59Z | v5 | Fri 09:30 (29 min) | yes | blocked | `COOLDOWN_ACTIVE` | 2026-01-09T10:00Z | 3 / 73 |
| Fri 2026-01-09T10:00Z | v5 | Fri 09:30 (30 min) | yes | eligible | | | 3 / 73 |
| Fri 2026-01-09T10:01Z | v5 | Fri 09:30 (31 min) | yes | eligible | | | 3 / 73 |

Cooldown arithmetic: `Tue 01-06 10:00 + 48 h = Thu 01-08 10:00`; `+ 72 h = Fri 01-09 10:00`. Previews and simulations at these cuts use `as_of = 2026-01-05T12:00Z` (the snapshot window), so features and score stay 8000 / 5000 / 10000 and 73; only readiness moves with `eval_time`. Freshness is valid at every cooldown row (all ages <= 1440).

## Oracle tests (independent of the implementation)

Expected values are literals computed by hand here; the rounding oracle recomputes with `fractions.Fraction` (`floor(Fraction(raw, 10**6) + Fraction(1, 2))`) and must agree with `round_half_up` over a randomized range.

### AC-01

| # | Case | Input | Expected |
| --- | --- | --- | --- |
| 1 | Half rounds up | features 8000/5000/10000 | `raw_micro 72_500_000`, index 73 |
| 2 | Just below half | `round_half_up(72_499_999, 10**6)` | 72 |
| 3 | Zero is eligible | features 0/0/0, readiness clear | eligible, index 0, breakdown present |
| 4 | Maximum | 10000/10000/10000 | `raw_micro 100_000_000`, index 100 |
| 5 | Contributions separate | case 1 | micro `40_000_000 / 17_500_000 / 15_000_000`; index is not their input |
| 6 | Invalid range | interest 10001; follow_up -1; coverage 10000.0; interest `True` | `InvalidFeatureError` each |
| 7 | Tie | rows (1077, 73) and (1042, 73), any input order | 1042 rank 3, 1077 rank 4 |
| 8 | Order | scores 73/90/80/73 for ids 1077/1008/1015/1042 | 1008, 1015, 1042, 1077 |
| 9 | Unranked | blocked and needs_review rows among eligible | unranked, rank null, ranks of the rest dense |
| 10 | Restriction precedence | restriction active, feed `unknown`, touch in cooldown | `blocked [RESTRICTION_ACTIVE]` only |
| 11 | Restriction ended | `eval_time == ends_at` | not restricted |
| 12 | Unknown completeness | feed `unknown`, no restriction | `needs_review [FEED_INCOMPLETE]` |
| 13 | Incomplete | feed `incomplete` | `needs_review [FEED_INCOMPLETE]` |
| 14 | Stale boundary | age 1440 min / 1441 min | eligible / `needs_review [FEED_STALE]` |
| 15 | Stale beats cooldown | stale feed, touch in cooldown | `needs_review [FEED_STALE]` |
| 16 | Missing plan | no plan assignment, complete feed | `needs_review [EVIDENCE_MISSING]`, `coverage_gap` missing |
| 17 | Just before cooldown end | touch 10:00, 48 h, `eval_time = Thu 09:59:59.999999` | `blocked`, `reevaluate_at = Thu 10:00` |
| 18 | Exact boundary | `eval_time = Thu 10:00:00` | eligible |
| 19 | Just after | `eval_time = Thu 10:00:00.000001` | eligible |
| 20 | Touch unknown at cut | touch `known_at` 10:10, `known_cut` 10:05 | ignored, eligible |
| 21 | Touch after eval_time | `occurred_at > eval_time`, known | ignored |
| 22 | Latest touch wins | touches Mon 08:00 and Tue 10:00 | `until` from Tue 10:00 |
| 23 | Golden provider | 1042 facts, Tue 10:15, v4 | blocked, evidence `e-1042-dt1`, `reevaluate_at 2026-01-08T10:00Z` |
| 24 | Naive datetime | `eval_time` without tzinfo | `ValueError` |

### AC-03

| # | Case | Input | Expected |
| --- | --- | --- | --- |
| 1 | Lower edge in | inbound at `as_of - 14d` | counted |
| 2 | Below lower edge | inbound at `as_of - 14d - 1us` (e-1090-1) | not counted |
| 3 | Last instant in | inbound at `as_of - 1us` | counted |
| 4 | Upper edge out | inbound at `as_of` (e-1090-4) | not counted |
| 5 | Visibility at cut | `known_at == known_cut` / `known_cut + 1us` (e-1099-4) | visible / invisible |
| 6 | Late-known replay | 1042 + inbound occurred 2026-01-04T18:00Z, `known_at` 2026-01-05T12:00:01Z | cut 12:00:00 -> 8000, score 73; cut 12:00:01 -> interest 10000, `raw 82_500_000`, score 83 |
| 7 | Correction in | e-1120-b rev 2 at cut >= 2026-01-02T09:00Z; cut 2026-01-02T08:00Z | counted; rev 1 only, outside window, not counted |
| 8 | Correction out | event inside, rev 2 moves `occurred_at` before lower edge | not counted after the cut where rev 2 is known |
| 9 | Tombstone | e-1120-a at cut >= 2026-01-04T08:00Z; cut 2026-01-04T07:59Z | suppressed; counted |
| 10 | Newest revision by number | rev 2 arrives (`known_at`) before rev 1 | rev 2 chosen |
| 11 | Duplicate delivery | identical `(event_id, revision)` twice | counted once |
| 12 | Conflicting payload | same `(event_id, revision)`, different `occurred_at` | `ConflictingRevisionError` |
| 13 | Missing timestamp | non-tombstone with `occurred_at None` | `InvalidEventError` |
| 14 | Observed zero | complete feed, no inbound | `interest_bp 0`, eligible (2001) |
| 15 | Follow-up 1 rule | complete feed, no outreach in window | `follow_up_due_bp 10000` (1008) |
| 16 | No inference when unknown | feed `unknown`, no outreach | `needs_review [FEED_INCOMPLETE]`, no follow-up value |
| 17 | Plan reference | outreach with `plan_ref` null / other plan | counts for follow-up, not plan target (1042: target unmet 4) |
| 18 | Plan reference matches | `plan_ref == PLAN-7` x4 | `coverage_gap_bp 0` (1099) |
| 19 | Clamp | outreach 14 d ago (1090); 5 plan outreach | follow-up 10000; unmet 0 |
| 20 | Fixture population | resolve and evaluate all `t-north`, `t-south` | tables above; 1090 interest 4000, 1120 interest 2000 |

## Failure modes

| Failure | Behavior |
| --- | --- |
| Naive or non-UTC datetime | `ValueError`; never coerced |
| Out-of-range or non-int feature | `InvalidFeatureError`; no score |
| Conflicting revision payload | `ConflictingRevisionError`, caller quarantines and surfaces |
| Missing `occurred_at` | `InvalidEventError`; ingestion quarantines before evaluation |
| Invalid policy JSON | `InvalidPolicyError`; draft cannot be saved or published |
| Scorer timeout/unavailable | produced outside the core as `score_unavailable` with `SCORER_TIMEOUT`/`SCORER_UNAVAILABLE`; historical rank and evidence stay visible |
| Feed unknown | `needs_review`, never default zero |

## Acceptance mapping

| AC | Proven by |
| --- | --- |
| AC-01 | `packages/decision/tests/test_scoring_oracle.py` (rows 1-9: rounding, ties, ordering, plus Fraction oracle and shuffle property), `test_readiness.py` (rows 6, 10-16, 20-24), `test_cooldown_boundary.py` (rows 17-19) |
| AC-02 (core part) | `tests/integration/test_golden_cuts.py` asserts, at the two Tuesday cuts (10:05Z and 10:15Z) and the rest of the Mon to Fri table, the snapshot and typed-preview rank, status, evidence ID (`e-1042-dt1`) and `reevaluate_at` against `golden.yaml`; `tests/integration/test_stale_feed_preview.py` covers the stale-source case; Playwright flow in doc 05 |
| AC-03 | `packages/decision/tests/test_window.py` (table above) and `tests/integration/test_event_revisions.py` (DB visibility, doc 02); `tests/pipelines/test_features_golden.py` (engine side, doc 08) |

## Open questions

None open: `as_of` on previews and the event kinds and `Completeness` enum are registered in 00, 02 and 04.
