"""Fits the simulator's AIS gap and jump model to a measured Danish AIS day.

Reads the JSON that ``measure_danish_ais_noise.py --json`` writes and prints
the simulator parameters it implies, ready to paste into
``config/simulator.yaml``, followed by a check of each fit against the
measurement. Fitting takes a second; the slow part, one pass over the 3 GB
day file, is the measurement script's.

Usage:
    python -I scripts/analysis/measure_danish_ais_noise.py data/danish_ais/aisdk-<date>.csv \\
        --json data/danish_ais/noise-<date>.json
    python -I scripts/analysis/fit_ais_noise_model.py data/danish_ais/noise-<date>.json

What is fitted, and from what (the model itself is described in
``src/shifting_hulls/simulator_noise.py``):

* ``ais_gap_mean_per_hull_day`` and ``ais_gap_count_dispersion``: a
  negative binomial for the number of gaps per hull-day. The mean is the
  sample mean, which is also its maximum-likelihood estimate; the
  dispersion is the maximum-likelihood value given that mean, found by a
  golden-section search on its logarithm.
* ``ais_gap_length_quantiles_minutes``: the measured gap lengths at fixed
  probabilities (KNOT_PROBABILITIES), by the same linear interpolation as
  the measurement script. The simulator interpolates linearly between these
  knots, so its 50th, 90th and 99th percentiles are the measured ones.
* ``position_jump_prob``: displaced-position events (jumps over 1 km, with
  the return jump of a single displaced report not counted twice) per
  examined transition. A transition is one report following another, so
  this is a per-report probability, the unit the simulator uses.
* ``position_jump_distance_quantiles_km``: the lengths of the jumps over
  1 km at the same knot probabilities.
* ``ais_off_prob``: the no-position-fix rate per vessel report. This is a
  residual per-message loss, not the gap model.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

# The measurement script holds the percentile definition; -I leaves the
# script's own directory off sys.path, so add it explicitly.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from measure_danish_ais_noise import percentile  # noqa: E402

#: Probabilities at which the measured distributions are turned into knots.
#: The three the acceptance check names (0.5, 0.9, 0.99) are among them.
KNOT_PROBABILITIES = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99, 0.999, 1.0)

#: Search range for the negative binomial dispersion.
_MIN_DISPERSION = 1e-3
_MAX_DISPERSION = 1e3


def _round(value: float, digits: int = 4) -> float:
    """Round to ``digits`` significant figures, so the printed config stays readable."""
    if value == 0:
        return 0.0
    return round(value, digits - 1 - math.floor(math.log10(abs(value))))


def nb_log_likelihood(counts: Counter[int], mean: float, dispersion: float) -> float:
    """Log-likelihood of ``counts`` (value -> how often) under a negative binomial."""
    p = dispersion / (dispersion + mean)
    total = 0.0
    for k, n in counts.items():
        total += n * (
            math.lgamma(k + dispersion)
            - math.lgamma(dispersion)
            - math.lgamma(k + 1)
            + dispersion * math.log(p)
            + k * math.log1p(-p)
        )
    return total


def fit_negative_binomial(values: list[int]) -> tuple[float, float]:
    """Maximum-likelihood ``(mean, dispersion)`` of a negative binomial for ``values``."""
    mean = sum(values) / len(values)
    if mean == 0:
        return 0.0, _MAX_DISPERSION
    counts = Counter(values)
    lo, hi = math.log(_MIN_DISPERSION), math.log(_MAX_DISPERSION)
    ratio = (math.sqrt(5) - 1) / 2
    for _ in range(200):
        a = hi - ratio * (hi - lo)
        b = lo + ratio * (hi - lo)
        if nb_log_likelihood(counts, mean, math.exp(a)) < nb_log_likelihood(
            counts, mean, math.exp(b)
        ):
            lo = a
        else:
            hi = b
    return mean, math.exp((lo + hi) / 2)


def nb_pmf(k: int, mean: float, dispersion: float) -> float:
    p = dispersion / (dispersion + mean)
    return math.exp(
        math.lgamma(k + dispersion)
        - math.lgamma(dispersion)
        - math.lgamma(k + 1)
        + dispersion * math.log(p)
        + k * math.log1p(-p)
    )


def nb_quantile(q: float, mean: float, dispersion: float) -> int:
    """Smallest k whose negative binomial CDF reaches ``q``."""
    cdf = 0.0
    k = 0
    while True:
        cdf += nb_pmf(k, mean, dispersion)
        if cdf >= q or k > 10_000:
            return k
        k += 1


def knots(sorted_values: list[float]) -> list[list[float]]:
    """``[probability, value]`` knots of a sorted sample at KNOT_PROBABILITIES."""
    result = []
    for probability in KNOT_PROBABILITIES:
        value = percentile(sorted_values, probability * 100)
        assert value is not None
        result.append([probability, _round(value)])
    return result


#: Keys of the measurement JSON that the fit reads. The jump fields were
#: added to measure_danish_ais_noise.py for issue #14, so JSON written by
#: an earlier version of that script lacks them.
REQUIRED_KEYS = (
    "hull_days",
    "gap_lengths_minutes",
    "no_fix_rate_per_vessel_row",
    "thresholds.large_jump_km",
    "jump_distances_km",
    "displaced_position_rate_per_transition",
    "displaced_position_events",
    "jump_checked_transitions",
)


def missing_keys(measured: dict[str, Any]) -> list[str]:
    """The REQUIRED_KEYS absent from ``measured``; dots name nested keys."""
    missing = []
    for key in REQUIRED_KEYS:
        node: Any = measured
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                missing.append(key)
                break
            node = node[part]
    return missing


def fit(measured: dict[str, Any]) -> dict[str, Any]:
    """Every simulator parameter the noise model takes, plus checks against the data."""
    gaps_per_day = [int(day["gaps"]) for day in measured["hull_days"]]
    mean, dispersion = fit_negative_binomial(gaps_per_day)
    measured_counts = sorted(float(g) for g in gaps_per_day)

    large_jump_km = measured["thresholds"]["large_jump_km"]
    large_jumps = sorted(km for km in measured["jump_distances_km"] if km > large_jump_km)
    gap_lengths = sorted(measured["gap_lengths_minutes"])

    return {
        "parameters": {
            "ais_off_prob": _round(measured["no_fix_rate_per_vessel_row"], 2),
            "ais_gap_mean_per_hull_day": _round(mean),
            "ais_gap_count_dispersion": _round(dispersion, 3),
            "ais_gap_length_quantiles_minutes": knots(gap_lengths),
            "position_jump_prob": _round(measured["displaced_position_rate_per_transition"], 3),
            "position_jump_distance_quantiles_km": knots(large_jumps),
        },
        "checks": {
            "hull_days": len(gaps_per_day),
            "share_without_gap_measured": gaps_per_day.count(0) / len(gaps_per_day),
            "share_without_gap_fitted": nb_pmf(0, mean, dispersion),
            "gaps_per_hull_day_measured": {
                f"p{q}": percentile(measured_counts, q) for q in (50, 90, 99)
            },
            "gaps_per_hull_day_fitted": {
                f"p{q}": nb_quantile(q / 100, mean, dispersion) for q in (50, 90, 99)
            },
            "gap_length_minutes_measured": {
                f"p{q}": percentile(gap_lengths, q) for q in (50, 90, 99)
            },
            "gap_count": len(gap_lengths),
            "large_jump_count": len(large_jumps),
            "displaced_position_events": measured["displaced_position_events"],
            "jump_checked_transitions": measured["jump_checked_transitions"],
        },
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Fit the simulator's AIS gap and jump model to measured noise JSON."
    )
    parser.add_argument("path", help="JSON written by measure_danish_ais_noise.py --json")
    args = parser.parse_args(argv)
    with open(args.path, encoding="utf-8") as handle:
        measured = json.load(handle)
    missing = missing_keys(measured)
    if missing:
        parser.error(
            f"{args.path} lacks {', '.join(missing)}. Re-run the current"
            " measure_danish_ais_noise.py with --json on the day file; JSON from"
            " a version before the displaced-position count cannot be fitted."
        )
    result = fit(measured)

    print(f"# Fitted from {measured.get('file', args.path)} by fit_ais_noise_model.py")
    for key, value in result["parameters"].items():
        if isinstance(value, list):
            print(f"{key}:")
            for knot in value:
                print(f"  - [{knot[0]:g}, {knot[1]:g}]")
        else:
            print(f"{key}: {value:g}")
    print()
    print("# Checks against the measurement")
    for key, value in result["checks"].items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()
