"""Run metrics and the paired analysis, against hand-computed values."""

from __future__ import annotations

import pytest

from shifting_hulls.metrics import (
    T_975,
    bootstrap_interval,
    caught_within,
    median_catch_time,
    new_hull_yield,
    outside_top_k_share,
    paired_t_interval,
    precision,
    primary_metric,
    wasted_inspections,
)

CATCHES = [1, 2, 3]  # c_d over a 3-day run: 6 catches, mean 2 per day


def test_primary_metric_is_catches_per_20_inspections() -> None:
    assert primary_metric(CATCHES, budget=20) == pytest.approx(2.0)
    # K = 10: the same catches in half the slots are 4 per 20 inspections.
    assert primary_metric(CATCHES, budget=10) == pytest.approx(4.0)


def test_precision_and_wasted_inspections() -> None:
    # K * D = 10 * 3 = 30 slots, 6 catches.
    assert precision(CATCHES, budget=10) == pytest.approx(0.2)
    assert wasted_inspections(CATCHES, budget=10) == 24
    # Precision is P per 20 slots, for any K.
    assert precision(CATCHES, budget=10) == pytest.approx(primary_metric(CATCHES, 10) / 20)


def test_outside_top_k_share() -> None:
    picks = {1: ["a", "b", "c"], 2: ["d", "e"]}
    top_k = {1: ["a", "b", "x"], 2: ["y", "z"]}
    # Outside: c on day 1, d and e on day 2: 3 of 5 picks.
    assert outside_top_k_share(picks, top_k) == pytest.approx(0.6)
    assert outside_top_k_share({}, {}) is None


def test_new_hull_yield() -> None:
    entry_day = {"a": 0, "b": 0, "c": 3, "d": 12}
    assert new_hull_yield(["a", "b", "c", "d"], entry_day) == pytest.approx(0.5)
    assert new_hull_yield(["c"], entry_day) == pytest.approx(1.0)
    # No catches: not defined, never 0.
    assert new_hull_yield([], entry_day) is None


def test_caught_within_ten_days() -> None:
    # Caught after 10 days (counts), after 11 days (does not), never caught.
    assert caught_within([(1, 11), (1, 12), (2, None)]) == 1


def test_median_catch_time_keeps_censored_replacements() -> None:
    # (entered, caught) on a run whose last day is 30:
    #   A (5, 7)     caught after 2 days
    #   B (5, None)  censored at 25
    #   C (10, 14)   caught after 4 days
    #   D (26, None) censored at 4
    #   E (20, 26)   caught after 6 days
    # Kaplan-Meier, at risk = durations >= t:
    #   t = 2: 5 at risk, 1 caught -> S = 4/5         = 0.8
    #   t = 4: 4 at risk (B, C, D, E), 1 caught -> S = 0.8 * 3/4 = 0.6
    #   t = 6: 2 at risk (B, E), 1 caught -> S = 0.6 * 1/2 = 0.3 <= 0.5
    # So the median is 6; the median of caught hulls only would be 4.
    replacements = [(5, 7), (5, None), (10, 14), (26, None), (20, 26)]
    assert median_catch_time(replacements, last_day=30) == 6
    assert caught_within(replacements) == 3


def test_median_catch_time_undefined_when_curve_stays_above_half() -> None:
    # t = 2: 3 at risk, 1 caught -> S = 2/3; the other two are censored.
    assert median_catch_time([(0, 2), (0, None), (0, None)], last_day=30) is None
    assert median_catch_time([], last_day=30) is None


def test_paired_t_interval_matches_hand_computation() -> None:
    diffs = [0.5, 1.5, 2.0, -0.5, 1.0, 2.5, 1.0, 0.0, 1.5, 0.5]
    # Mean 1.0; squared deviations sum to 7.5, so sd = sqrt(7.5 / 9) = 0.912871
    # and sd / sqrt(10) = sqrt(1 / 12) = 0.288675. Half-width
    # 2.262 * 0.288675 = 0.652983.
    interval = paired_t_interval(diffs)
    assert interval.n == 10
    assert interval.mean == pytest.approx(1.0)
    assert interval.sd == pytest.approx(0.912871, abs=1e-6)
    assert interval.low == pytest.approx(0.347017, abs=1e-6)
    assert interval.high == pytest.approx(1.652983, abs=1e-6)
    assert T_975[9] == 2.262


def test_paired_t_interval_rejects_too_few_or_too_many() -> None:
    with pytest.raises(ValueError):
        paired_t_interval([1.0])
    with pytest.raises(ValueError):
        paired_t_interval([0.0] * 32)


def test_bootstrap_interval_is_deterministic_and_brackets_the_mean() -> None:
    diffs = [0.5, 1.5, 2.0, -0.5, 1.0, 2.5, 1.0, 0.0, 1.5, 0.5]
    low, high = bootstrap_interval(diffs, resamples=2000, seed=7)
    assert (low, high) == bootstrap_interval(diffs, resamples=2000, seed=7)
    assert min(diffs) < low < 1.0 < high < max(diffs)
    assert bootstrap_interval([2.0] * 10, resamples=100) == (2.0, 2.0)
