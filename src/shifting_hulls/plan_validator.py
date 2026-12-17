"""The plan validator and its fallback, built only from what the system knows.

Every daily plan, from a baseline, the stub agent or the real agent, passes
through :func:`decide_plan` before it reaches the simulator (plan Section 3.1,
step 3). It is the code behind the agent's ``submit_inspection_plan`` tool as
well as ``scripts/pipeline/run_day.py``. A plan is invalid if it does not
have exactly K items, names an identifier that cannot be linked to a known
hull, names a hull that has left the fleet or is on cooldown, or names the
same hull twice, including twice under two identities
(``simulation_rules.md`` Sections 1.3 and 1.5). An invalid plan is replaced by
the scorer's top-K over eligible hulls, and both are logged.

**What this module may know.** The running system never sees the simulator's
hidden fleet table (Section 1.1). So eligibility here comes from the system's
own inspection outcomes (:class:`InspectionLedger`): a hull with a ``shadow``
outcome was caught and has left the fleet, and a hull with a ``clean``
outcome is blocked for the cooldown, which is a public rule. A hull can also
leave the fleet without being inspected (the matched clean turnover of
Section 1.2). The system cannot know that from outcomes, only from AIS: a hull
that sent nothing during the last ``liveness_days`` days before the decision
(default :data:`DEFAULT_LIVENESS_DAYS`, 3) is treated as having left. Within
that window a retired hull can still be planned; the simulator then reports
it ``clean`` and the slot is used (``docs/decisions.md`` D12). Identities come
from the links the system has seen itself, an AIS record that carries both
an MMSI and an IMO (:func:`identity_map`). Nothing here imports the simulator.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import psycopg

from shifting_hulls.schemas import InspectionOutcome, InspectionResult

logger = logging.getLogger(__name__)

#: A hull with no AIS during this many days before a decision is treated as
#: having left the fleet. The window trades two errors. A retired clean hull
#: stays plan-able for ``window - 1`` days after it leaves (the simulator
#: then reports it ``clean``, a wasted inspection; see ``simulator_world``).
#: A live hull that is silent for the whole window is wrongly blocked. With
#: whole-day silences on about 1.3% of hull-days (the fitted gap model of
#: issue #14), a 1-day window would block about 13 live hulls a day; three
#: silent days in a row are rare enough to ignore, while a retired hull is
#: plan-able for at most 2 days.
DEFAULT_LIVENESS_DAYS = 3


@dataclass
class InspectionLedger:
    """Per-hull eligibility, from the system's own outcomes and AIS sightings.

    Hulls are keyed by IMO, as in the inspection results. ``record`` and
    ``record_sightings`` are idempotent, so replaying the same inputs gives
    the same ledger. With ``liveness_days`` set, a hull must also have been
    seen in AIS during the last ``liveness_days`` days before the decision;
    ``None`` switches that check off.
    """

    clean_cooldown_days: int = 7
    liveness_days: int | None = None
    _caught_day: dict[str, int] = field(default_factory=dict, init=False, repr=False)
    _last_clean_day: dict[str, int] = field(default_factory=dict, init=False, repr=False)
    _last_seen_day: dict[str, int] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.liveness_days is not None and self.liveness_days < 1:
            raise ValueError(f"liveness_days must be 1 or more, got {self.liveness_days}")

    def record(self, day: int, imo: str, outcome: InspectionOutcome | str) -> None:
        """Add one inspection outcome."""
        if InspectionOutcome(outcome) is InspectionOutcome.shadow:
            self._caught_day[imo] = min(day, self._caught_day.get(imo, day))
        else:
            self._last_clean_day[imo] = max(day, self._last_clean_day.get(imo, day))

    def record_results(self, results: Iterable[InspectionResult]) -> None:
        """Add the outcomes of a batch of inspection results."""
        for result in results:
            self.record(result.day, result.imo, result.outcome)

    def record_sightings(self, day: int, imos: Iterable[str]) -> None:
        """Note that hulls ``imos`` sent AIS during ``day`` (-1 for the day before day 0)."""
        for imo in imos:
            self._last_seen_day[imo] = max(day, self._last_seen_day.get(imo, day))

    def caught_day(self, imo: str) -> int | None:
        """The day hull ``imo`` was caught, or ``None``."""
        return self._caught_day.get(imo)

    def blocked_reason(self, imo: str, day: int) -> str | None:
        """Why hull ``imo`` may not be inspected on ``day``, or ``None`` if it may."""
        caught = self._caught_day.get(imo)
        if caught is not None:
            return f"was caught on day {caught} and has left the fleet"
        last_clean = self._last_clean_day.get(imo)
        if last_clean is not None:
            until = last_clean + self.clean_cooldown_days
            if day < until:
                return (
                    f"was inspected clean on day {last_clean} and is on cooldown "
                    f"until day {until}"
                )
        if self.liveness_days is not None:
            seen = self._last_seen_day.get(imo)
            if seen is None or seen < day - self.liveness_days:
                days = "day" if self.liveness_days == 1 else f"{self.liveness_days} days"
                return (
                    f"sent no AIS during the {days} before day {day} and is treated "
                    "as having left the fleet"
                )
        return None

    def is_eligible(self, imo: str, day: int) -> bool:
        """Whether hull ``imo`` may be inspected on ``day``."""
        return self.blocked_reason(imo, day) is None


def identity_map(links: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Map every identifier the system has linked to a hull onto that hull's IMO.

    ``links`` are ``(mmsi, imo)`` pairs seen together in AIS. Each IMO maps to
    itself. An MMSI linked to more than one IMO is left out, so a plan that
    names it is rejected as unresolvable rather than guessed at.
    """
    hulls_by_mmsi: dict[str, set[str]] = {}
    imos: set[str] = set()
    for mmsi, imo in links:
        hulls_by_mmsi.setdefault(mmsi, set()).add(imo)
        imos.add(imo)
    identities = {imo: imo for imo in imos}
    for mmsi, linked in hulls_by_mmsi.items():
        if len(linked) == 1:
            identities[mmsi] = next(iter(linked))
    return identities


