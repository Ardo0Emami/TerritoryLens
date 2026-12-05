import re
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SnapshotMeta(BaseModel):
    id: str
    ref: str
    as_of: datetime
    policy_version: str
    model_version: str
    generation: int


class CurrentReadiness(BaseModel):
    status: str
    reasons: list[str]
    evaluated_at: datetime
    until: datetime | None
    source: Literal["recorded"]


class RecommendationItem(BaseModel):
    rank: int
    provider_id: int
    name: str | None
    specialty: str | None
    score: int
    current_readiness: CurrentReadiness | None


class RecommendationList(BaseModel):
    snapshot: SnapshotMeta
    items: list[RecommendationItem]
    next_cursor: str | None
    limit: int


class Evidence(BaseModel):
    id: str
    label: str
    kind: str
    occurred_at: datetime
    known_at: datetime
    source: str


class Contribution(BaseModel):
    feature: str
    feature_bp: int
    weight_bp: int
    weighted: int


class Versions(BaseModel):
    policy_version: str
    model_version: str
    feature_version: str
    decision_version: str


class ProviderRef(BaseModel):
    id: int
    name: str | None
    specialty: str | None


class DetailSnapshot(BaseModel):
    as_of: datetime
    policy_version: str
    feature_version: str
    decision_version: str
    model_version: str
    generation: int


class Coverage(BaseModel):
    window_start: datetime
    window_end: datetime
    complete: bool


class LatestReadiness(BaseModel):
    status: str
    reasons: list[str]
    recorded_at: datetime
    policy_version: str


class DeliveryRef(BaseModel):
    decision_id: str
    state: Literal["pending", "synced", "deferred", "failed", "unknown"]
    updated_at: datetime


class RecommendationDetail(BaseModel):
    provider: ProviderRef
    snapshot: DetailSnapshot
    rank: int | None
    score: int | None
    contributions: list[Contribution]
    evidence: list[Evidence]
    coverage: Coverage
    latest_readiness: LatestReadiness | None
    delivery: DeliveryRef | None = None  # latest decision for this provider, if any
    as_of_notice: Literal["historical"] = "historical"


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    territory_id: str = Field(min_length=1, max_length=64)
    snapshot_ref: str = Field(min_length=1, max_length=256)


class HistoricalContext(BaseModel):
    snapshot_as_of: datetime
    rank: int | None
    score: int | None
    latest_readiness: CurrentReadiness | None = None


class ScorerInfo(BaseModel):
    mode: Literal["local", "lambda"]


class PreviewScored(BaseModel):
    status: Literal["eligible", "blocked", "needs_review"]
    preview_ref: str
    expires_at: datetime
    eval_time: datetime
    known_cut: datetime
    reasons: list[str]
    reevaluate_at: datetime | None
    evidence: list[Evidence]
    contributions: list[Contribution]
    versions: Versions
    scorer: ScorerInfo
    can_prioritize: bool
    historical_context: HistoricalContext


class PreviewUnavailable(BaseModel):
    status: Literal["score_unavailable"]
    reasons: list[Literal["SCORER_TIMEOUT", "SCORER_UNAVAILABLE"]]
    preview_ref: None = None
    can_prioritize: Literal[False] = False
    evaluated_at: datetime
    historical_context: HistoricalContext


class MeSnapshot(BaseModel):
    ref: str
    as_of: datetime
    policy_version: str
    generation: int


class MeTerritory(BaseModel):
    id: str
    name: str
    snapshot: MeSnapshot | None


class Me(BaseModel):
    principal: dict[str, str]
    auth_mode: Literal["oidc", "demo"]
    tenant: dict[str, str]
    roles: list[str]
    territories: list[MeTerritory]
    active_policy_version: str | None
    features: dict[str, str]


