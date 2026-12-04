from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from tl_decision.policy import PolicyRules


def require_utc(*instants: datetime | None) -> None:
    for t in instants:
        if t is not None and (t.tzinfo is None or t.utcoffset() != timedelta(0)):
            raise ValueError("instants must be timezone-aware UTC")


class ReadinessStatus(StrEnum):
    eligible = "eligible"
    blocked = "blocked"
    needs_review = "needs_review"
    score_unavailable = "score_unavailable"


class ReasonCode(StrEnum):
    RESTRICTION_ACTIVE = "RESTRICTION_ACTIVE"
    FEED_STALE = "FEED_STALE"
    FEED_INCOMPLETE = "FEED_INCOMPLETE"
    EVIDENCE_MISSING = "EVIDENCE_MISSING"
    COOLDOWN_ACTIVE = "COOLDOWN_ACTIVE"
    SCORER_UNAVAILABLE = "SCORER_UNAVAILABLE"
    SCORER_TIMEOUT = "SCORER_TIMEOUT"


class Completeness(StrEnum):
    complete = "complete"
    incomplete = "incomplete"
    unknown = "unknown"


@dataclass(frozen=True, slots=True)
class EventRevision:
    event_id: str
    revision: int
    provider_id: int
    kind: str
    schema_version: int
    occurred_at: datetime | None
    known_at: datetime
    tombstone: bool = False
    plan_ref: str | None = None

    def __post_init__(self) -> None:
        require_utc(self.occurred_at, self.known_at)


@dataclass(frozen=True, slots=True)
class Restriction:
    restriction_id: str
    starts_at: datetime
    ends_at: datetime | None

    def __post_init__(self) -> None:
        require_utc(self.starts_at, self.ends_at)


@dataclass(frozen=True, slots=True)
class PlanAssignment:
    plan_id: str
    target_contacts: int
    valid_from: datetime
    valid_to: datetime | None

    def __post_init__(self) -> None:
        require_utc(self.valid_from, self.valid_to)
        if self.target_contacts < 1:
            raise ValueError("target_contacts must be >= 1")


@dataclass(frozen=True, slots=True)
class FeedState:
    completeness: Completeness
    last_validated_sync_at: datetime | None

    def __post_init__(self) -> None:
        require_utc(self.last_validated_sync_at)


@dataclass(frozen=True, slots=True)
class ProviderFacts:
    provider_id: int
    revisions: tuple[EventRevision, ...]
    restrictions: tuple[Restriction, ...]
    plan: PlanAssignment | None
    feed: FeedState


@dataclass(frozen=True, slots=True)
class EvaluationInput:
    tenant_id: str
    brand_id: str
    facts: ProviderFacts
    eval_time: datetime
    known_cut: datetime
    as_of: datetime
    policy: PolicyRules
    feature_version: str = "f1"
    model_version: str = "baseline-1"

    def __post_init__(self) -> None:
        require_utc(self.eval_time, self.known_cut, self.as_of)
        if (self.feature_version, self.model_version) != ("f1", "baseline-1"):
            raise ValueError("only f1 / baseline-1 are implemented")


@dataclass(frozen=True, slots=True)
class FeatureVector:
    interest_bp: int | None
    follow_up_due_bp: int | None
    coverage_gap_bp: int | None


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    kind: str
    event_id: str
    revision: int
    occurred_at: datetime
    known_at: datetime


@dataclass(frozen=True, slots=True)
class EvidenceCoverage:
    inbound_n: int
    outreach_n: int
    plan_outreach_n: int
    plan_target: int | None
    window_start: datetime
    window_end: datetime


@dataclass(frozen=True, slots=True)
class Readiness:
    status: ReadinessStatus
    reason_codes: tuple[ReasonCode, ...]
    evidence_refs: tuple[EvidenceRef, ...]
    reevaluate_at: datetime | None


@dataclass(frozen=True, slots=True)
class Contribution:
    feature: str
    weight_bp: int
    value_bp: int
    micro: int


@dataclass(frozen=True, slots=True)
class ScoreBreakdown:
    contributions: tuple[Contribution, Contribution, Contribution]
    raw_micro: int
    index: int


@dataclass(frozen=True, slots=True)
class Versions:
    feature_version: str
    decision_version: str
    model_version: str
    policy_checksum: str
    schema_version: int


@dataclass(frozen=True, slots=True)
class Evaluation:
    readiness: Readiness
    features: FeatureVector
    coverage: EvidenceCoverage
    breakdown: ScoreBreakdown | None
    versions: Versions


@dataclass(frozen=True, slots=True)
class RankedRow:
    provider_id: int
    status: ReadinessStatus
    index: int | None
    rank: int | None = None
