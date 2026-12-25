"""The agent's tools as plain functions over one day's view of the data.

The decision agent reads and acts only through the MCP tool server
(``shifting_hulls.mcp_server``, plan Section 3.2). This module is what those
tools do, without MCP, so it can be tested and debugged on its own:

* :class:`DayView` is everything the system knows at the start of a day:
  the features (the agent-only text and compliance ones included), the risk
  scorer's ranking, the eligibility ledger, the identity links and the AIS
  and compliance aggregates. :func:`load_day_view` builds it from PostgreSQL
  and :func:`day_view_from_store` from the in-process store, both through
  :func:`build_day_view` and both from data published before the day only
  (``features.cutoff``). ``StreamSystem`` plans every method from it.
* :func:`shortlist`, :func:`timeline`, :func:`events_for` and :func:`submit`
  are the tools. The read tools return plain JSON-able dicts; free text
  (ship names, flags, notes) is returned as data fields, never as anything
  else. :func:`submit` sends the plan through ``plan_validator.decide_plan``
  with the scorer's ranking as the fallback, so K and eligibility are
  enforced here, not left to the agent.

A bad argument raises :class:`ToolArgumentError`, whose message the agent sees.

**What this module may know.** Only published records, through the feature
service and the plan validator. It imports no simulator module.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import psycopg
from mcp.server.mcpserver.exceptions import ToolError

from shifting_hulls.baselines import RankedHull
from shifting_hulls.features import (
    DAY_ZERO,
    SILENCE_DAYS,
    EventRow,
    Features,
    IdentityGroup,
    StreamFeatureStore,
    assemble_features,
    load_events,
    load_groups,
    load_results,
)
from shifting_hulls.plan_validator import (
    DEFAULT_LIVENESS_DAYS,
    InspectionLedger,
    PlanDecision,
    decide_plan,
    eligible_top_k,
    identity_map,
)
from shifting_hulls.resolver import IdentityRecord

#: The default shortlist length (plan Section 3.2).
DEFAULT_SHORTLIST = 60

#: Ranks every known hull from its features, riskiest first.
Rank = Callable[[Features], list[RankedHull]]

_DAY = timedelta(days=1)


class ToolArgumentError(ToolError, ValueError):
    """A tool was called with an argument it cannot use; the message says why.

    It is also an MCP ``ToolError`` because that is the only exception type
    whose message reaches the client in SDK 2.x: a plain exception arrives as
    "Error executing tool X" with nothing to correct, and the agent learns
    from exactly that text (D39).
    """


@dataclass(frozen=True)
class ToolCall:
    """One tool call as the server received it, for the ``agent_tool_calls`` log."""

    seq: int
    tool: str
    arguments: dict[str, Any]
    ok: bool
    error: str | None
    latency_ms: float
    #: The tool's JSON output; ``None`` when the call failed.
    result: dict[str, Any] | None = None


@dataclass(frozen=True)
class DayView:
    """What the system knows at the start of ``day``, from data published before it."""

    day: int
    budget: int
    features: Features
    ranking: tuple[RankedHull, ...]
    ledger: InspectionLedger
    #: Every identifier (IMO or linked MMSI) mapped to its hull's IMO.
    identities: Mapping[str, str]
    groups: tuple[IdentityGroup, ...]
    events: tuple[EventRow, ...]

    @property
    def ranked_imos(self) -> list[str]:
        return [hull.imo for hull in self.ranking]

    @property
    def eligible(self) -> list[str]:
        """The known hulls that may be inspected today, by IMO."""
        return [imo for imo in sorted(self.features) if self.ledger.is_eligible(imo, self.day)]

    def hull_of(self, identifier: str | None) -> str | None:
        """The IMO of the hull ``identifier`` (an IMO or a linked MMSI) names, or ``None``."""
        return None if identifier is None else self.identities.get(identifier)

    def decide(self, proposed: Sequence[str]) -> PlanDecision:
        """Validate ``proposed``; an invalid plan falls back to the ranking's eligible top-K."""
        return decide_plan(
            self.day,
            proposed,
            self.ranked_imos,
            budget=self.budget,
            ledger=self.ledger,
            identities=self.identities,
        )

    def fallback(self, reason: str) -> PlanDecision:
        """The ranking's eligible top-K for a day with no proposal; ``reason`` says why."""
        hulls = eligible_top_k(self.day, self.ranked_imos, budget=self.budget, ledger=self.ledger)
        return PlanDecision(day=self.day, proposed=(), hulls=hulls, reasons=(reason,))


