"""The simulator's daily loop over all three streams.

Drives :class:`~shifting_hulls.simulator_world.SimulatedWorld` and
:class:`~shifting_hulls.simulator_compliance.ComplianceStream` through ``D``
simulated days and publishes everything a real office would receive, under
the consumer's envelope (``{"data": json}``, see
``shifting_hulls.simulator.publish_messages``):

* ``ais``: the warm-start history before day 0, the history of each day's
  newcomers (shadow replacements and clean newcomers alike) before that
  day's decision, and each day's AIS;
* ``compliance``: each event on the day its ``publish_time`` falls;
* ``results``: one message per inspected hull, at the end of the day.

One day ``d`` runs in this order: newcomers enter and their history is
published; ``sync`` lets the system's storage catch up; ``decide(d)`` returns
the plan id and the K hulls to inspect, or ``None`` when the system has no
executable plan (a short plan, ``plans.ShortPlanError``), in which case no
hull is inspected that day; the world inspects them; the day's AIS (after
the inspection, which retires clean hulls at once), the compliance events
published that day and the results are published; the day ends. So the
decision for day ``d`` can only see data from before day ``d`` (the
convention of ``scripts/pipeline/run_day.py``, ``history_cutoff``): the
day's own AIS, events and results are published after it.

``decide`` is the running system and is injected: ``scripts/pipeline/run_loop.py``
plans from PostgreSQL with the churn rule or the random picker, and the
tests use a picker that reads only what was published. The loop never passes
it anything hidden. Prefect orchestration of the same steps is a later
milestone.

Every batch is published in an order that depends only on its content, never
on how the simulator iterates its hulls: AIS by (timestamp, MMSI), compliance
events by (publish time, event id), results by IMO. Otherwise the Redis entry
order could reveal the label (for example newcomers listed by kind).
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from shifting_hulls.schemas import InspectionResult
from shifting_hulls.simulator import StreamPublisher, publish_messages
from shifting_hulls.simulator_ais import in_label_free_order
from shifting_hulls.simulator_compliance import ComplianceStream
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_world import DayCounts, SimulatedWorld

logger = logging.getLogger(__name__)

#: A plan to execute: its id and the hulls to inspect, as IMOs.
Plan = tuple[str, Sequence[str]]

#: The running system's daily decision: given the day, return the plan, or
#: ``None`` when it has no plan it can execute.
Decide = Callable[[int], Plan | None]


@dataclass(frozen=True)
class StreamRun:
    """What one run published, plus the hidden per-day counts for evaluation."""

    seed: int
    days: int
    published: Mapping[str, int]
    results: tuple[InspectionResult, ...]
    day_counts: tuple[DayCounts, ...]
    #: Compliance events whose publication falls after the last day.
    unpublished_compliance: int
    #: Days on which ``decide`` returned no plan, so nothing was inspected.
    skipped_days: tuple[int, ...] = ()
    #: Hidden truth, for evaluation only (like ``day_counts``): the IMOs of
    #: every shadow hull of the run. Never passed to ``decide``.
    shadow_imos: frozenset[str] = frozenset()
    #: Hidden truth, for evaluation only: the day each hull of the run entered
    #: (0 for the day-0 fleet), for new-hull yield and post-replacement catch
    #: time. Never passed to ``decide``.
    entry_days: Mapping[str, int] = field(default_factory=dict)


@dataclass
class RecordingPublisher:
    """An in-memory :class:`StreamPublisher` that keeps every entry in order.

    Stores what Redis would: the stream name and the envelope. Used by the
    tests and for in-process runs that need no Redis.
    """

    entries: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def xadd(self, name: str, fields: Mapping[str, str]) -> object:
        self.entries.append((name, dict(fields)))
        return f"{len(self.entries)}-0"

    def messages(self, stream: str) -> list[dict[str, Any]]:
        """The decoded payloads published to ``stream`` so far, in order."""
        return [json.loads(fields["data"]) for name, fields in self.entries if name == stream]


def _noop() -> None:
    return None


def run_streams(
    seed: int,
    config: SimulatorConfig,
    days: int,
    publisher: StreamPublisher,
    decide: Decide,
    *,
    sync: Callable[[], None] = _noop,
) -> StreamRun:
    """Run ``days`` simulated days and publish the three streams.

    ``sync`` is called before every decision and once at the end; a caller
    that decides from a database uses it to wait until the consumer has
    stored everything published so far.
    """
    world = SimulatedWorld(seed, config)
    compliance = ComplianceStream(seed, config)
    published: Counter[str] = Counter()
    results: list[InspectionResult] = []
    skipped: list[int] = []

    def publish(stream: str, messages: Iterable[Mapping[str, Any]]) -> None:
        published[stream] += publish_messages(publisher, stream, messages)

    publish("ais", in_label_free_order(world.warm_start()))
    for day in range(days):
        # Shadow replacements and clean newcomers alike: their history goes
        # out before the decision. The world already orders every batch by
        # (timestamp, MMSI); sorting again here keeps the publisher safe
        # whatever the source.
        publish("ais", in_label_free_order(world.start_day(day)))
        sync()
        plan = decide(day)
        day_results: list[InspectionResult] = []
        if plan is None:
            logger.warning("day %d: no executable plan, so no hull is inspected", day)
            skipped.append(day)
        else:
            plan_id, hulls = plan
            day_results = world.inspect(day, list(hulls), plan_id)

        # After ``inspect``: hulls retired by the turnover send no AIS and
        # draw no compliance event from today on.
        publish("ais", in_label_free_order(world.generate_ais(day)))
        compliance.generate_day(day, world.fleet.hulls, world.identity_changes(day))
        publish("compliance", (e.model_dump(mode="json") for e in compliance.release(day)))
        publish(
            "results",
            (r.model_dump(mode="json") for r in sorted(day_results, key=lambda r: r.imo)),
        )
        results.extend(day_results)
        world.end_day(day)
    sync()

    return StreamRun(
        seed=seed,
        days=days,
        published=dict(published),
        results=tuple(results),
        day_counts=world.day_counts,
        unpublished_compliance=len(compliance.queued),
        skipped_days=tuple(skipped),
        shadow_imos=world.shadow_imos(),
        entry_days=world.entry_days(),
    )
