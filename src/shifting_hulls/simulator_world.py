"""The simulator's hidden world: inspections, catches, replacement, turnover, cooldown, adaptation.

Implements ``docs/specs/simulation_rules.md`` Sections 1 and 3 on top of the fleet
(``simulator_fleet``), warm-start history (``simulator_history``) and AIS
(``simulator_ais``) generators. One simulated day ``d`` runs in this order:

1. ``start_day(d)``: newcomers due by day ``d`` enter the fleet. A shadow
   newcomer may enter adapted, with thinned history (Section 3). Their
   warm-start history is returned, dated before the start of day ``d``, so
   it can be published before the decision (Section 1.2). The day's
   start-of-day counts are recorded.
2. The running system decides on a plan from what it has seen so far.
3. ``inspect(d, imos, plan_id)``: exactly K hulls are inspected and one
   outcome per hull, ``shadow`` or ``clean``, is returned (Section 1.1). A
   clean hull goes on cooldown (Section 1.3). A shadow hull is caught. With
   ``clean_turnover: matched``, (N - S) / S clean hulls per catch, chosen at
   random, leave the fleet at once and send no AIS that day.
4. ``generate_ais(d)``: the day's AIS for every hull in service, including
   hulls caught today, which are still at sea until the end of the day.
   ``identity_changes(d)`` then lists the day's MMSI hand-overs, which the
   compliance stream (``simulator_compliance``) couples its events to.
5. ``end_day(d)``: caught hulls leave the fleet for good. If any hull was
   caught, the uncaught shadow hulls may adapt (Section 3). One shadow
   replacement per catch, and one new clean hull per clean hull that left,
   are scheduled to enter before the decision on day
   ``d + replacement_delay_days``.

**Adaptation** (Section 3, D35, proposed) is the drift. After a day with a
catch, each uncaught shadow hull that has not adapted yet adapts with
``adapt_prob``, from a stream keyed on the seed, the day and the hull, and
shows it from day ``d + adapt_delay_days`` for the rest of the run: its
daily probability of an AIS gap is multiplied by ``adapt_gap_multiplier``
(``simulator_ais``). Its identity history was published when it entered
and cannot be taken back, so the shorter visible history applies where
history is still to be published: a shadow newcomer enters adapted with the adapted
share of the shadow fleet it joins, publishes each prior identity with
probability ``adapt_visible_history_multiplier``, and has the doubled gap
probability from entry. At most ``adapt_max_fraction`` of the day's active
shadow fleet (S under the default replacement delay) are adapted at once; a
caught adapted hull frees its place. The running system is never told who
adapted; only ``DayCounts.adapted_hulls`` records it, for the evaluation.

**Why clean hulls turn over too** (Section 1.2 as changed on 13 Dec 2026,
proposed). If only shadow hulls entered mid-run, every newcomer would be a
shadow hull, and "new in the data" alone would catch about 9 per 20 slots.
Matched turnover makes newcomers shadow at the fleet's base rate S / N, so
being new says no more about the label than being in the fleet does. A
newcomer's label still shows through its warm-start history, exactly as a
day-0 hull's does (shadow priors differ from clean ones); that is the signal
the scorer is meant to find.

**What the running system may see.** Only the AIS messages and the
:class:`~shifting_hulls.schemas.InspectionResult` objects that ``inspect``
returns leave this class for the system (Section 1.1: the outcomes are the
only ground truth it ever sees). Everything else here (``hull``,
``day_counts``, ``is_eligible``) is hidden truth, meant for the evaluation
scripts and tests. The system keeps its own view of eligibility, built only
from the outcomes and AIS, in ``shifting_hulls.plan_validator``. The AIS is
not label-free: what it shows (which hulls appear, churn, gaps) is shaped by
the labels, which is the point of the simulation.

``inspect`` refuses a plan that breaks the rules instead of falling back:
the fallback to the scorer's top-K is the system's job, done before a plan
reaches the simulator (Section 1.3). The one hull that has left the fleet and
is still inspected is a retired clean hull the system cannot yet know is
gone; see ``inspect``.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

from shifting_hulls.schemas import InspectionOutcome, InspectionResult
from shifting_hulls.simrng import derive_rng
from shifting_hulls.simulator_ais import EPOCH, generate_day, in_label_free_order
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_fleet import Hull, generate_fleet, generate_replacement
from shifting_hulls.simulator_history import generate_history, hull_history

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DayCounts:
    """Diagnostic counts for one simulated day (Sections 1.3 and 1.4).

    Everything except ``catches`` is taken at the start of the day, after
    replacements have entered and before the decision. ``catches`` is c_d,
    the number of shadow hulls caught that day, ``clean_retired`` the clean
    hulls that left with them (matched turnover), and ``inspected_retired``
    the inspections spent on clean hulls that had already left. These counts
    use the hidden labels, so they belong to the evaluation, never to the
    running system. ``adapted_hulls`` is the number of hulls in service that
    show adapted behaviour on the day (Section 3), out of
    ``active_shadow_count``.
    """

    day: int
    hulls_in_service: int
    active_shadow_count: int
    eligible_hulls: int
    eligible_shadow_hulls: int
    catches: int = 0
    clean_retired: int = 0
    inspected_retired: int = 0
    adapted_hulls: int = 0


@dataclass(frozen=True)
class IdentityChange:
    """One hull handing over from one primary MMSI to another, as AIS shows it.

    ``at`` is when the new MMSI takes over: the start of ``day``. Three kinds
    of change are recorded, all visible to a system that reads AIS: the
    hand-over from a day-0 hull's newest prior MMSI at day 0, the same
    hand-over for a replacement on its entry day (Section 1.2), and MMSI
    churn during the run (``simulator_ais``). ``kind`` says which:
    ``warm_start``, ``entry`` or ``churn``. The compliance stream couples its
    events to the in-run kinds, ``entry`` and ``churn`` (``simulation_rules.md``
    Section 4.2, D19).
    """

    day: int
    imo: str
    old_mmsi: str
    new_mmsi: str
    at: datetime
    kind: Literal["warm_start", "entry", "churn"] = "churn"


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
        #: Every identifier issued in this run, so newcomers never reuse one.
        self._used_imo: set[str] = set(self._hulls)
        self._used_mmsi: set[str] = set()
        for hull in self.fleet.hulls:
            self._reserve_mmsis(hull)
        self._replacements = 0
        self._clean_newcomers = 0
        self._turnover_carry = 0
        self._left_day: dict[str, int] = {}
        self._caught_today: list[str] = []
        self._retired_today = 0
        self._ais_generated = False
        self._open_day: int | None = None
        self._inspected = False
        self._next_day = 0
        self._counts: list[DayCounts] = []
        self._changes: list[IdentityChange] = [
            IdentityChange(0, hull.imo, hull.prior_mmsis[-1], hull.mmsi, EPOCH, "warm_start")
            for hull in self.fleet.hulls
            if hull.prior_mmsis
        ]

    # -- Public view: what a real office could also learn from AIS --------

    def warm_start(self) -> list[dict[str, object]]:
        """Return the day-0 fleet's warm-start AIS history, dated before ``EPOCH``."""
        return generate_history(self.fleet, self.config)

    def in_service_imos(self) -> tuple[str, ...]:
        """IMOs of the hulls in service right now, sorted.

        This is hidden state, not something the running system reads. The
        in-process loop (``closed_loop``) uses it as a shortcut for "the hulls
        seen in AIS lately", which is what the system has. The two differ for
        a live hull silent through the validator's liveness window and for a
        retired hull still inside it. The set is not label-free in itself: it
        changes when hulls are caught or retired and when newcomers enter,
        which is why matched clean turnover exists. Sorted so that the order
        does not reveal which hulls entered late.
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
        self._ais_generated = False

        entering = [hull for entry, hull in self._pending if entry <= day]
        self._pending = [(entry, hull) for entry, hull in self._pending if entry > day]
        if self.config.adaptation_enabled:
            self._adapt_newcomers(day, entering)
        # Newcomers are scheduled shadow first; admit them in an order that
        # does not depend on the label.
        derive_rng(self.seed, "entry-order", day).shuffle(entering)
        history: list[dict[str, object]] = []
        entry_time = EPOCH + timedelta(days=day)
        for hull in entering:
            self.fleet.hulls.append(hull)
            self._in_service.add(hull.imo)
            history.extend(hull_history(hull, self.seed, self.config, end=entry_time))
            if hull.prior_mmsis:
                self._changes.append(
                    IdentityChange(
                        day, hull.imo, hull.prior_mmsis[-1], hull.mmsi, entry_time, "entry"
                    )
                )
        history = in_label_free_order(history)

        in_service = [self._hulls[imo] for imo in self._in_service]
        eligible = [hull for hull in in_service if self.is_eligible(hull.imo, day)]
        self._counts.append(
            DayCounts(
                day=day,
                hulls_in_service=len(in_service),
                active_shadow_count=sum(hull.is_shadow for hull in in_service),
                eligible_hulls=len(eligible),
                eligible_shadow_hulls=sum(hull.is_shadow for hull in eligible),
                adapted_hulls=sum(hull.adapted_on(day) for hull in in_service),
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
        names a hull that was caught, was never in service or is on cooldown.

        A clean hull retired by the matched turnover is the exception. The
        system only learns that it left when its AIS has been silent for the
        validator's liveness window, so a plan may name it a day or two after
        it left. It is then inspected like any clean hull: the outcome is
        ``clean`` (which it is), the slot is used, it goes on cooldown, and it
        stays out of the fleet. ``DayCounts.inspected_retired`` counts these.
        """
        self._require_open(day, "inspect")
        if self._inspected:
            raise RuntimeError(f"day {day} has already been inspected")
        if self._ais_generated:
            raise RuntimeError(f"inspect({day}) must come before generate_ais({day})")
        reasons = self._plan_problems(day, imos)
        if reasons:
            raise InspectionRefused(day, reasons)
        self._inspected = True

        reported_at = EPOCH + timedelta(days=day + 1)
        results: list[InspectionResult] = []
        inspected_retired = 0
        for imo in imos:
            hull = self._hulls[imo]
            if hull.is_shadow:
                outcome = InspectionOutcome.shadow
                self._caught_day[imo] = day
                self._caught_today.append(imo)
            else:
                outcome = InspectionOutcome.clean
                self._eligible_from[imo] = day + self.config.clean_cooldown_days
                inspected_retired += imo in self._left_day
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
        retired = self._retire_clean_hulls(day, len(self._caught_today))
        self._counts[-1] = replace(
            self._counts[-1],
            catches=len(self._caught_today),
            clean_retired=retired,
            inspected_retired=inspected_retired,
        )
        return results

    def generate_ais(self, day: int) -> list[dict[str, object]]:
        """Return the AIS messages of every hull in service on ``day``."""
        self._require_open(day, "generate_ais")
        self._ais_generated = True
        before = {hull.imo: hull.mmsi for hull in self.fleet.hulls}
        messages = generate_day(self.fleet, day, self.config)
        for hull in self.fleet.hulls:
            if hull.mmsi != before[hull.imo]:
                self._used_mmsi.add(hull.mmsi)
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
        """Close ``day``: caught hulls leave, and all newcomers are scheduled."""
        self._require_open(day, "end_day")
        entry = day + self.config.replacement_delay_days
        if self._caught_today:
            self._remove(self._caught_today)
            if self.config.adaptation_enabled:
                self._adapt_after_catch(day)
            self._schedule_newcomers(len(self._caught_today), entry, is_shadow=True)
        if self._retired_today:
            self._schedule_newcomers(self._retired_today, entry, is_shadow=False)
        self._caught_today = []
        self._retired_today = 0
        self._open_day = None
        self._next_day = day + 1

        counts = self._counts[-1]
        logger.info(
            "day %d: eligible_hulls=%d eligible_shadow_hulls=%d "
            "active_shadow_count=%d catches=%d clean_retired=%d inspected_retired=%d "
            "adapted_hulls=%d",
            counts.day,
            counts.eligible_hulls,
            counts.eligible_shadow_hulls,
            counts.active_shadow_count,
            counts.catches,
            counts.clean_retired,
            counts.inspected_retired,
            counts.adapted_hulls,
        )
        return counts

    # -- Hidden truth, for the evaluation and tests ------------------------

    @property
    def day_counts(self) -> tuple[DayCounts, ...]:
        """The counts of every day started so far, in day order."""
        return tuple(self._counts)

    def hull(self, imo: str) -> Hull:
        """Return any hull of this run by IMO, in service, departed or pending."""
        return self._hulls[imo]

    def shadow_imos(self) -> frozenset[str]:
        """The IMOs of every shadow hull of this run so far, in service or not."""
        return frozenset(imo for imo, hull in self._hulls.items() if hull.is_shadow)

    def is_eligible(self, imo: str, day: int) -> bool:
        """Whether hull ``imo`` may be inspected on ``day`` under the hidden state."""
        return imo in self._in_service and self._eligible_from.get(imo, day) <= day

    def caught_day(self, imo: str) -> int | None:
        """The day hull ``imo`` was caught, or ``None`` if it has not been."""
        return self._caught_day.get(imo)

    def left_day(self, imo: str) -> int | None:
        """The day hull ``imo`` left the fleet, caught or retired, or ``None``."""
        caught = self._caught_day.get(imo)
        return caught if caught is not None else self._left_day.get(imo)

    def entry_day(self, imo: str) -> int:
        """The day hull ``imo`` entered (0 for the day-0 fleet)."""
        return self._entry_day[imo]

    def entry_days(self) -> dict[str, int]:
        """The entry day of every hull that has entered so far (0 for the day-0 fleet)."""
        pending = {hull.imo for _, hull in self._pending}
        return {imo: day for imo, day in self._entry_day.items() if imo not in pending}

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
            elif imo in self._left_day:
                # A retired clean hull: the system can still believe it is
                # in service, so it may be inspected (see ``inspect``).
                until = self._eligible_from.get(imo, day)
                if until > day:
                    reasons.append(f"hull {imo} is on cooldown until day {until}")
            elif imo not in self._in_service:
                reasons.append(f"hull {imo} is not in service")
            elif not self.is_eligible(imo, day):
                reasons.append(
                    f"hull {imo} is on cooldown until day {self._eligible_from[imo]}"
                )
        return reasons

    def _reserve_mmsis(self, hull: Hull) -> None:
        self._used_mmsi.add(hull.mmsi)
        self._used_mmsi.update(hull.prior_mmsis)
        if hull.secondary_mmsi is not None:
            self._used_mmsi.add(hull.secondary_mmsi)

    def _remove(self, imos: Sequence[str]) -> None:
        gone = set(imos)
        self.fleet.hulls = [hull for hull in self.fleet.hulls if hull.imo not in gone]
        self._in_service -= gone

    def _retire_clean_hulls(self, day: int, catches: int) -> int:
        """Retire the clean hulls matched to today's catches; return how many.

        (N - S) / S per catch, with the fractional part carried to the next
        catch so the long-run ratio is exact (19 per catch at the defaults).
        The hulls are drawn uniformly from every clean hull in service,
        including any inspected today, from a stream keyed on the seed and the
        day, so two methods with the same catch counts so far retire the same
        hulls. They leave at once and send no AIS today, so a system that
        tracks AIS presence sees them gone by the next decision.
        """
        if self.config.clean_turnover != "matched" or catches == 0:
            return 0
        n_shadow = self.config.n_shadow
        total = catches * (self.config.n_hulls - n_shadow) + self._turnover_carry
        count, self._turnover_carry = divmod(total, n_shadow)
        candidates = sorted(
            imo for imo in self._in_service if not self._hulls[imo].is_shadow
        )
        rng = derive_rng(self.seed, "clean-turnover", day)
        retirees = rng.sample(candidates, min(count, len(candidates)))
        for imo in retirees:
            self._left_day[imo] = day
        self._remove(retirees)
        self._retired_today = len(retirees)
        return len(retirees)

    def _adaptation_room(self, active_shadow: int) -> int:
        """How many more hulls may adapt before the cap (Section 3.1).

        The cap is ``adapt_max_fraction`` of ``active_shadow``, the day's
        active shadow fleet: the shadow hulls in service at the start of the
        day (``DayCounts.active_shadow_count``). That is S under the default
        one-day replacement delay and fewer while replacements are pending
        under a longer one (Section 1.2). Hulls in service that have adapted
        count against the cap, including those whose change shows only from
        a later day; a caught hull has left, so it frees its place.
        """
        cap = math.floor(self.config.adapt_max_fraction * active_shadow)
        adapted = sum(
            self._hulls[imo].adapted_from_day is not None for imo in self._in_service
        )
        return max(0, cap - adapted)

    def _adapt_after_catch(self, day: int) -> None:
        """After a catch on ``day``, let the uncaught shadow hulls adapt (Section 3.1).

        Called once the day's caught hulls have left. Each candidate draws
        from a stream keyed on the seed, the day and its IMO, so a hull's
        draw does not depend on which other hulls are candidates. Candidates
        go in IMO order, so which ones adapt once the cap is reached is
        deterministic.
        """
        candidates = sorted(
            imo
            for imo in self._in_service
            if self._hulls[imo].is_shadow and self._hulls[imo].adapted_from_day is None
        )
        room = self._adaptation_room(self._counts[-1].active_shadow_count)
        shows_from = day + self.config.adapt_delay_days
        for imo in candidates:
            if room == 0:
                break
            if derive_rng(self.seed, "adaptation", day, imo).random() < self.config.adapt_prob:
                self._hulls[imo].adapted_from_day = shows_from
                room -= 1

    def _adapt_newcomers(self, day: int, entering: Sequence[Hull]) -> None:
        """Let shadow newcomers enter adapted, with thinned history (Section 3, D35).

        A newcomer's history is published at entry, which is the one moment
        it can still be shortened. It enters adapted with probability equal
        to the share of the shadow hulls in service that show adapted
        behaviour on ``day``, within the cap. An adapted newcomer keeps each
        prior MMSI with probability ``adapt_visible_history_multiplier`` (its
        current identity is not a prior one, so it always stays) and shows
        the doubled gap probability from ``day``. The draws come from a
        stream keyed on the seed and the newcomer's IMO.
        """
        shadow = [self._hulls[imo] for imo in self._in_service if self._hulls[imo].is_shadow]
        if not shadow:
            return
        share = sum(hull.adapted_on(day) for hull in shadow) / len(shadow)
        # The day's active shadow fleet: the hulls in service and those entering now.
        room = self._adaptation_room(len(shadow) + sum(h.is_shadow for h in entering))
        keep = self.config.adapt_visible_history_multiplier
        for hull in sorted((h for h in entering if h.is_shadow), key=lambda h: h.imo):
            if room == 0:
                break
            rng = derive_rng(self.seed, "adaptation-entry", hull.imo)
            if rng.random() < share:
                hull.adapted_from_day = day
                hull.prior_mmsis = tuple(m for m in hull.prior_mmsis if rng.random() < keep)
                room -= 1

    def _schedule_newcomers(self, count: int, entry_day: int, *, is_shadow: bool) -> None:
        """Mint ``count`` new hulls of one kind that enter on ``entry_day``."""
        for _ in range(count):
            index = self._replacements if is_shadow else self._clean_newcomers
            hull = generate_replacement(
                self.seed,
                index,
                self.config,
                self._used_mmsi,
                self._used_imo,
                is_shadow=is_shadow,
            )
            if is_shadow:
                self._replacements += 1
            else:
                self._clean_newcomers += 1
            self._hulls[hull.imo] = hull
            self._entry_day[hull.imo] = entry_day
            self._pending.append((entry_day, hull))