def build_day_view(
    day: int,
    budget: int,
    groups: Iterable[IdentityGroup],
    events: Iterable[EventRow],
    results: Iterable[tuple[int, str, str]],
    rank: Rank,
    *,
    clean_cooldown_days: int,
    liveness_days: int = DEFAULT_LIVENESS_DAYS,
) -> DayView:
    """Assemble the view of ``day`` from the aggregates before it and past outcomes.

    Eligibility comes from the same sources as ``plan_validator.load_ledger``:
    the system's own outcomes (``results``, days before ``day``) and the AIS
    sightings of the last ``liveness_days`` days, read from the groups.
    """
    if not 1 <= liveness_days <= SILENCE_DAYS:
        raise ValueError(f"liveness_days must be 1 to {SILENCE_DAYS}, got {liveness_days}")
    groups = tuple(groups)
    events = tuple(events)
    features = assemble_features(groups, events, day)
    identities = identity_map((g.mmsi, g.imo) for g in groups if g.imo is not None)

    ledger = InspectionLedger(
        clean_cooldown_days=clean_cooldown_days, liveness_days=liveness_days
    )
    for result_day, imo, outcome in results:
        ledger.record(result_day, imo, outcome)
    for group in groups:
        hull = group.imo if group.imo is not None else identities.get(group.mmsi)
        recent = [d for d in group.days if d >= day - liveness_days]
        if hull is not None and recent:
            ledger.record_sightings(max(recent), [hull])

    return DayView(
        day=day,
        budget=budget,
        features=features,
        ranking=tuple(rank(features)),
        ledger=ledger,
        identities=identities,
        groups=groups,
        events=events,
    )


def day_view_from_store(
    store: StreamFeatureStore,
    day: int,
    budget: int,
    rank: Rank,
    *,
    clean_cooldown_days: int,
    liveness_days: int = DEFAULT_LIVENESS_DAYS,
) -> DayView:
    """The view of ``day`` from the in-process feature store."""
    return build_day_view(
        day,
        budget,
        store.groups(day),
        store.events(day),
        store.own_results(day),
        rank,
        clean_cooldown_days=clean_cooldown_days,
        liveness_days=liveness_days,
    )


def load_day_view(
    conn: psycopg.Connection,
    day: int,
    budget: int,
    rank: Rank,
    *,
    clean_cooldown_days: int,
    liveness_days: int = DEFAULT_LIVENESS_DAYS,
) -> DayView:
    """The view of ``day`` from the clean tables in PostgreSQL."""
    return build_day_view(
        day,
        budget,
        load_groups(conn, day),
        load_events(conn, day),
        load_results(conn, day),
        rank,
        clean_cooldown_days=clean_cooldown_days,
        liveness_days=liveness_days,
    )


# -- The tools -------------------------------------------------------------


def _hull(view: DayView, identifier: str) -> str:
    imo = view.hull_of(identifier.strip())
    if imo is None:
        raise ToolArgumentError(
            f"unknown hull {identifier!r}: no AIS record before day {view.day} links it "
            "to a known hull"
        )
    return imo


def _json_number(value: float) -> float | None:
    return None if math.isnan(value) else round(value, 3)


