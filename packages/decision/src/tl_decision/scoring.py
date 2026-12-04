from tl_decision.errors import InvalidFeatureError
from tl_decision.rounding import round_half_up
from tl_decision.types import Contribution, FeatureVector, ScoreBreakdown

WEIGHTS_BP = (("interest", 5000), ("follow_up_due", 3500), ("coverage_gap", 1500))


def score_baseline(features: FeatureVector) -> ScoreBreakdown:
    values = (features.interest_bp, features.follow_up_due_bp, features.coverage_gap_bp)
    for (name, _), v in zip(WEIGHTS_BP, values, strict=True):
        if type(v) is not int or not 0 <= v <= 10000:
            raise InvalidFeatureError(f"{name} must be an int in 0..10000, got {v!r}")
    a, b, c = (
        Contribution(name, w, v, w * v)
        for (name, w), v in zip(WEIGHTS_BP, values, strict=True)
        if v is not None
    )
    raw = a.micro + b.micro + c.micro
    return ScoreBreakdown((a, b, c), raw, round_half_up(raw, 1_000_000))