class Health(BaseModel):
    status: Literal["ok"]
    degraded: list[str]


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["prioritize", "defer"]
    provider_id: int
    territory_id: str = Field(min_length=1, max_length=64)
    snapshot_ref: str = Field(min_length=1, max_length=256)
    preview_ref: str | None = Field(default=None, max_length=512)
    reason: str | None = Field(default=None, max_length=280)

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if (self.action == "prioritize") != (self.preview_ref is not None):
            raise ValueError("preview_ref is required for prioritize and forbidden for defer")
        if self.reason is not None:
            if self.action != "defer":
                raise ValueError("reason applies to defer only")
            if re.search(r"[\x00-\x1f\x7f]", self.reason):
                raise ValueError("control characters are not allowed")
        return self


class Delivery(BaseModel):
    state: Literal["pending", "synced", "deferred", "failed", "unknown"]
    attempts: int
    last_attempt_at: datetime | None
    updated_at: datetime
    message: str | None
    receipt_id: str | None
    outbox_id: str | None
    error_class: str | None


class Decision(BaseModel):
    decision_id: str
    action: Literal["prioritize", "defer"]
    provider_id: int
    territory_id: str
    snapshot_as_of: datetime
    created_at: datetime
    versions: Versions
    state_version: int | None
    evidence_ids: list[str]
    delivery: Delivery


class OutboxRetry(BaseModel):
    state: Literal["pending"]


# ---- policies, simulation, publish (doc 09, doc 04 section 7.7-7.9) ----


class PublishedPolicy(BaseModel):
    policy_version: str
    cooldown_hours: int
    freshness_max_age_minutes: int
    checksum: str
    published_at: datetime | None


class PolicyDraft(BaseModel):
    draft_id: str
    draft_version: int
    base_policy_version: str
    cooldown_hours: int
    checksum: str


class PolicyList(BaseModel):
    policy_id: str
    published: PublishedPolicy
    drafts: list[PolicyDraft]


class DraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cooldown_hours: int


class DraftUpdate(DraftCreate):
    draft_version: int = Field(ge=1)  # the version being edited; a moved draft is 409


class SimulationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_id: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")
    draft_version: int = Field(ge=1)


class SimulationPinned(BaseModel):
    draft_version: int
    manifest_id: str | None
    model_version: str
    eval_time: datetime
    population_digest: str


class SimulationAccepted(BaseModel):
    result_id: str
    state: Literal["queued"]
    pinned: SimulationPinned
    poll_after_ms: int


class SimSide(BaseModel):
    policy_version: str  # "v4", or "draft" for the candidate
    draft_version: int | None = None
    checksum: str
    cooldown_hours: int
    counts: dict[str, int]
    reasons: dict[str, int]


class SimDelta(BaseModel):
    counts: dict[str, int]
    reasons: dict[str, int]


class TopRow(BaseModel):
    rank: int
    provider_id: int
    score: int


class SimTop(BaseModel):
    baseline: list[TopRow]
    candidate: list[TopRow]


class SimOverlap(BaseModel):
    intersection: int
    union: int
    baseline_size: int
    candidate_size: int
    jaccard_bp: int


class SimChanged(BaseModel):
    provider_id: int
    from_status: str
    to_status: str
    reason: str | None
    reevaluate_at: datetime | None


class SimulationResult(BaseModel):
    denominator: int
    baseline: SimSide
    candidate: SimSide
    delta: SimDelta
    top20: SimTop
    overlap: SimOverlap
    changed_providers: list[SimChanged]


class SimulationError(BaseModel):
    code: str
    message: str


class SimulationView(BaseModel):
    result_id: str
    state: Literal["queued", "running", "failed", "complete"]
    pinned: SimulationPinned
    baseline_policy_version: str
    draft_id: str
    draft_version: int
    candidate_checksum: str
    result: SimulationResult | None
    result_digest: str | None
    error: SimulationError | None
    poll_after_ms: int


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_id: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")
    candidate_draft_version: int = Field(ge=1)
    checksum: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    expected_prior_version: str = Field(pattern=r"^v[0-9]{1,9}$")
    reason: str = Field(min_length=1, max_length=500)


class PublishResult(BaseModel):
    policy_version: str
    previous_version: str
    published_at: datetime
    audit_id: str
