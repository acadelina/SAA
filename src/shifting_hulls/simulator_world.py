"""The simulator's hidden world: inspections, catches, replacement and cooldown.

Implements ``docs/specs/simulation_rules.md`` Section 1 on top of the fleet
(``simulator_fleet``), warm-start history (``simulator_history``) and AIS
(``simulator_ais``) generators. One simulated day ``d`` runs in this order:

1. ``start_day(d)``: replacement hulls due by day ``d`` enter the fleet.
   Their warm-start history is returned, dated before the start of day ``d``,
   so it can be published before the decision (Section 1.2). The day's
   start-of-day counts are recorded.
2. The running system decides on a plan from what it has seen so far.
3. ``inspect(d, imos, plan_id)``: exactly K hulls are inspected and one
   outcome per hull, ``shadow`` or ``clean``, is returned (Section 1.1). A
   clean hull goes on cooldown (Section 1.3). A shadow hull is caught.
4. ``generate_ais(d)``: the day's AIS for every hull in service, including
   hulls caught today, which are still at sea until the end of the day.
   ``identity_changes(d)`` then lists the day's MMSI hand-overs, which the
   compliance stream (``simulator_compliance``) couples its events to.
5. ``end_day(d)``: caught hulls leave the fleet for good, and one replacement
   per catch is scheduled to enter before the decision on day
   ``d + replacement_delay_days``.

**What the running system may see.** Only the AIS messages and the
:class:`~shifting_hulls.schemas.InspectionResult` objects that ``inspect``
returns leave this class for the system (Section 1.1: the outcomes are the
only ground truth it ever sees). Everything else here (``hull``,
``day_counts``, ``is_eligible``) is hidden truth, meant for the evaluation
scripts and tests. The system keeps its own view of eligibility, built only
from the outcomes, in ``shifting_hulls.plan_validator``.

``inspect`` refuses a plan that breaks the rules instead of falling back:
the fallback to the scorer's top-K is the system's job, done before a plan
reaches the simulator (Section 1.3).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from shifting_hulls.schemas import InspectionOutcome, InspectionResult
from shifting_hulls.simulator_ais import EPOCH, generate_day
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_fleet import Hull, generate_fleet, generate_replacement
from shifting_hulls.simulator_history import generate_history, hull_history

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DayCounts:
    """Diagnostic counts for one simulated day (Sections 1.3 and 1.4).

    Everything except ``catches`` is taken at the start of the day, after
    replacements have entered and before the decision. ``catches`` is c_d,
    the number of shadow hulls caught that day. These counts use the hidden
    labels, so they belong to the evaluation, never to the running system.
    """

    day: int
    hulls_in_service: int
    active_shadow_count: int
    eligible_hulls: int
    eligible_shadow_hulls: int
    catches: int = 0


@dataclass(frozen=True)
class IdentityChange:
    """One hull handing over from one primary MMSI to another, as AIS shows it.

    ``at`` is when the new MMSI takes over: the start of ``day``. Three kinds
    of change are recorded, all visible to a system that reads AIS: the
    hand-over from a day-0 hull's newest prior MMSI at day 0, the same
    hand-over for a replacement on its entry day (Section 1.2), and MMSI
    churn during the run (``simulator_ais``). The compliance stream couples
    its events to these (``simulation_rules.md`` Section 4.2).
    """

    day: int
    imo: str
    old_mmsi: str
    new_mmsi: str
    at: datetime


class InspectionRefused(ValueError):
    """Raised when a plan breaks the inspection rules; ``reasons`` says how."""

    def __init__(self, day: int, reasons: Sequence[str]) -> None:
        self.day = day
        self.reasons = tuple(reasons)
        super().__init__(f"day {day}: plan refused: " + "; ".join(self.reasons))


class SimulatedWorld:
    """A seeded fleet plus the hidden state that the inspection rules act on.

    Days must be run in order from 0, each one as ``start_day``, at most one
    ``inspect``, optionally ``generate_ais``, then ``end_day``. Calling them
    out of order raises ``RuntimeError``, because the rules depend on the
    order (a catch leaves at the end of the day, a replacement enters before
    the next decision).
    """

    def __init__(self, seed: int, config: SimulatorConfig | None = None) -> None:
        self.seed = seed
        self.config = config or SimulatorConfig()
        self.fleet = generate_fleet(seed, self.config)
        #: Every hull that ever existed in this run, in service or not.
        self._hulls: dict[str, Hull] = {hull.imo: hull for hull in self.fleet.hulls}
        self._in_service: set[str] = set(self._hulls)
        self._entry_day: dict[str, int] = dict.fromkeys(self._hulls, 0)
        self._caught_day: dict[str, int] = {}
        self._eligible_from: dict[str, int] = {}
        self._pending: list[tuple[int, Hull]] = []
        self._retired_mmsis: set[str] = set()
        self._replacements = 0
        self._caught_today: list[str] = []
        self._open_day: int | None = None
        self._inspected = False
        self._next_day = 0
        self._counts: list[DayCounts] = []
        self._changes: list[IdentityChange] = [
            IdentityChange(0, hull.imo, hull.prior_mmsis[-1], hull.mmsi, EPOCH)
            for hull in self.fleet.hulls
            if hull.prior_mmsis
        ]

    # -- Public view: what a real office could also learn from AIS --------

    def warm_start(self) -> list[dict[str, object]]:
        """Return the day-0 fleet's warm-start AIS history, dated before ``EPOCH``."""
        return generate_history(self.fleet, self.config)

    def in_service_imos(self) -> tuple[str, ...]:
        """IMOs of the hulls in service right now, sorted.

        Carries no label. A real office sees the same set of vessels in AIS
        and port-call data. Sorted so that the order does not reveal which
        hulls entered late.
        """
        return tuple(sorted(self._in_service))

    # -- The daily cycle ---------------------------------------------------

    def start_day(self, day: int) -> list[dict[str, object]]:
        """Open ``day``: admit replacements that are due and record the counts.

        Returns the warm-start AIS history of the hulls that entered, dated
        before the start of ``day``, to publish before the day's decision.
        """
        if self._open_day is not None or day != self._next_day:
            raise RuntimeError(
                f"start_day({day}) out of order; the next day to start is {self._next_day}"
                + ("" if self._open_day is None else f" after end_day({self._open_day})")
            )
        self._open_day = day
        self._inspected = False

        entering = [hull for entry, hull in self._pending if entry <= day]
        self._pending = [(entry, hull) for entry, hull in self._pending if entry > day]
        history: list[dict[str, object]] = []
        entry_time = EPOCH + timedelta(days=day)
        for hull in entering:
            self.fleet.hulls.append(hull)
            self._in_service.add(hull.imo)
            history.extend(hull_history(hull, self.seed, self.config, end=entry_time))
            if hull.prior_mmsis:
                self._changes.append(
                    IdentityChange(day, hull.imo, hull.prior_mmsis[-1], hull.mmsi, entry_time)
                )

        in_service = [self._hulls[imo] for imo in self._in_service]
        eligible = [hull for hull in in_service if self.is_eligible(hull.imo, day)]
        self._counts.append(
            DayCounts(
                day=day,
                hulls_in_service=len(in_service),
                active_shadow_count=sum(hull.is_shadow for hull in in_service),
                eligible_hulls=len(eligible),
                eligible_shadow_hulls=sum(hull.is_shadow for hull in eligible),
            )
        )
        return history

    def inspect(
        self, day: int, imos: Sequence[str], plan_id: str
    ) -> list[InspectionResult]:
        """Inspect exactly K hulls, given by IMO, and return one outcome each.

        The result for each hull carries its current primary MMSI, and is
        reported at the end of ``day`` (available to the system from day
        ``d + 1``, plan Section 2.2). Raises :class:`InspectionRefused`, and
        changes nothing, if the plan has the wrong size, repeats a hull, or
        names a hull that is not in service or is on cooldown.
        """
        self._require_open(day, "inspect")
        if self._inspected:
            raise RuntimeError(f"day {day} has already been inspected")
        reasons = self._plan_problems(day, imos)
        if reasons:
            raise InspectionRefused(day, reasons)
        self._inspected = True

        reported_at = EPOCH + timedelta(days=day + 1)
        results: list[InspectionResult] = []
        for imo in imos:
            hull = self._hulls[imo]
            if hull.is_shadow:
                outcome = InspectionOutcome.shadow
                self._caught_day[imo] = day
                self._caught_today.append(imo)
            else:
                outcome = InspectionOutcome.clean
                self._eligible_from[imo] = day + self.config.clean_cooldown_days
            results.append(
                InspectionResult(
                    day=day,
                    plan_id=plan_id,
                    imo=imo,
                    mmsi=hull.mmsi,
                    outcome=outcome,
                    reported_at=reported_at,
                )
            )
        self._counts[-1] = replace(self._counts[-1], catches=len(self._caught_today))
        return results

    def generate_ais(self, day: int) -> list[dict[str, object]]:
        """Return the AIS messages of every hull in service on ``day``."""
        self._require_open(day, "generate_ais")
        before = {hull.imo: hull.mmsi for hull in self.fleet.hulls}
        messages = generate_day(self.fleet, day, self.config)
        for hull in self.fleet.hulls:
            if hull.mmsi != before[hull.imo]:
                self._retired_mmsis.add(before[hull.imo])
                self._changes.append(
                    IdentityChange(
                        day, hull.imo, before[hull.imo], hull.mmsi, EPOCH + timedelta(days=day)
                    )
                )
        return messages

    def identity_changes(self, day: int) -> tuple[IdentityChange, ...]:
        """The primary-MMSI hand-overs recorded for ``day`` so far, in order.

        Complete for ``day`` once ``generate_ais(day)`` has run: the entry
        hand-overs are recorded by ``start_day`` and the churn by
        ``generate_ais``.
        """
        return tuple(change for change in self._changes if change.day == day)

    def end_day(self, day: int) -> DayCounts:
        """Close ``day``: caught hulls leave, and their replacements are scheduled."""
        self._require_open(day, "end_day")
        if self._caught_today:
            caught = set(self._caught_today)
            self.fleet.hulls = [hull for hull in self.fleet.hulls if hull.imo not in caught]
            self._in_service -= caught
            self._schedule_replacements(
                len(self._caught_today), day + self.config.replacement_delay_days
            )
        self._caught_today = []
        self._open_day = None
        self._next_day = day + 1

        counts = self._counts[-1]
        logger.info(
            "day %d: eligible_hulls=%d eligible_shadow_hulls=%d "
            "active_shadow_count=%d catches=%d",
            counts.day,
            counts.eligible_hulls,
            counts.eligible_shadow_hulls,
            counts.active_shadow_count,
            counts.catches,
        )
        return counts

    # -- Hidden truth, for the evaluation and tests ------------------------

    @property
    def day_counts(self) -> tuple[DayCounts, ...]:
        """The counts of every day started so far, in day order."""
        return tuple(self._counts)

    def hull(self, imo: str) -> Hull:
        """Return any hull of this run by IMO, in service, caught or pending."""
        return self._hulls[imo]

    def is_eligible(self, imo: str, day: int) -> bool:
        """Whether hull ``imo`` may be inspected on ``day`` under the hidden state."""
        return imo in self._in_service and self._eligible_from.get(imo, day) <= day

    def caught_day(self, imo: str) -> int | None:
        """The day hull ``imo`` was caught, or ``None`` if it has not been."""
        return self._caught_day.get(imo)

    def entry_day(self, imo: str) -> int:
        """The day hull ``imo`` entered (0 for the day-0 fleet)."""
        return self._entry_day[imo]

    # -- Internals ---------------------------------------------------------

    def _require_open(self, day: int, action: str) -> None:
        if self._open_day != day:
            raise RuntimeError(
                f"{action}({day}) called while day {self._open_day} is open; "
                "call start_day first and run days in order"
            )

    def _plan_problems(self, day: int, imos: Sequence[str]) -> list[str]:
        budget = self.config.inspection_budget
        reasons: list[str] = []
        if len(imos) != budget:
            reasons.append(f"plan has {len(imos)} hulls, expected exactly K = {budget}")
        seen: set[str] = set()
        for imo in imos:
            if imo in seen:
                reasons.append(f"hull {imo} is listed twice")
                continue
            seen.add(imo)
            caught = self._caught_day.get(imo)
            if caught is not None:
                reasons.append(f"hull {imo} was caught on day {caught} and has left the fleet")
            elif imo not in self._in_service:
                reasons.append(f"hull {imo} is not in service")
            elif not self.is_eligible(imo, day):
                reasons.append(
                    f"hull {imo} is on cooldown until day {self._eligible_from[imo]}"
                )
        return reasons

    def _schedule_replacements(self, count: int, entry_day: int) -> None:
        """Mint ``count`` replacement shadow hulls that enter on ``entry_day``."""
        used_imo = set(self._hulls)
        used_mmsi = set(self._retired_mmsis)
        for hull in self._hulls.values():
            used_mmsi.add(hull.mmsi)
            used_mmsi.update(hull.prior_mmsis)
            if hull.secondary_mmsi is not None:
                used_mmsi.add(hull.secondary_mmsi)
        for _ in range(count):
            hull = generate_replacement(
                self.seed, self._replacements, self.config, used_mmsi, used_imo
            )
            self._replacements += 1
            self._hulls[hull.imo] = hull
            self._entry_day[hull.imo] = entry_day
            self._pending.append((entry_day, hull))
