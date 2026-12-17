"""Measure the drift that hull adaptation creates (E16, simulation_rules.md Section 3).

Run with:
    python -I scripts/analysis/measure_adaptation.py
    python -I scripts/analysis/measure_adaptation.py --messages 20 --seeds 1001 1002

Spec 3.2 identifies drift as the difference between adaptation on and off at
the same seed, and spec 3.1.1 makes a testable prediction: the churn rule's
precision should fall within a few days of regular catches. This runs the
churn rule and the random picker on every development seed for ``--days``
days, with adaptation on and off, in process (``shifting_hulls.stream_system``:
the simulator publishes the three streams into a label-blind system, no Redis
or database). It prints, by day and averaged over seeds, the adapted fraction
of the shadow fleet (hidden, from ``DayCounts``) and each method's precision
(catches / K), then P per method and arm and the paired on - off difference.

Seeds default to the development seeds. Pass evaluation seeds only for a
reported result (Section 6.1).
"""

from __future__ import annotations

import argparse
import logging
import statistics
from dataclasses import replace

from shifting_hulls.simulator_config import DEV_SEEDS, SimulatorConfig, load_config
from shifting_hulls.simulator_loop import StreamRun, run_streams
from shifting_hulls.stream_system import StreamSystem

METHODS = ("churn_rule", "random")
ARMS = {"on": True, "off": False}


def run(seed: int, config: SimulatorConfig, days: int, method: str) -> StreamRun:
    system = StreamSystem(method, seed, config.inspection_budget, config.clean_cooldown_days)
    return run_streams(seed, config, days, system, system.decide)


def primary_metric(run: StreamRun, budget: int) -> float:
    """P: catches per 20 inspections, averaged over days (spec 2.1)."""
    return 20 / budget * statistics.mean(c.catches for c in run.day_counts)


def precision_by_day(run: StreamRun, budget: int) -> list[float]:
    return [counts.catches / budget for counts in run.day_counts]


def adapted_share_by_day(run: StreamRun) -> list[float]:
    return [c.adapted_hulls / c.active_shadow_count for c in run.day_counts]


def mean_by_day(series: list[list[float]]) -> list[float]:
    return [statistics.mean(values) for values in zip(*series, strict=True)]


def main() -> None:
    logging.disable(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", default=list(DEV_SEEDS))
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--config", default=None, help="path to a simulator YAML config")
    parser.add_argument(
        "--messages", type=int, default=2, help="AIS messages per hull-day (default 2, fast)"
    )
    args = parser.parse_args()

    base = replace(load_config(args.config), messages_per_hull_per_day=args.messages)
    budget = base.inspection_budget
    # runs[(method, arm)] = one run per seed, in seed order.
    runs: dict[tuple[str, str], list[StreamRun]] = {}
    for seed in args.seeds:
        for arm, enabled in ARMS.items():
            config = replace(base, adaptation_enabled=enabled)
            for method in METHODS:
                result = run(seed, config, args.days, method)
                runs.setdefault((method, arm), []).append(result)
                p = primary_metric(result, budget)
                print(f"seed {seed} adaptation {arm:3s} {method:10s} P {p:.3f}")

    adapted = {
        method: mean_by_day([adapted_share_by_day(r) for r in runs[(method, "on")]])
        for method in METHODS
    }
    precision = {
        key: mean_by_day([precision_by_day(r, budget) for r in group])
        for key, group in runs.items()
    }
    print()
    print(
        f"{len(args.seeds)} seeds, {args.days} days, {args.messages} AIS messages per "
        "hull-day; means over seeds"
    )
    print("day  adapted(churn)  adapted(random)  churn_on  churn_off  random_on  random_off")
    for day in range(args.days):
        print(
            f"{day:3d}  {adapted['churn_rule'][day]:14.2f}  {adapted['random'][day]:15.2f}  "
            f"{precision[('churn_rule', 'on')][day]:8.3f}  "
            f"{precision[('churn_rule', 'off')][day]:9.3f}  "
            f"{precision[('random', 'on')][day]:9.3f}  {precision[('random', 'off')][day]:10.3f}"
        )

    print()
    print("method      arm  P mean (SD)      precision days 0-4  precision days 10+")
    for (method, arm), group in sorted(runs.items()):
        metric = [primary_metric(r, budget) for r in group]
        spread = statistics.stdev(metric) if len(metric) > 1 else 0.0
        early = statistics.mean(precision[(method, arm)][:5])
        late = statistics.mean(precision[(method, arm)][10:]) if args.days > 10 else float("nan")
        print(
            f"{method:10s}  {arm:3s}  {statistics.mean(metric):.3f} ({spread:.3f})"
            f"  {early:18.3f}  {late:18.3f}"
        )
    for method in METHODS:
        diffs = [
            primary_metric(on, budget) - primary_metric(off, budget)
            for on, off in zip(runs[(method, "on")], runs[(method, "off")], strict=True)
        ]
        print(
            f"{method}: P(on) - P(off) per seed "
            + ", ".join(f"{d:+.3f}" for d in diffs)
            + f"; mean {statistics.mean(diffs):+.3f}"
        )


if __name__ == "__main__":
    main()
