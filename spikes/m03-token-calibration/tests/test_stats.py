"""Error ratio, summary statistics and the margin rule (REA-36, M03 D13)."""

import pytest

from spike.stats import (
    error_ratio,
    near_budget,
    recommended_margin_percent,
    required_margin,
    summarize,
)


def test_the_ratio_is_estimate_over_actual() -> None:
    assert error_ratio(estimated=90, actual=100) == pytest.approx(0.9)
    assert error_ratio(estimated=110, actual=100) == pytest.approx(1.1)


@pytest.mark.parametrize("actual", [None, 0])
def test_an_unknown_actual_gives_an_unknown_ratio_never_zero(actual: int | None) -> None:
    assert error_ratio(estimated=100, actual=actual) is None


def test_summary_ignores_unknown_values_and_counts_them() -> None:
    summary = summarize([0.9, None, 1.1, 1.0])
    assert summary.count == 3
    assert summary.unknown == 1
    assert summary.min == pytest.approx(0.9)
    assert summary.median == pytest.approx(1.0)
    assert summary.max == pytest.approx(1.1)


def test_a_summary_of_nothing_known_is_empty_not_zero() -> None:
    summary = summarize([None, None])
    assert (summary.count, summary.unknown) == (0, 2)
    assert summary.min is None and summary.median is None and summary.max is None


def test_the_required_margin_covers_the_worst_underestimate() -> None:
    # Estimates 12% too low at worst: the budget must leave 12% of the window free.
    assert required_margin([0.88, 0.95, 1.02]) == pytest.approx(0.12)
    # Never underestimated: no margin is needed for counting error.
    assert required_margin([1.01, 1.2]) == 0.0
    assert required_margin([None]) is None


def test_the_recommendation_adds_a_buffer_and_rounds_up_to_five() -> None:
    # 12% needed + 5 points of buffer = 17%, rounded up to 20%.
    assert recommended_margin_percent([0.88, 1.0, 1.0]) == 20
    # Nothing needed: the 5-point buffer alone.
    assert recommended_margin_percent([1.05] * 3) == 5


def test_no_recommendation_without_enough_evidence() -> None:
    # One near-budget pack per task is the minimum (decided for REA-36, S7).
    assert recommended_margin_percent([0.95] * 2) is None
    assert recommended_margin_percent([None] * 3) is None


def test_only_packs_of_at_least_half_the_budget_count_for_the_margin() -> None:
    # (estimated, budget, ratio): the small pack's low ratio is the fixed schema
    # overhead, which a pack near the window does not feel.
    rows = [(1_000, 24_000, 0.79), (12_000, 24_000, 0.99), (20_000, 24_000, 1.01)]
    assert near_budget(rows) == [0.99, 1.01]