@dataclass(frozen=True)
class PlanCheck:
    """The verdict on one proposed plan.

    ``hulls`` holds the IMO each item resolved to, in plan order, for the
    items that resolved. ``reasons`` is empty when the plan is valid.
    """

    hulls: tuple[str, ...]
    reasons: tuple[str, ...]

    @property
    def valid(self) -> bool:
        return not self.reasons


def _describe(item: str, imo: str) -> str:
    return f"hull {imo}" if item == imo else f"{item} (hull {imo})"


def validate_plan(
    day: int,
    items: Sequence[str],
    *,
    budget: int,
    ledger: InspectionLedger,
    identities: Mapping[str, str],
) -> PlanCheck:
    """Check a proposed plan for ``day`` and say why it is invalid, if it is.

    ``items`` are identifiers, an IMO or an MMSI, one per hull. Every problem
    is reported, not just the first, so the agent's log shows the whole
    picture.
    """
    reasons: list[str] = []
    if len(items) != budget:
        reasons.append(f"plan has {len(items)} items, expected exactly K = {budget}")

    hulls: list[str] = []
    first_item_for: dict[str, str] = {}
    for item in items:
        imo = identities.get(item)
        if imo is None:
            reasons.append(f"{item}: unknown hull, no AIS record links it to a known hull")
            continue
        hulls.append(imo)
        if imo in first_item_for:
            first = first_item_for[imo]
            if first == item:
                reasons.append(f"{_describe(item, imo)} is listed twice")
            else:
                reasons.append(
                    f"{first} and {item} are two identities of the same hull {imo}; "
                    "one hull is one plan item (simulation_rules.md 1.5)"
                )
            continue
        first_item_for[imo] = item
        blocked = ledger.blocked_reason(imo, day)
        if blocked is not None:
            reasons.append(f"{_describe(item, imo)} {blocked}")
    return PlanCheck(hulls=tuple(hulls), reasons=tuple(reasons))


def eligible_top_k(
    day: int, ranked: Iterable[str], *, budget: int, ledger: InspectionLedger
) -> tuple[str, ...]:
    """The top-K of a ranking over eligible hulls (``ranked`` holds IMOs, best first).

    This is a ranking baseline's own plan, and the scorer's top-K that
    replaces an invalid plan. It can be shorter than ``budget`` only when
    fewer eligible hulls are known.
    """
    plan: list[str] = []
    for imo in ranked:
        if imo not in plan and ledger.is_eligible(imo, day):
            plan.append(imo)
            if len(plan) == budget:
                break
    return tuple(plan)


