"""AWS Lambda scorer: ScoreRequest in, ScoreResponse out. stdlib + tl_decision only, no I/O.

Accepts schema_version N and N-1 (doc 11 section 6); the response echoes the request version.
Version 0 is the reserved N-1 slot and has the same shape as 1 today (additive-only rule).
Any other version raises UnsupportedVersion, which Lambda reports as a FunctionError and the
API maps to SCORER_UNAVAILABLE."""

from collections.abc import Mapping
from typing import Any

from tl_decision.scoring import score_baseline
from tl_decision.types import FeatureVector

CURRENT_SCHEMA_VERSION = 1
ACCEPTED_SCHEMA_VERSIONS = (CURRENT_SCHEMA_VERSION - 1, CURRENT_SCHEMA_VERSION)


class UnsupportedVersion(ValueError):
    pass


def handle(request: Mapping[str, Any]) -> dict[str, Any]:
    v = request.get("schema_version")
    if type(v) is not int or v not in ACCEPTED_SCHEMA_VERSIONS:
        raise UnsupportedVersion(f"unsupported schema_version {v!r}")
    f = request["features"]
    b = score_baseline(FeatureVector(f["interest_bp"], f["follow_up_due_bp"], f["coverage_gap_bp"]))
    return {
        "schema_version": v,
        "model_version": "baseline-1",
        "index": b.index,
        "raw_micro": b.raw_micro,
        "contributions": [
            {
                "feature": c.feature,
                "weight_bp": c.weight_bp,
                "value_bp": c.value_bp,
                "micro": c.micro,
            }
            for c in b.contributions
        ],
    }


def lambda_handler(event: Mapping[str, Any], context: object = None) -> dict[str, Any]:
    return handle(event)
