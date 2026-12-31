"""Summarize the result files of ``run_experiment.py`` and the paired gain G(s).

Run with:
    python -I scripts/analysis/analyze_experiment.py results/e14 \\
        --treatment stub_agent --comparator scorer

Prints, per method and strength, over the runs (seeds) found:

* P, catches per 20 inspections (spec 2.1), mean and SD over the seeds;
  precision and wasted clean inspections (spec 2.2), means over the seeds;
* the outside top-K share: picks not in that day's scorer eligible top-K,
  mean over the seeds; only for methods that rank by the scorer, which
  records that top-K (so 0 for ``scorer`` itself);
* new-hull yield: share of catches on hulls that entered after day 0, mean
  over the seeds where it is defined (a run with no catch has none);
* replacements caught within 10 days and the Kaplan-Meier median catch time,
  pooled over the seeds (one survival curve per method and strength; a
  replacement not caught by the last day is censored there), and the share
  of replacements caught on their entry day (a median of 0 is a floor);
* for agent methods: the fallback rate (days whose executed plan is the
  validator's fallback, over the agent days that had a plan: a skipped day
  is not a fallback), the median wall-clock seconds of an agent day and the
  mean tool calls per day.

**Days that count.** P, precision and wasted inspections are over every day
of the run, ``D = --days``. A day with no executable plan (fewer than K
eligible hulls known, ``StreamRun.skipped_days``) inspects nothing and counts
as a day with 0 catches: it is still a day of duty (spec 2.1). The number of
skipped days is printed.

**G(s)** is the treatment's P minus the comparator's, paired on the seeds
both have at strength s (spec 4.4, 6.2): the mean, the paired t-interval
(``metrics.paired_t_interval``), the percentile bootstrap interval
(``metrics.bootstrap_interval``, a diagnostic), and the seed-level
differences. A paired seed must have the same days, budget, config (besides
the two signal strengths, which are s) and, when both use one, scorer
version in both runs; otherwise the analysis stops with an error. G is given
over all days (intent to treat: a fallback day counts with the plan it
executed), over the early window (spec 4.4's "days 1 to 10" are the first
:data:`EARLY_DAYS` simulated days, days 0 to 9 in the code, with P over those
days only) and, for an agent treatment, over valid plans only (plan Sections
2.2 and 6): P over the treatment's days that executed its own plan, minus the
comparator's P over the same days of the same seed.

The plan's pass rule (Section 6: the lower end of the 95% t-interval of the
intent-to-treat G(1) above 0) is printed only for the treatment ``agent``
against the comparator ``scorer`` on exactly the 10 evaluation seeds at
s = 1.00. If the agent fell back on more than 10% of its days there, the
verdict is an agent failure instead (plan Section 6).
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shifting_hulls import metrics
from shifting_hulls.simulator_config import EVALUATION_SEEDS

#: Spec 4.4's early window, "days 1 to 10": the first 10 simulated days,
#: which the code numbers 0 to 9.
EARLY_DAYS = 10

#: The plan's pass rule is read at full signal (plan Section 6).
PASS_STRENGTH = 1.0

#: Pre-registered smallest effect of interest, catches per 20 (spec 6.3).
SMALLEST_EFFECT = 1.0

#: Above this fallback rate the agent has failed, whatever G is (plan Section 6).
MAX_FALLBACK_RATE = 0.10

#: The runner's settings fingerprint in a result directory: not a run.
SETTINGS_FILE = "settings.json"

#: Config fields that are the signal strength s itself, so differ across strengths.
SIGNAL_FIELDS = ("text_signal", "coupling_signal")

METHOD_COLUMNS = (
    "Method",
    "s",
    "seeds",
    "P mean (SD)",
    "precision",
    "wasted",
    "skipped days",
    "outside top-K",
    "new-hull yield",
    "caught within 10 d",
    "KM median (d)",
    "caught on entry day",
    "fallback rate",
    "median agent s/day",
    "tool calls/day",
)


@dataclass(frozen=True)
class RunSummary:
    """The per-run numbers of one result file."""

    method: str
    seed: int
    strength: float
    days: int
    budget: int
    #: The catches of each day, in day order (code days 0 to days - 1).
    catches: tuple[int, ...]
    p: float
    p_early: float
    precision: float
    wasted: int
    skipped_days: int
    outside_share: float | None
    new_hull_yield: float | None
    replacements: tuple[metrics.Replacement, ...]
    #: The config without the signal strengths, and the scorer version, for pairing.
    config: dict[str, Any]
    scorer_version: str | None
    #: Agent methods only: one entry per agent day that had a plan (skipped
    #: days excluded), and the days whose plan was the agent's own.
    fell_back: tuple[bool, ...]
    valid_days: tuple[int, ...]
    #: Agent methods only: one entry per agent day.
    agent_seconds: tuple[float, ...]
    tool_calls: tuple[int, ...]


def summarize_run(record: dict[str, Any]) -> RunSummary:
    """The metrics of one run from its result file (``run_experiment.run_record``)."""
    budget = record["budget"]
    day_records = record["day_records"]
    catches = [d["catches"] for d in day_records]
    top_k = {d["day"]: d["scorer_top_k"] for d in day_records if d["scorer_top_k"] is not None}
    outside = (
        metrics.outside_top_k_share({d["day"]: d["picks"] for d in day_records}, top_k)
        if len(top_k) == len(day_records)
        else None
    )
    if [d["day"] for d in day_records] != list(range(record["days"])):
        raise ValueError(f"{record['method']} seed {record['seed']}: days are not 0 to D - 1")
    agent_days = [d for d in day_records if d["fell_back"] is not None]
    planned = [d for d in agent_days if d["day"] not in record["skipped_days"]]
    scorer = record.get("scorer")
    return RunSummary(
        method=record["method"],
        seed=record["seed"],
        strength=record["strength"],
        days=record["days"],
        budget=budget,
        catches=tuple(catches),
        p=metrics.primary_metric(catches, budget),
        p_early=metrics.primary_metric(catches[:EARLY_DAYS], budget),
        precision=metrics.precision(catches, budget),
        wasted=metrics.wasted_inspections(catches, budget),
        skipped_days=len(record["skipped_days"]),
        outside_share=outside,
        new_hull_yield=metrics.new_hull_yield(
            [c["imo"] for c in record["caught"]],
            {c["imo"]: c["entry_day"] for c in record["caught"]},
        ),
        replacements=tuple((r["entry_day"], r["caught_day"]) for r in record["replacements"]),
        config={k: v for k, v in record["config"].items() if k not in SIGNAL_FIELDS},
        scorer_version=scorer["version"] if scorer else None,
        fell_back=tuple(d["fell_back"] for d in planned),
        valid_days=tuple(d["day"] for d in planned if not d["fell_back"]),
        agent_seconds=tuple(d["agent_seconds"] for d in agent_days),
        tool_calls=tuple(sum(d["tool_calls"].values()) for d in agent_days),
    )


def load_runs(directory: str | Path) -> list[RunSummary]:
    """Every result file in ``directory``, summarized (``settings.json`` is not one)."""
    paths = sorted(p for p in Path(directory).glob("*.json") if p.name != SETTINGS_FILE)
    if not paths:
        raise SystemExit(f"no result files in {directory}")
    return [summarize_run(json.loads(path.read_text())) for path in paths]


def _mean(values: Iterable[float | None]) -> float | None:
    defined = [v for v in values if v is not None]
    return statistics.fmean(defined) if defined else None


def _cell(value: float | None, digits: int = 3) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def method_row(runs: Sequence[RunSummary]) -> list[str]:
    """The table cells of one method at one strength."""
    days = {run.days for run in runs}
    if len(days) != 1:
        raise ValueError(f"{runs[0].method} at s = {runs[0].strength} mixes run lengths {days}")
    ps = [run.p for run in runs]
    sd = f" (SD {statistics.stdev(ps):.3f})" if len(ps) > 1 else ""
    replacements = [r for run in runs for r in run.replacements]
    km = metrics.median_catch_time(replacements, days.pop() - 1)
    same_day = sum(1 for entered, caught in replacements if caught == entered)
    fell_back = [f for run in runs for f in run.fell_back]
    seconds = [s for run in runs for s in run.agent_seconds]
    calls = [c for run in runs for c in run.tool_calls]
    return [
        runs[0].method,
        f"{runs[0].strength:.2f}",
        str(len(runs)),
        f"{statistics.fmean(ps):.3f}{sd}",
        _cell(statistics.fmean(run.precision for run in runs)),
        f"{statistics.fmean(run.wasted for run in runs):.1f}",
        str(sum(run.skipped_days for run in runs)),
        _cell(_mean(run.outside_share for run in runs)),
        _cell(_mean(run.new_hull_yield for run in runs)),
        f"{metrics.caught_within(replacements)} of {len(replacements)}",
        "-" if km is None else str(km),
        f"{same_day / len(replacements):.3f}" if replacements else "-",
        _cell(sum(fell_back) / len(fell_back)) if fell_back else "-",
        _cell(statistics.median(seconds), 1) if seconds else "-",
        _cell(statistics.fmean(calls), 1) if calls else "-",
    ]


@dataclass(frozen=True)
class Gain:
    """G at one strength over one window: treatment minus comparator, paired on seeds."""

    strength: float
    #: Over the early window (the first :data:`EARLY_DAYS` days) or the whole run.
    early: bool
    days: int
    differences: dict[int, float]
    interval: metrics.PairedInterval | None
    bootstrap: tuple[float, float] | None
    #: Valid plans only: (the treatment's own-plan days, its agent days with a
    #: plan) over the paired seeds; ``None`` for intent to treat.
    valid: tuple[int, int] | None = None


def check_comparable(treated: RunSummary, compared: RunSummary) -> None:
    """Raise ``ValueError`` unless two runs of one seed can be paired."""
    differ = [
        name
        for name, a, b in (
            ("days", treated.days, compared.days),
            ("budget", treated.budget, compared.budget),
            ("config", treated.config, compared.config),
        )
        if a != b
    ]
    if None not in (treated.scorer_version, compared.scorer_version) and (
        treated.scorer_version != compared.scorer_version
    ):
        differ.append("scorer version")
    if differ:
        raise ValueError(
            f"cannot pair {treated.method} and {compared.method} on seed {treated.seed} at "
            f"s = {treated.strength}: their {', '.join(differ)} differ"
        )


def paired_gain(
    runs: Sequence[RunSummary],
    treatment: str,
    comparator: str,
    strength: float,
    early: bool,
    valid_only: bool = False,
) -> Gain | None:
    """G(s) over the seeds both methods ran at ``strength``; ``None`` when none is shared.

    ``valid_only``: P over the treatment's own-plan days only, both methods on
    the same days; a seed with no such day is left out, so a treatment that
    is not an agent gives ``None``. The intervals need at least 2 seeds; with
    one, only the difference is given. Raises ``ValueError`` when a paired
    seed's runs are not comparable (:func:`check_comparable`).
    """

    def by_seed(method: str) -> dict[int, RunSummary]:
        return {run.seed: run for run in runs if run.method == method and run.strength == strength}

    treated, compared = by_seed(treatment), by_seed(comparator)
    seeds = sorted(set(treated) & set(compared))
    for seed in seeds:
        check_comparable(treated[seed], compared[seed])
    if valid_only:
        seeds = [seed for seed in seeds if treated[seed].valid_days]
    if not seeds:
        return None
    differences: dict[int, float] = {}
    for seed in seeds:
        t, c = treated[seed], compared[seed]
        if valid_only:
            valid = t.valid_days
            p_t = metrics.primary_metric([t.catches[d] for d in valid], t.budget)
            p_c = metrics.primary_metric([c.catches[d] for d in valid], c.budget)
            differences[seed] = p_t - p_c
        else:
            differences[seed] = (t.p_early - c.p_early) if early else (t.p - c.p)
    values = list(differences.values())
    days = treated[seeds[0]].days
    return Gain(
        strength=strength,
        early=early,
        days=min(EARLY_DAYS, days) if early else days,
        differences=differences,
        interval=metrics.paired_t_interval(values) if len(values) >= 2 else None,
        bootstrap=metrics.bootstrap_interval(values) if len(values) >= 2 else None,
        valid=(
            (
                sum(len(treated[seed].valid_days) for seed in seeds),
                sum(len(treated[seed].fell_back) for seed in seeds),
            )
            if valid_only
            else None
        ),
    )


def gain_row(gain: Gain) -> list[str]:
    interval = gain.interval
    if gain.early:
        window = f"days 1-{gain.days} (code days 0-{gain.days - 1})"
    elif gain.valid is not None:
        window = f"valid plans only ({gain.valid[0]} of {gain.valid[1]} agent days)"
    else:
        window = f"all {gain.days} days"
    return [
        f"{gain.strength:.2f}",
        window,
        str(len(gain.differences)),
        f"{statistics.fmean(gain.differences.values()):+.3f}",
        "-" if interval is None else f"{interval.sd:.3f}",
        "-" if interval is None else f"[{interval.low:+.3f}, {interval.high:+.3f}]",
        "-" if gain.bootstrap is None else f"[{gain.bootstrap[0]:+.3f}, {gain.bootstrap[1]:+.3f}]",
        ", ".join(f"{seed}: {d:+.3f}" for seed, d in gain.differences.items()),
    ]


def fallback_rate(
    runs: Sequence[RunSummary], method: str, strength: float, seeds: Iterable[int]
) -> float | None:
    """Share of ``method``'s agent days with a plan that fell back, on ``seeds`` at ``strength``."""
    wanted = set(seeds)
    fell_back = [
        f
        for run in runs
        if run.method == method and run.strength == strength and run.seed in wanted
        for f in run.fell_back
    ]
    return sum(fell_back) / len(fell_back) if fell_back else None


