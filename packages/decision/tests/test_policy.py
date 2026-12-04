import pytest
from tl_decision.errors import InvalidPolicyError
from tl_decision.policy import canonical_json, checksum, validate_rules

pytestmark = pytest.mark.ac("AC-01")


def test_v4_v5_canonical_and_checksum(golden) -> None:  # type: ignore[no-untyped-def]
    for name in ("v4", "v5"):
        rules = golden.policy(name)
        assert canonical_json(rules) == golden.doc["policies"][name]["canonical"]
        assert checksum(rules) == golden.doc["policies"][name]["checksum"]


@pytest.mark.parametrize(
    "bad",
    [
        {"schema_version": 1, "cooldown_hours": 48},
        {"schema_version": 1, "cooldown_hours": 48, "freshness_max_age_minutes": 1440, "x": 1},
        {"schema_version": 1, "cooldown_hours": 48.0, "freshness_max_age_minutes": 1440},
        {"schema_version": 1, "cooldown_hours": True, "freshness_max_age_minutes": 1440},
        {"schema_version": 1, "cooldown_hours": 721, "freshness_max_age_minutes": 1440},
        {"schema_version": 1, "cooldown_hours": 48, "freshness_max_age_minutes": 0},
        {"schema_version": 2, "cooldown_hours": 48, "freshness_max_age_minutes": 1440},
    ],
)
def test_invalid_rules(bad) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(InvalidPolicyError):
        validate_rules(bad)
