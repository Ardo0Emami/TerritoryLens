from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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


class RecommendationDetail(BaseModel):
    provider: ProviderRef
    snapshot: DetailSnapshot
    rank: int | None
    score: int | None
    contributions: list[Contribution]
    evidence: list[Evidence]
    coverage: Coverage
    latest_readiness: LatestReadiness | None
    delivery: None = None  # decisions arrive with doc 06; "null when none recorded"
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
