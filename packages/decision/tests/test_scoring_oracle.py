import random
from fractions import Fraction

import pytest
from tl_decision.errors import InvalidFeatureError
from tl_decision.ranking import rank_rows
from tl_decision.rounding import round_half_up
from tl_decision.scoring import score_baseline
from tl_decision.types import FeatureVector, RankedRow, ReadinessStatus

pytestmark = pytest.mark.ac("AC-01")
E, B, N = ReadinessStatus.eligible, ReadinessStatus.blocked, ReadinessStatus.needs_review


def test_half_rounds_up_and_contributions_are_separate() -> None:
    s = score_baseline(FeatureVector(8000, 5000, 10000))
    assert s.raw_micro == 72_500_000
    assert s.index == 73
    assert [c.micro for c in s.contributions] == [40_000_000, 17_500_000, 15_000_000]
    assert [c.weight_bp for c in s.contributions] == [5000, 3500, 1500]


def test_just_below_half_rounds_down() -> None:
    assert round_half_up(72_499_999, 10**6) == 72


def test_zero_and_maximum() -> None:
    z = score_baseline(FeatureVector(0, 0, 0))
    assert (z.raw_micro, z.index) == (0, 0)
    m = score_baseline(FeatureVector(10000, 10000, 10000))
    assert (m.raw_micro, m.index) == (100_000_000, 100)


@pytest.mark.parametrize(
    "bad",
    [
        FeatureVector(10001, 0, 0),
        FeatureVector(0, -1, 0),
        FeatureVector(0, 0, 10000.0),  # type: ignore[arg-type]
        FeatureVector(True, 0, 0),
        FeatureVector(None, 0, 0),
    ],
)
def test_invalid_features_rejected(bad: FeatureVector) -> None:
    with pytest.raises(InvalidFeatureError):
        score_baseline(bad)


def test_rounding_matches_fraction_oracle() -> None:
    rng = random.Random(7)
    for _ in range(2000):
        raw = rng.randint(0, 100_000_000)
        oracle = int(Fraction(raw, 10**6) + Fraction(1, 2))  # floor for non-negative
        assert round_half_up(raw, 10**6) == oracle


def test_tie_breaks_by_lower_provider_id_in_any_input_order() -> None:
    rows = [
        RankedRow(1077, E, 73),
        RankedRow(1008, E, 90),
        RankedRow(1015, E, 80),
        RankedRow(1042, E, 73),
    ]
    for seed in range(10):
        shuffled = rows[:]
        random.Random(seed).shuffle(shuffled)
        out = [(r.provider_id, r.rank) for r in rank_rows(shuffled)]
        assert out == [(1008, 1), (1015, 2), (1042, 3), (1077, 4)]


def test_unranked_rows_have_null_rank_and_ranks_stay_dense() -> None:
    out = rank_rows(
        [RankedRow(5, B, None), RankedRow(2, E, 50), RankedRow(3, N, None), RankedRow(1, E, 60)]
    )
    assert [(r.provider_id, r.rank) for r in out] == [(1, 1), (2, 2), (3, None), (5, None)]


def test_rows_from_a_generator_are_all_ranked() -> None:
    out = rank_rows(r for r in [RankedRow(5, B, None), RankedRow(2, E, 50), RankedRow(1, E, 60)])
    assert [(r.provider_id, r.rank) for r in out] == [(1, 1), (2, 2), (5, None)]
