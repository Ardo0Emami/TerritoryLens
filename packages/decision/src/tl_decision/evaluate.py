from tl_decision.features import compute_features
from tl_decision.policy import checksum
from tl_decision.readiness import evaluate_readiness
from tl_decision.replay import resolve_events
from tl_decision.scoring import score_baseline
from tl_decision.types import (
    Completeness,
    Evaluation,
    EvaluationInput,
    FeatureVector,
    ReadinessStatus,
    ReasonCode,
    Versions,
)

DECISION_VERSION = "d1"


def evaluate(inp: EvaluationInput) -> Evaluation:
    f = inp.facts
    events = resolve_events(f.revisions, inp.known_cut)
    readiness = evaluate_readiness(f, events, inp.eval_time, inp.as_of, inp.policy)
    complete = f.feed.completeness == Completeness.complete
    features, coverage = compute_features(events, f.plan, inp.as_of, complete)
    if ReasonCode.RESTRICTION_ACTIVE in readiness.reason_codes:
        features = FeatureVector(None, None, None)
    breakdown = score_baseline(features) if readiness.status == ReadinessStatus.eligible else None
    versions = Versions(
        inp.feature_version, DECISION_VERSION, inp.model_version, checksum(inp.policy), 1
    )
    return Evaluation(readiness, features, coverage, breakdown, versions)
