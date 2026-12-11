"""Unit tests for shifting_hulls.simulator_noise: the AIS gap and jump processes."""

from __future__ import annotations

import math
import random

import pytest

from shifting_hulls.simulator_noise import (
    SECONDS_PER_DAY,
    check_quantile_knots,
    displace,
    draw_gap_count,
    draw_gap_windows,
    in_gap,
    quantile,
    sample_quantiles,
)

KNOTS = ((0.0, 10.0), (0.5, 20.0), (1.0, 100.0))


def test_quantile_interpolates_linearly_between_knots() -> None:
    assert quantile(KNOTS, 0.0) == 10.0
    assert quantile(KNOTS, 0.25) == pytest.approx(15.0)
    assert quantile(KNOTS, 0.5) == pytest.approx(20.0)
    assert quantile(KNOTS, 0.75) == pytest.approx(60.0)
    assert quantile(KNOTS, 1.0) == 100.0


def test_samples_follow_the_knots() -> None:
    rng = random.Random(1)
    values = sorted(sample_quantiles(rng, KNOTS) for _ in range(20_000))
    assert values[0] >= 10.0
    assert values[-1] <= 100.0
    assert values[len(values) // 2] == pytest.approx(20.0, rel=0.02)
    assert values[3 * len(values) // 4] == pytest.approx(60.0, rel=0.05)


@pytest.mark.parametrize(
    "knots",
    [
        ((0.0, 1.0),),
        ((0.1, 1.0), (1.0, 2.0)),
        ((0.0, 1.0), (0.9, 2.0)),
        ((0.0, 1.0), (0.5, 2.0), (0.5, 3.0), (1.0, 4.0)),
        ((0.0, 3.0), (1.0, 2.0)),
        ((0.0, -1.0), (1.0, 2.0)),
        ((0.0, 1.0, 2.0), (1.0, 2.0)),
    ],
)
def test_malformed_knots_are_rejected(knots: tuple[tuple[float, ...], ...]) -> None:
    with pytest.raises(ValueError):
        check_quantile_knots("knots", knots)


def test_well_formed_knots_pass() -> None:
    check_quantile_knots("knots", KNOTS)
    check_quantile_knots("knots", [[0, 1], [1, 1]])


def test_gap_count_is_overdispersed_with_the_given_mean() -> None:
    rng = random.Random(2)
    counts = [draw_gap_count(rng, 2.0, 0.25) for _ in range(40_000)]
    mean = sum(counts) / len(counts)
    variance = sum((c - mean) ** 2 for c in counts) / len(counts)
    assert mean == pytest.approx(2.0, rel=0.05)
    # Negative binomial variance: mean + mean**2 / dispersion = 18.
    assert variance == pytest.approx(18.0, rel=0.15)
    # Probability of no gap: (0.25 / 2.25) ** 0.25, about 0.577.
    assert counts.count(0) / len(counts) == pytest.approx(0.577, abs=0.01)


def test_zero_mean_means_no_gap() -> None:
    rng = random.Random(3)
    assert all(draw_gap_count(rng, 0.0, 0.25) == 0 for _ in range(100))
    assert draw_gap_windows(rng, 0.0, 0.25, KNOTS) == []


def test_gap_windows_lie_inside_the_day_and_never_overlap() -> None:
    rng = random.Random(4)
    long_gaps = ((0.0, 60.0), (1.0, 600.0))
    for _ in range(2_000):
        windows = draw_gap_windows(rng, 3.0, 0.5, long_gaps)
        for start, end in windows:
            assert 0.0 <= start < end <= SECONDS_PER_DAY + 1e-6
        ordered = sorted(windows)
        for (_, first_end), (second_start, _) in zip(ordered, ordered[1:], strict=False):
            assert first_end <= second_start + 1e-6


def test_gaps_that_do_not_fit_in_the_day_are_dropped() -> None:
    rng = random.Random(5)
    ten_hours = ((0.0, 600.0), (1.0, 600.0))
    for _ in range(200):
        windows = draw_gap_windows(rng, 20.0, 100.0, ten_hours)
        # At most two ten-hour gaps fit in 24 hours.
        assert len(windows) <= 2
        assert sum(end - start for start, end in windows) <= SECONDS_PER_DAY


def test_rate_multiplier_scales_the_count_not_the_lengths() -> None:
    base = [draw_gap_windows(random.Random(i), 1.0, 0.5, KNOTS) for i in range(5_000)]
    doubled = [
        draw_gap_windows(random.Random(i), 1.0, 0.5, KNOTS, rate_multiplier=2.0)
        for i in range(5_000)
    ]
    base_count = sum(len(w) for w in base)
    doubled_count = sum(len(w) for w in doubled)
    assert doubled_count / base_count == pytest.approx(2.0, rel=0.1)

    def median_minutes(days: list[list[tuple[float, float]]]) -> float:
        lengths = sorted((end - start) / 60 for windows in days for start, end in windows)
        return lengths[len(lengths) // 2]

    assert median_minutes(doubled) == pytest.approx(median_minutes(base), rel=0.05)


def test_in_gap_uses_half_open_windows() -> None:
    windows = [(100.0, 200.0), (500.0, 600.0)]
    assert not in_gap(99.9, windows)
    assert in_gap(100.0, windows)
    assert in_gap(199.9, windows)
    assert not in_gap(200.0, windows)
    assert in_gap(550.0, windows)
    assert not in_gap(700.0, windows)


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi, dlambda = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


@pytest.mark.parametrize("distance_km", [1.5, 30.0, 800.0])
@pytest.mark.parametrize("bearing", [0.0, 45.0, 200.0])
def test_displace_moves_the_requested_distance(distance_km: float, bearing: float) -> None:
    lat, lon = displace(55.0, 10.0, distance_km, bearing)
    assert _haversine_km(55.0, 10.0, lat, lon) == pytest.approx(distance_km, rel=1e-6)


def test_displace_due_north_keeps_longitude() -> None:
    lat, lon = displace(10.0, 20.0, 111.195, 0.0)
    assert lat == pytest.approx(11.0, abs=1e-3)
    assert lon == pytest.approx(20.0)


def test_displace_wraps_longitude() -> None:
    _, lon = displace(0.0, 179.9, 50.0, 90.0)
    assert -180.0 <= lon < -179.0
