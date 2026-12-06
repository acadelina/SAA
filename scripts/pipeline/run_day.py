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
"""

from __future__ import annotations

import argparse
import os
from datetime import timedelta

import psycopg

from shifting_hulls.baselines import rank_by_churn
from shifting_hulls.plans import write_plan
from shifting_hulls.simulator_ais import EPOCH

DEFAULT_BUDGET = 20


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", type=int, required=True, help="simulated day number")
    parser.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="K, hulls per plan")
    parser.add_argument(
        "--database-url", default=os.environ.get("DATABASE_URL"), help="PostgreSQL DSN"
    )
    args = parser.parse_args()
    if not args.database_url:
        raise SystemExit(
            "DATABASE_URL is not set (copy .env.example to .env, or pass --database-url)"
        )

    before = EPOCH + timedelta(days=args.day + 1)
    with psycopg.connect(args.database_url, autocommit=True) as conn:
        ranked = rank_by_churn(conn, before)
        plan_id = write_plan(conn, args.day, "churn_rule", args.budget, ranked)

    written = min(args.budget, len(ranked))
    print(
        f"day {args.day}: wrote plan {plan_id!r} with {written} hull(s) "
        f"(ranked {len(ranked)} total)"
    )


if __name__ == "__main__":
    main()