def shortlist(
    view: DayView, m: int = DEFAULT_SHORTLIST, eligible_only: bool = False
) -> dict[str, Any]:
    """The top ``m`` hulls by risk score (``m`` clamped to 1..N), riskiest first.

    Each entry has its rank among all known hulls, the score, whether the hull
    may be inspected today (and if not, why) and all its features, the
    agent-only ones included. With ``eligible_only``, only hulls that may be
    inspected today are listed: after a few days the top of the ranking is
    mostly caught hulls, which have left the fleet.
    """
    known = len(view.ranking)
    m = max(1, min(m, known))
    ranked = list(enumerate(view.ranking, start=1))
    if eligible_only:
        ranked = [(r, hull) for r, hull in ranked if view.ledger.is_eligible(hull.imo, view.day)]
    hulls = []
    for rank, hull in ranked[:m]:
        blocked = view.ledger.blocked_reason(hull.imo, view.day)
        hulls.append(
            {
                "rank": rank,
                "imo": hull.imo,
                "score": round(hull.score, 4),
                "eligible": blocked is None,
                "blocked_reason": blocked,
                "features": {
                    name: _json_number(value) for name, value in view.features[hull.imo].items()
                },
            }
        )
    return {
        "day": view.day,
        "budget": view.budget,
        "hulls_known": known,
        "hulls_eligible": len(view.eligible),
        "hulls": hulls,
    }


def timeline(view: DayView, hull: str) -> dict[str, Any]:
    """Every AIS identity linked to ``hull`` (an IMO or a linked MMSI), with dates.

    One record per MMSI and reported IMO, oldest first: names, flags, ship
    type class, first and last fix. Also the days of the last
    :data:`~shifting_hulls.features.SILENCE_DAYS` with no AIS from the hull.
    """
    imo = _hull(view, hull)
    groups = sorted(
        (g for g in view.groups if view.hull_of(g.imo if g.imo is not None else g.mmsi) == imo),
        key=lambda g: (g.first_seen, g.mmsi, g.imo or ""),
    )
    sighted = set().union(*(g.days for g in groups))
    first_day = (groups[0].first_seen - DAY_ZERO) // _DAY
    silent = [
        d for d in range(max(view.day - SILENCE_DAYS, first_day), view.day) if d not in sighted
    ]
    return {
        "imo": imo,
        "identities": [IdentityRecord.from_group(g).model_dump(mode="json") for g in groups],
        "silent_days": silent,
        "longest_silence_hours_7d": view.features[imo]["longest_silence_hours_7d"],
    }


def events_for(view: DayView, hull: str) -> dict[str, Any]:
    """The compliance events linked to ``hull`` that were published before the day.

    An event counts for a hull through its IMO, or through its MMSI when it
    carries no IMO, as in the features.
    """
    imo = _hull(view, hull)
    linked = sorted(
        (e for e in view.events if view.hull_of(e.imo if e.imo is not None else e.mmsi) == imo),
        key=lambda e: (e.publish_time, e.event_time, e.event_type),
    )
    return {
        "imo": imo,
        "events": [
            {
                "event_type": e.event_type,
                "imo": e.imo,
                "mmsi": e.mmsi,
                "event_time": e.event_time.isoformat(),
                "publish_time": e.publish_time.isoformat(),
                "note": e.note,
            }
            for e in linked
        ],
    }


def submit(
    view: DayView, items: Sequence[Mapping[str, str]]
) -> tuple[PlanDecision, dict[str, str]]:
    """Validate a plan of ``{"imo", "reason"}`` items; return the decision and the reasons.

    The decision is the plan itself when it is valid, otherwise the scorer's
    eligible top-K (``plan_validator.decide_plan``). The reasons, by IMO, are
    the agent's for an accepted plan and empty for a fallback. An item
    without a reason is an argument error, not a plan.
    """
    for number, item in enumerate(items, start=1):
        if not str(item.get("reason", "")).strip():
            raise ToolArgumentError(f"item {number} ({item.get('imo')}) has no reason")
    decision = view.decide([str(item["imo"]).strip() for item in items])
    if decision.fell_back:
        return decision, {}
    reasons = {
        imo: str(item["reason"]).strip()
        for imo, item in zip(decision.hulls, items, strict=True)
    }
    return decision, reasons


def submission_result(decision: PlanDecision) -> dict[str, Any]:
    """What ``submit_inspection_plan`` tells the agent about its decision."""
    return {
        "accepted": not decision.fell_back,
        "plan": list(decision.hulls),
        "rejected_because": list(decision.reasons),
    }
