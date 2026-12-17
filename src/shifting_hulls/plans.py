"""Writes a daily inspection plan to PostgreSQL.

The "logged plan" end of Week 2's thin vertical slice: a plan is a method
name, a day and a budget, plus its ranked items. There is no validator,
eligibility, cooldown or feedback yet - a plan here is exactly what its
ranker produced, never checked against the rules in
``docs/specs/simulation_rules.md``. Those checks, and submitting the plan
back to the simulator, are later milestones.
"""

from __future__ import annotations

from collections.abc import Sequence

import psycopg

from shifting_hulls.baselines import RankedHull


def write_plan(
    conn: psycopg.Connection,
    day: int,
    method: str,
    budget: int,
    ranked: Sequence[RankedHull],
) -> str:
    """Write the top ``budget`` hulls from ``ranked`` as a plan. Returns the plan id.

    ``plan_id`` is derived from ``day`` and ``method``, so rerunning the same
    day and method is idempotent (``ON CONFLICT DO NOTHING``) rather than
    creating a second, competing plan.
    """
    plan_id = f"p-{day:04d}-{method}"
    top = ranked[:budget]
    with conn.transaction():
        conn.execute(
            "INSERT INTO plans (plan_id, day, method, budget) "
            "VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (plan_id) DO NOTHING",
            (plan_id, day, method, budget),
        )
        for rank, hull in enumerate(top, start=1):
            conn.execute(
                "INSERT INTO plan_items (plan_id, rank, imo, score, reason) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (plan_id, imo) DO NOTHING",
                (
                    plan_id,
                    rank,
                    hull.imo,
                    hull.score,
                    f"{hull.score:g} distinct MMSIs observed",
                ),
            )
    return plan_id
