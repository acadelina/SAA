"""Exploration versus exploitation inside one day's agent loop.

The shortlist is ordered by the risk scorer, and the scorer sees AIS features
only (spec Section 4.1). A day spent copying the head of that shortlist is the
pure-exploitation policy, and it cannot beat the scorer, because it *is* the
scorer: measured on development seed 1005 it matched the eligible top-K on
seven of ten days, and on 1006, 1007 and 1010 on all ten.

What can beat the scorer is spending the day's few investigations where the
scorer is least able to judge:

* hulls whose compliance or remark channel is loud (detentions, listings,
  registry changes, recent events, a remark that names the hull's own MMSI),
  which the scorer is blind to by design;
* hulls whose identity history is unusually busy (churn per year) or whose
  silence is out of line with their rank;
* hulls the day has not looked at yet, since looking twice at one hull buys
  less than looking once at two.

This module turns that into a deterministic ranking (a UCB rule) and into the
ledger the loop steers with: which hulls have been investigated, how often,
and how many tool calls are left. The model still chooses; the harness only
removes the arithmetic a small model does badly.

Everything here is a pure function of the day view and the pull counts, so the
same day and the same investigations always give the same queue.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

#: Weight of the scorer's rank in a candidate's priority (exploitation).
EXPLOIT_WEIGHT = 0.5
#: Weight of the evidence the scorer cannot see (exploration).
EXPLORE_WEIGHT = 0.5
#: Weight of the upper-confidence bonus for hulls not yet investigated.
BONUS_WEIGHT = 0.25

#: Compliance and remark features, each one a reason the scorer may be wrong.
#: A hull with any of them is worth a look, because the scorer cannot weigh it.
UNSEEN_BY_SCORER: tuple[str, ...] = (
    "detentions",
    "listings",
    "registry_changes",
    "events_30d",
    "has_remark",
    "remark_names_own_mmsi",
)

#: An event older than this is stale and stops counting as a signal.
RECENT_EVENT_DAYS = 30


@dataclass
class InvestigationLedger:
    """What the day has looked at so far; the loop reads it, tools never do."""

    #: Hulls investigated today, by times looked at.
    pulls: dict[str, int] = field(default_factory=dict)
    #: Human-readable findings, one line per investigation, for the commit nudge.
    findings: list[str] = field(default_factory=list)
    #: Tool calls spent today.
    calls: int = 0

    def record(self, imo: str, finding: str | None = None) -> None:
        self.pulls[imo] = self.pulls.get(imo, 0) + 1
        if finding:
            self.findings.append(finding)

    @property
    def total_pulls(self) -> int:
        return sum(self.pulls.values())

    def summary(self, limit: int = 6) -> str:
        """One short paragraph for the commit nudge; empty when nothing was looked at."""
        if not self.pulls:
            return "You investigated no hull beyond the shortlist."
        looked = ", ".join(f"{imo} x{n}" for imo, n in sorted(self.pulls.items()))
        lines = [f"You investigated: {looked}."]
        lines.extend(self.findings[-limit:])
        return "\n".join(lines)


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _indicator(features: Mapping[str, float], name: str) -> float:
    return 1.0 if float(features.get(name, 0.0) or 0.0) > 0 else 0.0


def explore_score(
    features: Mapping[str, float], *, churn_median: float, silence_median: float
) -> float:
    """How much the scorer is likely to be wrong about this hull, in 0..1.

    Six compliance and remark indicators, one for unusual churn and one for a
    silence longer than the fleet's median, so eight reasons in total.
    """
    score = sum(_indicator(features, name) for name in UNSEEN_BY_SCORER)
    days = float(features.get("days_since_last_event", 0.0) or 0.0)
    if features.get("events_30d", 0.0) and days <= RECENT_EVENT_DAYS:
        score += 1.0
    if float(features.get("churn_per_year", 0.0) or 0.0) > churn_median:
        score += 1.0
    if float(features.get("longest_silence_hours_7d", 0.0) or 0.0) > silence_median:
        score += 1.0
    return score / 10.0


def investigation_queue(
    view: Any,
    pulls: Mapping[str, int],
    n: int = 10,
    pool: int | None = None,
) -> list[dict[str, Any]]:
    """The ``n`` hulls of the plan's pool most worth a closer look, best first.

    The pool is the shortlist the plan may draw from (``2 * K`` eligible hulls
    by default), so a hull the queue recommends can always be submitted.

    ``priority`` mixes the hull's place in the scorer's ranking (exploitation)
    with the evidence the scorer cannot see (exploration) and a bonus for
    hulls not yet investigated today. Each entry carries the reasons, so the
    model can judge whether the reason is worth a tool call.
    """
    if n < 1:
        raise ValueError(f"n must be at least 1, got {n}")
    eligible = [hull for hull in view.ranking if view.ledger.is_eligible(hull.imo, view.day)]
    if pool is not None:
        eligible = eligible[: max(1, pool)]
    if not eligible:
        return []
    known = {hull.imo: hull for hull in eligible}
    churn = _median([float(view.features[imo].get("churn_per_year", 0.0) or 0.0) for imo in known])
    silence = _median(
        [float(view.features[imo].get("longest_silence_hours_7d", 0.0) or 0.0) for imo in known]
    )
    total = max(1, sum(pulls.values()))
    count = len(eligible)
    entries = []
    for rank, hull in enumerate(eligible, start=1):
        exploit = 1.0 - (rank - 1) / max(1, count - 1)
        explore = explore_score(view.features[hull.imo], churn_median=churn, silence_median=silence)
        looked = pulls.get(hull.imo, 0)
        bonus = BONUS_WEIGHT * math.sqrt(math.log(1 + total) / (1 + looked))
        priority = EXPLOIT_WEIGHT * exploit + EXPLORE_WEIGHT * explore + bonus
        reasons = _reasons(view.features[hull.imo], churn_median=churn, silence_median=silence)
        entries.append(
            {
                "imo": hull.imo,
                "rank": rank,
                "score": round(hull.score, 4),
                "priority": round(priority, 4),
                "explored": looked,
                "reasons": reasons,
            }
        )
    entries.sort(key=lambda e: (-e["priority"], e["imo"]))
    return entries[: min(n, len(entries))]


def _reasons(
    features: Mapping[str, float], *, churn_median: float, silence_median: float
) -> list[str]:
    """The evidence behind a hull's exploration score, in words the model can use."""
    reasons = []
    for name in UNSEEN_BY_SCORER:
        value = float(features.get(name, 0.0) or 0.0)
        if value > 0:
            reasons.append(f"{name}={value:g} (the scorer cannot see this)")
    if float(features.get("churn_per_year", 0.0) or 0.0) > churn_median:
        reasons.append(f"churn_per_year={features['churn_per_year']:g} above the fleet median")
    silence = float(features.get("longest_silence_hours_7d", 0.0) or 0.0)
    if silence > silence_median:
        reasons.append(f"longest_silence_hours_7d={silence:g} above the fleet median")
    return reasons
