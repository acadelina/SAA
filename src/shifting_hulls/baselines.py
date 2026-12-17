"""Crude scorers (baselines) that rank hulls for a daily inspection plan.

Week 2's "thin vertical slice" needs *some* ranking to turn ``clean_ais``
rows into a plan; the churn rule below is it. It also doubles as the
churn-rule baseline from Section 6 of the Milestone 2 plan: rank hulls by
how many distinct MMSIs they have broadcast so far.

This is a feature-service and risk-scorer stand-in, not the real system
(Section 4 of the plan uses gradient-boosted features; this uses one raw
count read straight from ``clean_ais``). It ranks every hull it has seen;
removing caught hulls and hulls on cooldown is the plan validator's job
(``shifting_hulls.plan_validator``).

The random picker (``pick_random``) is the floor from the same section:
K hulls drawn uniformly from the eligible ones.

Identity is approximated by IMO. The simulator keeps a hull's IMO fixed and
only churns its MMSI (``simulator_ais``), so grouping ``clean_ais`` rows by
IMO recovers the hull correctly as long as at least one of a hull's many
daily messages carries it - which, at the simulator's configured IMO-missing
rate, is effectively certain within a single day. Linking hulls without a
reliable IMO is the resolver's job (also a later milestone).
"""

from __future__ import annotations

import random
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

import psycopg


@dataclass(frozen=True)
class RankedHull:
    """One hull's rank-ordering score under a baseline."""

    imo: str
    score: float


def rank_by_churn(conn: psycopg.Connection, before: datetime) -> list[RankedHull]:
    """Rank hulls by distinct MMSI count in ``clean_ais`` rows with ``ts < before``.

    Highest churn first; ties broken by IMO for a stable, reproducible
    order. Rows with no IMO are excluded, since there is nothing to group
    them by.
    """
    rows = conn.execute(
        "SELECT imo, COUNT(DISTINCT mmsi) AS churn "
        "FROM clean_ais "
        "WHERE imo IS NOT NULL AND ts < %s "
        "GROUP BY imo "
        "ORDER BY churn DESC, imo ASC",
        (before,),
    ).fetchall()
    return [RankedHull(imo=imo, score=float(churn)) for imo, churn in rows]


def pick_random(eligible: Iterable[str], budget: int, rng: random.Random) -> list[str]:
    """The random baseline: ``budget`` distinct hulls drawn uniformly from ``eligible``.

    ``eligible`` is sorted and deduplicated first, so the draw depends only on
    the set of eligible hulls and on ``rng``, not on the order they came in.
    Returns fewer hulls only when fewer are eligible.
    """
    pool = sorted(set(eligible))
    return rng.sample(pool, min(budget, len(pool)))
