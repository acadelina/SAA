"""Week 2's thin vertical slice: turn one simulated day's AIS data into a logged plan.

Reads ``clean_ais`` (written by the ingestion consumer from the simulator's
AIS stream), ranks hulls with the churn-rule baseline, and writes the top-K
as a plan row. This is a crude stand-in for the feature service and risk
scorer (Section 4 of the Milestone 2 plan) and skips the feedback loop
entirely - no eligibility, cooldown or catch/replacement logic yet (see
``docs/specs/simulation_rules.md``). It only proves that one simulated day
can produce a logged plan end to end.

Usage:
    python -I scripts/pipeline/run_day.py --day 0 --budget 20

Reads DATABASE_URL from the environment (see .env.example), or pass
--database-url explicitly.

**Day convention.** A plan for day ``d`` is built from the fleet as it stood
at the end of day ``d - 1``: ``clean_ais`` rows are included only when
``ts < EPOCH + d`` (``history_cutoff``). The day being planned is never in
its own window, so the ranker cannot see the day it is scored on. This is the
convention in ``simulation_rules.md`` Section 1.2, where a replacement enters
"before the decision on day d + 1". With no history loaded, day 0 has nothing
to rank, which is why the simulator publishes the warm-start records before
day 0 (``simulator_history``).
"""

from __future__ import annotations

import argparse
import os
from datetime import datetime, timedelta

import psycopg

from shifting_hulls.baselines import rank_by_churn
from shifting_hulls.plans import write_plan
from shifting_hulls.simulator_ais import EPOCH

DEFAULT_BUDGET = 20


def history_cutoff(day: int) -> datetime:
    """Return the exclusive upper bound on timestamps a plan for ``day`` may use.

    That bound is the start of the day being planned, so the window covers
    everything before it, which is day ``d - 1`` and earlier.
    """
    if day < 0:
        raise ValueError(f"day must be zero or greater, got {day}")
    return EPOCH + timedelta(days=day)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--day",
        type=int,
        required=True,
        help="simulated day to plan for; the plan uses data from before this day",
    )
    parser.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="K, hulls per plan")
    parser.add_argument(
        "--database-url", default=os.environ.get("DATABASE_URL"), help="PostgreSQL DSN"
    )
    args = parser.parse_args()
    if not args.database_url:
        raise SystemExit(
            "DATABASE_URL is not set (copy .env.example to .env, or pass --database-url)"
        )

    before = history_cutoff(args.day)
    with psycopg.connect(args.database_url, autocommit=True) as conn:
        ranked = rank_by_churn(conn, before)
        plan_id = write_plan(conn, args.day, "churn_rule", args.budget, ranked)

    written = min(args.budget, len(ranked))
    print(
        f"day {args.day}: wrote plan {plan_id!r} with {written} hull(s) "
        f"(ranked {len(ranked)} total)"
    )
    if not ranked:
        print(
            f"no clean_ais rows before {before.isoformat()}: run the simulator "
            "with its warm-start history, or plan a later day"
        )


if __name__ == "__main__":
    main()
