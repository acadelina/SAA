"""Measure the random baseline on the simulator, with the daily diagnostic counts.

Run with:
    python -I scripts/analysis/measure_random_baseline.py
    python -I scripts/analysis/measure_random_baseline.py --seeds 1001 1002 --daily

``docs/specs/simulation_rules.md`` Section 1.3 says the random baseline is
measured on the simulator, not assumed, and that the daily counts of eligible
hulls and eligible shadow hulls are logged; Section 1.4 adds
``active_shadow_count``. This runs the uniformly random picker through the
in-process loop (``shifting_hulls.closed_loop``) and prints, per seed, the
primary metric P (catches per 20 inspections, averaged over days) and, with
``--daily``, every day's counts. The bare-model figures it should agree with
come from ``scripts/analysis/check_simulator_design.py``.

Seeds default to the development seeds. Pass evaluation seeds only for a
reported result (Section 6.1).
"""

from __future__ import annotations

import argparse
import statistics

from shifting_hulls.closed_loop import random_method, run_closed_loop
from shifting_hulls.simrng import derive_rng
from shifting_hulls.simulator_config import DEV_SEEDS, load_config


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", default=list(DEV_SEEDS))
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--streams", type=int, default=1, help="random picker streams per seed")
    parser.add_argument("--config", default=None, help="path to a simulator YAML config")
    parser.add_argument("--daily", action="store_true", help="print every day's counts")
    args = parser.parse_args()

    config = load_config(args.config)
    metrics: list[float] = []
    for seed in args.seeds:
        for stream in range(args.streams):
            rng = derive_rng(seed, "random-picker", stream)
            run = run_closed_loop(
                seed,
                config,
                args.days,
                random_method(rng, config.inspection_budget),
                method_name="random",
            )
            metrics.append(run.primary_metric)
            print(f"seed {seed} stream {stream}: P = {run.primary_metric:.3f}")
            if args.daily:
                print("  day  eligible  eligible_shadow  active_shadow_count  catches")
                for counts in run.day_counts:
                    print(
                        f"  {counts.day:3d}  {counts.eligible_hulls:8d}  "
                        f"{counts.eligible_shadow_hulls:15d}  "
                        f"{counts.active_shadow_count:19d}  {counts.catches:7d}"
                    )
    spread = f", SD {statistics.stdev(metrics):.3f}" if len(metrics) > 1 else ""
    print(
        f"random picker, cooldown {config.clean_cooldown_days} days, {args.days} days: "
        f"mean P {statistics.mean(metrics):.3f} over {len(metrics)} run(s){spread}"
    )


if __name__ == "__main__":
    main()
