"""Run metrics and the paired analysis, one implementation per metric.

The definitions are the ones in ``docs/specs/simulation_rules.md``:

- Section 2.1: the primary metric P, catches per 20 inspections averaged over
  the days of a run.
- Section 2.2: the secondary metrics (precision, wasted clean inspections,
  outside top-K share, new-hull yield, post-replacement catch time), with the
  "one implementation per metric" rules: a metric that is not defined returns
  ``None``, never 0, and a replacement not caught by the end of the run is
  censored, not dropped.
- Section 6.2: the paired t-interval over seed-level differences, with
  t(0.975, n - 1), and the percentile bootstrap interval as a diagnostic.

Every function takes plain Python values, so a run from the in-process loop,
the stream loop or the database can be measured the same way.
"""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

#: Inspection slots the primary metric is expressed per (Section 2.1).
SLOTS_PER_METRIC = 20

#: Days within which a replacement counts as caught quickly (Section 2.2).
QUICK_CATCH_DAYS = 10

#: Two-sided 95% t critical values, t(0.975, df) for df = 1..30. The project
#: has no SciPy; ten evaluation seeds need df = 9 (2.262, Section 6.2).
T_975 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
    6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
    11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
    16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086,
    21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060,
    26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
}

#: A replacement hull: (day it entered, day it was caught or None).
Replacement = tuple[int, int | None]


def primary_metric(catches_per_day: Sequence[int], budget: int) -> float:
    """P = (20 / K) * mean of c_d: catches per 20 inspections (Section 2.1).

    ``catches_per_day`` holds c_d for every day of the run and ``budget`` is
    K, the inspections per day. With K = 20, P is the mean catches per day.
    """
    return SLOTS_PER_METRIC / budget * statistics.mean(catches_per_day)


def precision(catches_per_day: Sequence[int], budget: int) -> float:
    """Catches divided by K * D: the share of inspection slots that catch.

    A per-slot rate; it equals P / 20 for any K (Section 2.2).
    """
    return sum(catches_per_day) / (budget * len(catches_per_day))


def wasted_inspections(catches_per_day: Sequence[int], budget: int) -> int:
    """K * D minus the catches: inspections spent on clean hulls (Section 2.2)."""
    return budget * len(catches_per_day) - sum(catches_per_day)


def outside_top_k_share(
    picks_by_day: Mapping[int, Sequence[str]], top_k_by_day: Mapping[int, Sequence[str]]
) -> float | None:
    """Share of the picks that are not in that day's scorer top-K (Section 2.2).

    ``top_k_by_day`` is the frozen scorer's top-K over the hulls eligible that
    day, computed by the caller. ``None`` when nothing was picked.
    """
    picks = 0
    outside = 0
    for day, picked in picks_by_day.items():
        top_k = set(top_k_by_day[day])
        picks += len(picked)
        outside += sum(1 for imo in picked if imo not in top_k)
    return outside / picks if picks else None


def new_hull_yield(caught_imos: Sequence[str], entry_day: Mapping[str, int]) -> float | None:
    """Share of catches on hulls that entered after day 0 (Section 2.2).

    ``entry_day`` maps every caught IMO to the day its hull entered the fleet
    (0 for the initial fleet). ``None`` ("not defined") when nothing was caught.
    """
    if not caught_imos:
        return None
    new = sum(1 for imo in caught_imos if entry_day[imo] > 0)
    return new / len(caught_imos)


def caught_within(replacements: Sequence[Replacement], days: int = QUICK_CATCH_DAYS) -> int:
    """Number of replacements caught within ``days`` of entering (Section 2.2)."""
    return sum(
        1 for entered, caught in replacements if caught is not None and caught - entered <= days
    )


def median_catch_time(replacements: Sequence[Replacement], last_day: int) -> int | None:
    """Kaplan-Meier median of the days from a replacement entering to its catch.

    A replacement not caught by ``last_day`` is censored at ``last_day`` minus
    its entry day; it stays at risk until then and is never dropped
    (Section 2.2). The median is the first time at which the survival curve
    falls to 0.5 or below; ``None`` when it never does.
    """
    durations = [
        (caught - entered, True) if caught is not None else (last_day - entered, False)
        for entered, caught in replacements
    ]
    survival = 1.0
    for day in sorted({t for t, event in durations if event}):
        at_risk = sum(1 for t, _ in durations if t >= day)
        events = sum(1 for t, event in durations if event and t == day)
        survival *= 1 - events / at_risk
        if survival <= 0.5:
            return day
    return None


@dataclass(frozen=True)
class PairedInterval:
    """Mean of the paired differences with its two-sided 95% t-interval."""

    n: int
    mean: float
    sd: float
    low: float
    high: float


def paired_t_interval(differences: Sequence[float]) -> PairedInterval:
    """d_bar +/- t(0.975, n - 1) * sd(d) / sqrt(n) over seed-level differences.

    ``differences`` are d_i = P_method,i - P_comparator,i, one per seed
    (Section 6.2). ``sd`` is the sample standard deviation (n - 1). Raises
    ``ValueError`` for fewer than 2 or more than 31 differences.
    """
    n = len(differences)
    if n < 2:
        raise ValueError("a paired t-interval needs at least 2 differences")
    if n - 1 not in T_975:
        raise ValueError(f"no t critical value for {n - 1} degrees of freedom")
    mean = statistics.mean(differences)
    sd = statistics.stdev(differences)
    half_width = T_975[n - 1] * sd / math.sqrt(n)
    return PairedInterval(n=n, mean=mean, sd=sd, low=mean - half_width, high=mean + half_width)


def bootstrap_interval(
    differences: Sequence[float], resamples: int = 10_000, seed: int = 0
) -> tuple[float, float]:
    """Percentile bootstrap 95% interval of the mean difference (Section 6.2).

    Resamples the differences with replacement ``resamples`` times from a
    ``random.Random(seed)``, so the result is deterministic, and returns the
    2.5th and 97.5th percentiles of the resampled means. A diagnostic only:
    the t-interval is the one in the success rule.
    """
    if not differences:
        raise ValueError("a bootstrap interval needs at least 1 difference")
    rng = random.Random(seed)
    means = [
        statistics.fmean(rng.choices(differences, k=len(differences))) for _ in range(resamples)
    ]
    cuts = statistics.quantiles(means, n=40, method="inclusive")
    return cuts[0], cuts[-1]