@dataclass(frozen=True)
class PlanDecision:
    """What the validator did with one day's proposal.

    ``hulls`` is the plan that goes to the simulator, as IMOs: the proposal
    when it was valid, otherwise the fallback. ``reasons`` explains a
    rejection and is empty when the proposal was accepted.
    """

    day: int
    proposed: tuple[str, ...]
    hulls: tuple[str, ...]
    reasons: tuple[str, ...] = ()

    @property
    def fell_back(self) -> bool:
        return bool(self.reasons)


def decide_plan(
    day: int,
    proposed: Sequence[str],
    ranked: Iterable[str],
    *,
    budget: int,
    ledger: InspectionLedger,
    identities: Mapping[str, str],
) -> PlanDecision:
    """Accept ``proposed`` if it is valid, otherwise fall back to the scorer's top-K.

    ``ranked`` is the scorer's ranking for the day, IMOs best first. Both an
    invalid proposal and the fallback are logged here; the caller also stores
    them (``shifting_hulls.plans.write_decision``).
    """
    check = validate_plan(day, proposed, budget=budget, ledger=ledger, identities=identities)
    if check.valid:
        return PlanDecision(day=day, proposed=tuple(proposed), hulls=check.hulls)
    fallback = eligible_top_k(day, ranked, budget=budget, ledger=ledger)
    logger.warning(
        "day %d: invalid plan %s rejected: %s; falling back to the scorer's top-%d %s",
        day,
        list(proposed),
        "; ".join(check.reasons),
        budget,
        list(fallback),
    )
    if len(fallback) < budget:
        logger.warning(
            "day %d: only %d eligible hulls are known, the fallback plan is short",
            day,
            len(fallback),
        )
    return PlanDecision(
        day=day, proposed=tuple(proposed), hulls=fallback, reasons=check.reasons
    )


def load_ledger(
    conn: psycopg.Connection,
    day: int,
    clean_cooldown_days: int,
    *,
    before: datetime | None = None,
    identities: Mapping[str, str] | None = None,
    liveness_days: int | None = DEFAULT_LIVENESS_DAYS,
) -> InspectionLedger:
    """Build the ledger for the decision on ``day`` from stored results and AIS.

    Uses results of days before ``day`` only: a day's results are reported at
    its end and available from the next day (plan Section 2.2). With
    ``liveness_days`` set, it also records which hulls sent AIS in that many
    days before ``before``, the start of ``day`` (required then);
    ``identities`` defaults to :func:`load_identities` at ``before``.
    """
    ledger = InspectionLedger(
        clean_cooldown_days=clean_cooldown_days, liveness_days=liveness_days
    )
    rows = conn.execute(
        "SELECT day, imo, outcome FROM clean_results WHERE day < %s ORDER BY day",
        (day,),
    ).fetchall()
    for result_day, imo, outcome in rows:
        ledger.record(result_day, imo, outcome)
    if liveness_days is not None:
        if before is None:
            raise ValueError("load_ledger needs `before` to check liveness")
        if identities is None:
            identities = load_identities(conn, before)
        record_recent_sightings(conn, ledger, day, identities, before)
    return ledger


def load_identities(conn: psycopg.Connection, before: datetime) -> dict[str, str]:
    """The identifier-to-hull map from AIS rows with ``ts < before`` (see :func:`identity_map`)."""
    rows = conn.execute(
        "SELECT DISTINCT mmsi, imo FROM clean_ais WHERE imo IS NOT NULL AND ts < %s",
        (before,),
    ).fetchall()
    return identity_map((mmsi, imo) for mmsi, imo in rows)


def record_recent_sightings(
    conn: psycopg.Connection,
    ledger: InspectionLedger,
    day: int,
    identities: Mapping[str, str],
    before: datetime,
) -> None:
    """Record which hulls sent AIS in the ``liveness_days`` days before ``before``.

    ``before`` is the start of the decision day ``day``. A row counts for its
    hull through its IMO, or through its MMSI when the IMO is missing and the
    MMSI is linked to one hull in ``identities``.
    """
    window = ledger.liveness_days or DEFAULT_LIVENESS_DAYS
    rows = conn.execute(
        "SELECT DISTINCT imo, mmsi, "
        "floor(extract(epoch FROM ts - %s) / 86400)::int AS days_before "
        "FROM clean_ais WHERE ts >= %s AND ts < %s",
        (before, before - timedelta(days=window), before),
    ).fetchall()
    for imo, mmsi, days_before in rows:
        hull = imo or identities.get(mmsi)
        if hull is not None:
            ledger.record_sightings(day + days_before, [hull])
