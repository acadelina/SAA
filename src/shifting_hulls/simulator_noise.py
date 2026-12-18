"""AIS gap and position-jump processes for Simulator v1.

The noise model behind ``simulator_ais``, fitted to one day of real Danish
AIS by ``scripts/analysis/fit_ais_noise_model.py`` (issue #14, decisions
D24 to D26, ``docs/specs/simulation_rules.md`` Section 5).

**Gaps.** A gap is a stretch of time in which a hull sends nothing. It is
drawn per hull-day, in continuous time, independently of how many messages
the simulator schedules:

* the number of gaps on a hull-day is negative binomial (a Poisson count
  whose rate is itself gamma-distributed), with the measured mean and a
  dispersion fitted by maximum likelihood; the measured day has 60% of
  hull-days with no gap at all and a long tail up to 32 gaps, which a plain
  Poisson count cannot reproduce;
* each gap's length is drawn from the measured length distribution, given
  as quantile knots and interpolated linearly between them, so the 50th,
  90th and 99th percentiles match the measurement by construction;
* the gaps are placed uniformly at random within the day without
  overlapping, as the measured gaps (silences between two reports of the
  same day) never do. A gap that no longer fits in what is left of the day
  is dropped, which only happens on the rare hull-days with many long gaps.
  With the default config that drops about 5% of drawn gaps, the longer
  ones, and leaves the 90th and 99th percentiles of the simulated lengths
  about 4% below the measured ones (decision D25).

A scheduled message that falls inside a gap is not sent; the hull keeps
moving. At the default 20 messages per hull-day (decision D6), most short
gaps fall between two scheduled messages and remove nothing, which is what
a 30-minute outage looks like to a receiver that samples a ship that
coarsely. The gap process does not depend on that cadence, so it stays
correct if the cadence is raised.

**Position jumps.** A jump is one report whose position is displaced from
the hull's true track by a distance drawn from the measured distribution of
jumps over 1 km, in a uniformly random direction. GPS scatter (jumps of tens
of metres over one or two seconds, most of the measured jumps) is not
modelled: at the simulated cadence it is invisible.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence

#: Earth radius used to displace a position along a great circle.
EARTH_RADIUS_KM = 6371.0

SECONDS_PER_DAY = 86400.0

#: A quantile function given by knots: ``(probability, value)`` pairs with
#: probabilities rising from 0 to 1 and values that never decrease.
QuantileKnots = Sequence[Sequence[float]]

#: A gap as ``(start, end)`` in seconds after the start of the day.
GapWindow = tuple[float, float]


def check_quantile_knots(name: str, knots: QuantileKnots) -> None:
    """Raise ``ValueError`` unless ``knots`` describe a quantile function.

    The probabilities must start at 0, end at 1 and strictly increase, and
    the values must be non-negative and never decrease.
    """
    if len(knots) < 2:
        raise ValueError(f"{name} needs at least two knots, got {len(knots)}")
    for knot in knots:
        if len(knot) != 2:
            raise ValueError(f"{name}: every knot is a (probability, value) pair, got {knot!r}")
    probabilities = [float(p) for p, _ in knots]
    values = [float(v) for _, v in knots]
    if probabilities[0] != 0.0 or probabilities[-1] != 1.0:
        raise ValueError(f"{name}: probabilities must run from 0 to 1, got {probabilities}")
    if any(b <= a for a, b in zip(probabilities, probabilities[1:], strict=False)):
        raise ValueError(f"{name}: probabilities must strictly increase, got {probabilities}")
    if values[0] < 0 or any(b < a for a, b in zip(values, values[1:], strict=False)):
        raise ValueError(f"{name}: values must be non-negative and non-decreasing, got {values}")


def quantile(knots: QuantileKnots, probability: float) -> float:
    """The value at ``probability`` of the quantile function given by ``knots``.

    Linear interpolation between neighbouring knots, the same rule the
    measurement script uses for its percentiles.
    """
    for (p0, v0), (p1, v1) in zip(knots, knots[1:], strict=False):
        if probability <= p1:
            weight = (probability - p0) / (p1 - p0)
            return float(v0) + weight * (float(v1) - float(v0))
    return float(knots[-1][1])


def sample_quantiles(rng: random.Random, knots: QuantileKnots) -> float:
    """Draw one value from the distribution whose quantile function is ``knots``."""
    return quantile(knots, rng.random())


def _poisson(rng: random.Random, rate: float) -> int:
    # Count unit-rate exponential arrivals before ``rate``. O(rate), which is
    # fine for the handful of gaps a hull-day has.
    count = 0
    elapsed = rng.expovariate(1.0)
    while elapsed < rate:
        count += 1
        elapsed += rng.expovariate(1.0)
    return count


def draw_gap_count(rng: random.Random, mean: float, dispersion: float) -> int:
    """Number of gaps on one hull-day: negative binomial with this mean and dispersion.

    Drawn as a Poisson count whose rate is gamma-distributed with shape
    ``dispersion`` and mean ``mean``. The variance is
    ``mean + mean**2 / dispersion``: the smaller the dispersion, the more
    hull-days have no gap and the longer the tail of very gappy ones.
    """
    if mean <= 0:
        return 0
    rate = rng.gammavariate(dispersion, mean / dispersion)
    return _poisson(rng, rate)


def gap_day_probability(mean: float, dispersion: float) -> float:
    """Probability that a hull-day has at least one gap under the negative binomial count."""
    if mean <= 0:
        return 0.0
    return 1.0 - (dispersion / (dispersion + mean)) ** dispersion


def draw_gap_count_scaled(
    rng: random.Random, mean: float, dispersion: float, day_multiplier: float
) -> int:
    """Gap count for a hull-day whose probability of at least one gap is scaled.

    The probability of at least one gap becomes ``day_multiplier`` times the
    negative binomial's, capped at 1, as simulation_rules.md 3.1 states the
    adaptation rule. A day that has gaps keeps the measured count
    distribution given at least one gap. At a multiplier of 1 this is exactly
    ``draw_gap_count`` and consumes the same draws.
    """
    count = draw_gap_count(rng, mean, dispersion)
    if day_multiplier == 1.0:
        return count
    p_gap = gap_day_probability(mean, dispersion)
    if p_gap <= 0.0:
        return 0
    if day_multiplier < 1.0:
        return count if count == 0 or rng.random() < day_multiplier else 0
    if count > 0:
        return count
    # A gapless day turns gappy with the probability that lifts the total to
    # min(1, multiplier * p_gap): p_none * (1 - q) = 1 - target.
    target = min(1.0, day_multiplier * p_gap)
    q = 1.0 if p_gap >= 1.0 else 1.0 - (1.0 - target) / (1.0 - p_gap)
    if rng.random() >= q:
        return 0
    while count == 0:
        count = draw_gap_count(rng, mean, dispersion)
    return count


def draw_gap_windows(
    rng: random.Random,
    mean_per_hull_day: float,
    dispersion: float,
    length_quantiles_minutes: QuantileKnots,
    *,
    gap_day_multiplier: float = 1.0,
) -> list[GapWindow]:
    """Draw one hull-day's gaps as non-overlapping ``(start, end)`` windows, in seconds.

    ``gap_day_multiplier`` multiplies the hull-day's probability of at least
    one gap (capped at 1) and leaves the count on a gappy day and the gap
    lengths as measured (``draw_gap_count_scaled``). It is 1.0 for every hull
    except an adapted one, where the adaptation rule's doubling of "the daily
    probability of an AIS-off gap" (simulation_rules.md 3.1,
    ``adapt_gap_multiplier``) applies (``simulator_ais.draw_hull_day_gaps``).
    """
    count = draw_gap_count_scaled(rng, mean_per_hull_day, dispersion, gap_day_multiplier)
    lengths: list[float] = []
    total = 0.0
    for _ in range(count):
        length = sample_quantiles(rng, length_quantiles_minutes) * 60.0
        if total + length <= SECONDS_PER_DAY:
            lengths.append(length)
            total += length

    # Spread the free time of the day uniformly between the gaps: the sorted
    # offsets say how much free time precedes each gap, in draw order.
    free = SECONDS_PER_DAY - total
    offsets = sorted(rng.uniform(0.0, free) for _ in lengths)
    windows: list[GapWindow] = []
    elapsed_gaps = 0.0
    for offset, length in zip(offsets, lengths, strict=True):
        start = offset + elapsed_gaps
        windows.append((start, start + length))
        elapsed_gaps += length
    return windows


def in_gap(seconds: float, windows: Sequence[GapWindow]) -> bool:
    """Whether a moment ``seconds`` after the start of the day falls inside a gap."""
    return any(start <= seconds < end for start, end in windows)


def displace(lat: float, lon: float, distance_km: float, bearing_deg: float) -> tuple[float, float]:
    """The point ``distance_km`` from ``(lat, lon)`` along a great circle at ``bearing_deg``."""
    phi1 = math.radians(lat)
    lambda1 = math.radians(lon)
    theta = math.radians(bearing_deg)
    delta = distance_km / EARTH_RADIUS_KM
    sin_phi2 = math.sin(phi1) * math.cos(delta) + math.cos(phi1) * math.sin(delta) * math.cos(
        theta
    )
    phi2 = math.asin(max(-1.0, min(1.0, sin_phi2)))
    lambda2 = lambda1 + math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(phi1),
        math.cos(delta) - math.sin(phi1) * sin_phi2,
    )
    new_lat = max(-89.9, min(89.9, math.degrees(phi2)))
    new_lon = ((math.degrees(lambda2) + 180.0) % 360.0) - 180.0
    return new_lat, new_lon
