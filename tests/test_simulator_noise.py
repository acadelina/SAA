"""Tests for the AIS gap and jump model: shifting_hulls.simulator_noise on its own,
then inside the AIS stream that ``simulator_ais`` generates.

The acceptance check of issue #14 is
``test_simulated_gap_lengths_match_the_measured_percentiles``: gaps drawn with
the default config, for 20,000 hull-days at a fixed seed, against the
measured 50th, 90th and 99th percentiles, within the tolerances stated next
to them.
"""

from __future__ import annotations

import math
import random
from datetime import datetime

import pytest

from shifting_hulls.simulator_ais import EPOCH, draw_hull_day_gaps, generate_day
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_fleet import generate_fleet
from shifting_hulls.simulator_noise import (
    SECONDS_PER_DAY,
    check_quantile_knots,
    displace,
    draw_gap_count,
    draw_gap_windows,
    gap_day_probability,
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


def test_gap_day_probability_matches_the_negative_binomial_zero() -> None:
    # (0.25 / 2.25) ** 0.25 of days have no gap, as in the count test above.
    assert gap_day_probability(2.0, 0.25) == pytest.approx(1 - (0.25 / 2.25) ** 0.25)
    assert gap_day_probability(0.0, 0.25) == 0.0


def test_unit_gap_day_multiplier_changes_nothing() -> None:
    plain = [draw_gap_windows(random.Random(i), 2.144, 0.218, KNOTS) for i in range(500)]
    unit = [
        draw_gap_windows(random.Random(i), 2.144, 0.218, KNOTS, gap_day_multiplier=1.0)
        for i in range(500)
    ]
    assert plain == unit


@pytest.mark.parametrize("multiplier", [0.5, 2.0, 5.0])
def test_gap_day_multiplier_scales_the_daily_probability_of_a_gap(multiplier: float) -> None:
    # The adaptation rule (simulation_rules.md 3.1): the daily probability of
    # an AIS-off gap is multiplied, capped at 1. With the fitted count model
    # 40.5% of days have a gap; doubling the mean instead would give 48%.
    mean, dispersion = 2.144, 0.218
    days = [
        draw_gap_windows(random.Random(i), mean, dispersion, KNOTS, gap_day_multiplier=multiplier)
        for i in range(20_000)
    ]
    expected = min(1.0, multiplier * gap_day_probability(mean, dispersion))
    assert sum(1 for windows in days if windows) / len(days) == pytest.approx(
        expected, abs=0.01
    )

    def mean_count_on_gappy_days(day_list: list[list[tuple[float, float]]]) -> float:
        gappy = [len(windows) for windows in day_list if windows]
        return sum(gappy) / len(gappy)

    base = [draw_gap_windows(random.Random(i), mean, dispersion, KNOTS) for i in range(20_000)]
    # A day with gaps looks the same as before: same count distribution.
    assert mean_count_on_gappy_days(days) == pytest.approx(
        mean_count_on_gappy_days(base), rel=0.06
    )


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


# --- The model inside the AIS stream (simulator_ais) -----------------------

#: The Danish AIS measurement the default config is fitted to
#: (docs/evidence_log.md): gap length percentiles in minutes, the mean number
#: of gaps per hull-day and the share of hull-days with no gap.
MEASURED_GAP_MINUTES = {50: 29.675, 90: 135.575, 99: 550.334}
MEASURED_GAPS_PER_HULL_DAY = 2.1436
MEASURED_SHARE_WITHOUT_GAP = 0.6007

#: Relative tolerance per percentile. With about 40,000 simulated gaps the
#: sampling error of the 99th percentile is about 5% (the knots are far
#: apart there), of the 90th about 2% and of the median under 1%. On top of
#: that, gaps that no longer fit in the day are dropped, and those are the
#: long ones: that pulls the simulated 90th and 99th percentiles about 4%
#: below the measured ones (decision D25). Seed 1001 gives 29.2, 130.8 and
#: 536.3 minutes against the measured 29.7, 135.6 and 550.3.
TOLERANCE = {50: 0.05, 90: 0.075, 99: 0.10}

#: The same truncation drops about 5% of drawn gaps, all on very gappy
#: hull-days, so the simulated mean count sits about 6% below the measured
#: one (2.00 against 2.14 at seed 1001). Hull-days without a gap are not
#: affected: the first gap always fits.
COUNT_TOLERANCE = 0.08


def _percentile(sorted_values: list[float], pct: float) -> float:
    position = (len(sorted_values) - 1) * pct / 100.0
    lower = math.floor(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


@pytest.fixture(scope="module")
def simulated_hull_days() -> list[list[tuple[float, float]]]:
    """Default-config gaps for 20,000 hull-days: 1,000 hulls over 20 days, seed 1001."""
    config = SimulatorConfig()
    fleet = generate_fleet(1001, config)
    return [
        draw_hull_day_gaps(fleet.seed, day, hull, config)
        for day in range(20)
        for hull in fleet.hulls
    ]


def test_simulated_gap_lengths_match_the_measured_percentiles(
    simulated_hull_days: list[list[tuple[float, float]]],
) -> None:
    lengths = sorted(
        (end - start) / 60.0 for windows in simulated_hull_days for start, end in windows
    )
    assert len(lengths) > 30_000
    for pct, measured in MEASURED_GAP_MINUTES.items():
        assert _percentile(lengths, pct) == pytest.approx(measured, rel=TOLERANCE[pct])


def test_simulated_gaps_per_hull_day_match_the_measurement(
    simulated_hull_days: list[list[tuple[float, float]]],
) -> None:
    counts = [len(windows) for windows in simulated_hull_days]
    assert sum(counts) / len(counts) == pytest.approx(
        MEASURED_GAPS_PER_HULL_DAY, rel=COUNT_TOLERANCE
    )
    assert counts.count(0) / len(counts) == pytest.approx(MEASURED_SHARE_WITHOUT_GAP, abs=0.02)


def _no_noise(**overrides: object) -> SimulatorConfig:
    settings: dict[str, object] = {
        "n_hulls": 30,
        "messages_per_hull_per_day": 200,
        "ais_off_prob": 0.0,
        "ais_gap_mean_per_hull_day": 0.0,
        "position_jump_prob": 0.0,
    }
    settings.update(overrides)
    return SimulatorConfig(**settings)  # type: ignore[arg-type]


def _seconds_into_day(message: dict[str, object], day: int) -> float:
    ts = datetime.fromisoformat(str(message["ts"]))
    return (ts - EPOCH).total_seconds() - day * SECONDS_PER_DAY


def test_no_message_is_sent_inside_a_gap() -> None:
    # Every message carries its IMO, so each one can be traced to its hull.
    config = _no_noise(ais_gap_mean_per_hull_day=3.0, imo_missing_rate=0.0)
    fleet = generate_fleet(2001, config)
    gaps = {hull.imo: draw_hull_day_gaps(fleet.seed, 0, hull, config) for hull in fleet.hulls}
    messages = generate_day(fleet, 0, config)

    assert any(gaps.values())
    for message in messages:
        assert not in_gap(_seconds_into_day(message, 0), gaps[str(message["imo"])])
    # Without gaps every scheduled message is sent; with them, fewer are.
    assert len(messages) < 30 * 200


def test_a_hull_day_without_a_gap_sends_every_scheduled_message() -> None:
    config = _no_noise(ais_gap_mean_per_hull_day=3.0, imo_missing_rate=0.0)
    fleet = generate_fleet(2001, config)
    gaps = {hull.imo: draw_hull_day_gaps(fleet.seed, 0, hull, config) for hull in fleet.hulls}
    messages = generate_day(fleet, 0, config)
    sent: dict[str, int] = {}
    for message in messages:
        sent[str(message["imo"])] = sent.get(str(message["imo"]), 0) + 1
    for imo, windows in gaps.items():
        if not windows:
            assert sent.get(imo, 0) == 200


def test_the_hull_keeps_moving_through_a_gap() -> None:
    # A gap over the whole day: no message, but the hull has still moved.
    whole_day = ((0.0, 1440.0), (1.0, 1440.0))
    config = _no_noise(
        n_hulls=5,
        messages_per_hull_per_day=10,
        ais_gap_mean_per_hull_day=50.0,
        ais_gap_count_dispersion=1000.0,
        ais_gap_length_quantiles_minutes=whole_day,
    )
    fleet = generate_fleet(2001, config)
    before = [(hull.lat, hull.lon) for hull in fleet.hulls]
    assert generate_day(fleet, 0, config) == []
    assert [(hull.lat, hull.lon) for hull in fleet.hulls] != before


def test_a_jump_displaces_the_reported_position_by_the_drawn_distance() -> None:
    five_km = ((0.0, 5.0), (1.0, 5.0))
    clean = _no_noise(n_hulls=10, messages_per_hull_per_day=1)
    jumpy = _no_noise(
        n_hulls=10,
        messages_per_hull_per_day=1,
        position_jump_prob=1.0,
        position_jump_distance_quantiles_km=five_km,
    )
    true_positions = generate_day(generate_fleet(2001, clean), 0, clean)
    reported = generate_day(generate_fleet(2001, jumpy), 0, jumpy)

    assert len(true_positions) == len(reported) == 10
    for truth, message in zip(true_positions, reported, strict=True):
        assert truth["ts"] == message["ts"]
        distance = _haversine_km(
            float(str(truth["lat"])),
            float(str(truth["lon"])),
            float(str(message["lat"])),
            float(str(message["lon"])),
        )
        assert distance == pytest.approx(5.0, rel=1e-6)


def test_malformed_noise_config_is_rejected() -> None:
    fleet = generate_fleet(2001, _no_noise())
    bad = _no_noise(ais_gap_length_quantiles_minutes=((0.0, 30.0), (0.5, 20.0), (1.0, 40.0)))
    with pytest.raises(ValueError, match="ais_gap_length_quantiles_minutes"):
        generate_day(fleet, 0, bad)
    with pytest.raises(ValueError, match="dispersion"):
        generate_day(fleet, 0, _no_noise(ais_gap_count_dispersion=0.0))


def test_default_noise_config_is_deterministic_per_seed() -> None:
    config = SimulatorConfig(n_hulls=50)
    first = generate_day(generate_fleet(2001, config), 0, config)
    second = generate_day(generate_fleet(2001, config), 0, config)
    assert first == second
    other = generate_day(generate_fleet(2002, config), 0, config)
    assert first != other
