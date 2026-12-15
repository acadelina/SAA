"""The simulator's daily loop over all three streams.

Drives :class:`~shifting_hulls.simulator_world.SimulatedWorld` and
:class:`~shifting_hulls.simulator_compliance.ComplianceStream` through ``D``
simulated days and publishes everything a real office would receive, under
the consumer's envelope (``{"data": json}``, see
``shifting_hulls.simulator.publish_messages``):

* ``ais``: the warm-start history before day 0, each day's replacement
  history before that day's decision, and each day's AIS;
* ``compliance``: each event on the day its ``publish_time`` falls;
* ``results``: one message per inspected hull, at the end of the day.

One day ``d`` runs in this order: replacements enter and their history is
published; ``sync`` lets the system's storage catch up; ``decide(d)`` returns
the plan id and the K hulls to inspect; the world inspects them; the day's
AIS, the compliance events published that day and the results are
published; the day ends. So the decision for day ``d`` can only see data
from before day ``d`` (the convention of ``scripts/pipeline/run_day.py``,
``history_cutoff``): the day's own AIS, events and results are published
after it.

``decide`` is the running system and is injected: ``scripts/pipeline/run_loop.py``
plans from PostgreSQL with the churn rule or the random picker, and the
tests use a picker that reads only what was published. The loop never passes
it anything hidden. Prefect orchestration of the same steps is a later
milestone.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from shifting_hulls.schemas import InspectionResult
from shifting_hulls.simulator import StreamPublisher, publish_messages
from shifting_hulls.simulator_compliance import ComplianceStream
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_world import DayCounts, SimulatedWorld

#: The running system's daily decision: given the day, return the plan id
#: and the hulls to inspect, as IMOs.
Decide = Callable[[int], tuple[str, Sequence[str]]]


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

    def publish(stream: str, messages: Iterable[Mapping[str, Any]]) -> None:
        published[stream] += publish_messages(publisher, stream, messages)

    publish("ais", world.warm_start())
    for day in range(days):
        publish("ais", world.start_day(day))
        sync()
        plan_id, hulls = decide(day)
        day_results = world.inspect(day, list(hulls), plan_id)

        publish("ais", world.generate_ais(day))
        compliance.generate_day(day, world.fleet.hulls, world.identity_changes(day))
        publish("compliance", (e.model_dump(mode="json") for e in compliance.release(day)))
        publish("results", (r.model_dump(mode="json") for r in day_results))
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
    )
