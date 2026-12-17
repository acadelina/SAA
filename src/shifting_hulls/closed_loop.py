"""An in-process daily loop: simulator, plan method and validator, no Redis or database.

Runs the daily cycle of plan Section 3.2 in one process, in the same order as
the real one: replacements enter, the plan method proposes K hulls, the
validator checks the plan, the simulator inspects them, and the outcomes go
into the system's ledger for the next day. It exists to measure the random
baseline on the simulator (``simulation_rules.md`` Section 1.3) and to test
how the rules interact; the real daily cycle goes through the Redis streams
and PostgreSQL instead.

The plan method sees only what the running system could know: the hulls in
service and its own ledger of outcomes. The hulls in service stand in for
"the hulls seen in AIS during the previous day", which a real office has and
which is not label-free: hulls leave when caught or retired and newcomers
enter. Matched clean turnover (spec 1.2) keeps that set at the fleet's base
rate. The ledger checks liveness from the same set, as the real system does
from AIS: a plan may still name a retired hull within the liveness window
(the simulator reports it ``clean``), and is rejected after that, without
reading the simulator's state.
``PlanMethod`` is meant for label-blind baselines and test drivers only: it
never receives the hidden labels.

There is no scorer in this loop, so there is nothing to fall back to: an
invalid plan is a bug in the plan method here and raises ``ValueError``.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from shifting_hulls import metrics
from shifting_hulls.baselines import pick_random
from shifting_hulls.plan_validator import (
    DEFAULT_LIVENESS_DAYS,
    InspectionLedger,
    validate_plan,
)
from shifting_hulls.schemas import InspectionResult
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_world import DayCounts, SimulatedWorld

#: A plan method: given the day and the eligible hulls (IMOs, sorted),
#: return the IMOs to inspect.
PlanMethod = Callable[[int, Sequence[str]], Sequence[str]]


@dataclass(frozen=True)
class LoopRun:
    """The outcome of one run: per-day counts and every inspection result."""

    seed: int
    budget: int
    day_counts: tuple[DayCounts, ...]
    results: tuple[InspectionResult, ...]

    @property
    def catches(self) -> tuple[int, ...]:
        """c_d for every day of the run."""
        return tuple(counts.catches for counts in self.day_counts)

    @property
    def primary_metric(self) -> float:
        """P = (20 / K) * mean of c_d, catches per 20 inspections (Section 2.1)."""
        return metrics.primary_metric(self.catches, self.budget)


def random_method(rng: random.Random, budget: int) -> PlanMethod:
    """The random baseline as a plan method, drawing from ``rng``."""

    def propose(day: int, eligible: Sequence[str]) -> Sequence[str]:
        return pick_random(eligible, budget, rng)

    return propose


def run_closed_loop(
    seed: int,
    config: SimulatorConfig,
    days: int,
    method: PlanMethod,
    *,
    method_name: str = "method",
) -> LoopRun:
    """Run ``days`` simulated days of ``method`` on the fleet of ``seed``."""
    world = SimulatedWorld(seed, config)
    ledger = InspectionLedger(
        clean_cooldown_days=config.clean_cooldown_days, liveness_days=DEFAULT_LIVENESS_DAYS
    )
    budget = config.inspection_budget
    results: list[InspectionResult] = []
    # Every hull the system has seen, caught and retired ones included: a
    # real office keeps their history, so a plan naming one is rejected as
    # having left, not as unknown.
    identities: dict[str, str] = {}

    for day in range(days):
        world.start_day(day)
        in_service = world.in_service_imos()
        identities.update((imo, imo) for imo in in_service)
        ledger.record_sightings(day - 1, in_service)
        eligible = [imo for imo in in_service if ledger.is_eligible(imo, day)]
        proposed = list(method(day, eligible))
        check = validate_plan(
            day, proposed, budget=budget, ledger=ledger, identities=identities
        )
        if not check.valid:
            raise ValueError(f"day {day}: {method_name} proposed an invalid plan: {check.reasons}")
        day_results = world.inspect(day, check.hulls, f"p-{day:04d}-{method_name}")
        ledger.record_results(day_results)
        results.extend(day_results)
        world.end_day(day)

    return LoopRun(
        seed=seed, budget=budget, day_counts=world.day_counts, results=tuple(results)
    )
