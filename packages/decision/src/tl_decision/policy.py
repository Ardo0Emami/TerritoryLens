import hashlib
import json
from dataclasses import dataclass
from typing import Any

from tl_decision.errors import InvalidPolicyError


@dataclass(frozen=True, slots=True)
class PolicyRules:
    cooldown_hours: int
    freshness_max_age_minutes: int
    schema_version: int = 1


_RANGES = {"cooldown_hours": (0, 720), "freshness_max_age_minutes": (1, 10080)}


def validate_rules(raw: dict[str, Any]) -> PolicyRules:
    if set(raw) != {"schema_version", *_RANGES}:
        raise InvalidPolicyError(f"unexpected or missing keys: {sorted(raw)}")
    for key, v in raw.items():
        if type(v) is not int:
            raise InvalidPolicyError(f"{key} must be an integer")
    if raw["schema_version"] != 1:
        raise InvalidPolicyError("schema_version must be 1")
    for key, (lo, hi) in _RANGES.items():
        if not lo <= raw[key] <= hi:
            raise InvalidPolicyError(f"{key} must be in {lo}..{hi}")
    return PolicyRules(raw["cooldown_hours"], raw["freshness_max_age_minutes"], 1)


def canonical_json(rules: PolicyRules) -> str:
    doc = {
        "schema_version": rules.schema_version,
        "cooldown_hours": rules.cooldown_hours,
        "freshness_max_age_minutes": rules.freshness_max_age_minutes,
    }
    validate_rules(doc)
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def checksum(rules: PolicyRules) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(rules).encode("utf-8")).hexdigest()