def pass_rule(gain: Gain, fallbacks: float | None) -> list[str]:
    """The plan's Section 6 verdict for the intent-to-treat G(1) on the 10 evaluation seeds."""
    assert gain.interval is not None
    low = gain.interval.low
    if fallbacks is not None and fallbacks > MAX_FALLBACK_RATE:
        return [
            f"Pass rule (plan Section 6): agent failure (fallback rate above 10%, plan Section 6): "
            f"fallback rate {fallbacks:.3f}; G(1) lower end {low:+.3f} is not judged"
        ]
    return [
        f"Fallback rate at s = 1.00: {_cell(fallbacks)} (at most {MAX_FALLBACK_RATE:.0%})",
        f"Pass rule (plan Section 6): lower end of the 95% t-interval of G(1) = {low:+.3f}: "
        + ("PASS, above 0" if low > 0 else "FAIL, not above 0"),
        f"Smallest effect of interest (+{SMALLEST_EFFECT:g}): "
        + ("excluded below, large enough to matter" if low > SMALLEST_EFFECT else "not excluded"),
    ]


def table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return lines + ["| " + " | ".join(row) + " |" for row in rows]


def report(runs: Sequence[RunSummary], treatment: str, comparator: str) -> list[str]:
    """The whole printout, as lines."""
    groups: dict[tuple[float, str], list[RunSummary]] = defaultdict(list)
    for run in runs:
        groups[(run.strength, run.method)].append(run)
    lines = table(METHOD_COLUMNS, (method_row(groups[key]) for key in sorted(groups)))
    gains = [
        gain
        for strength in sorted({run.strength for run in runs})
        for early, valid_only in ((False, False), (False, True), (True, False))
        if (gain := paired_gain(runs, treatment, comparator, strength, early, valid_only))
        is not None
    ]
    lines += ["", f"G(s) = P({treatment}) - P({comparator}), paired on seeds", ""]
    if not gains:
        return lines + [f"no seed has both {treatment} and {comparator} at the same strength"]
    lines += table(
        ["s", "window", "n", "mean G", "SD", "95% t-interval", "bootstrap 95%", "per seed"],
        (gain_row(gain) for gain in gains),
    )
    for gain in gains:
        if (
            treatment == "agent"
            and comparator == "scorer"
            and gain.strength == PASS_STRENGTH
            and not gain.early
            and gain.valid is None
            and sorted(gain.differences) == sorted(EVALUATION_SEEDS)
        ):
            fallbacks = fallback_rate(runs, treatment, PASS_STRENGTH, gain.differences)
            lines += ["", *pass_rule(gain, fallbacks)]
    return lines


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("directory", help="a directory written by run_experiment.py")
    parser.add_argument("--treatment", default="agent")
    parser.add_argument("--comparator", default="scorer")
    args = parser.parse_args(argv)
    print("\n".join(report(load_runs(args.directory), args.treatment, args.comparator)))


if __name__ == "__main__":
    main()
