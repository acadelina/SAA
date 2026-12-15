"""Tests for the three-stream daily loop (``shifting_hulls.simulator_loop``).

The decision here is a random picker that reads only what the loop has
published (``StreamSystem``), the way the running system reads only its
streams: hulls it has seen in AIS, eligibility from its own results and from
AIS liveness (a hull silent for the liveness window has left, as the plan
validator assumes).
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from shifting_hulls.ingest import Rejection, validate_message
from shifting_hulls.plan_validator import DEFAULT_LIVENESS_DAYS, InspectionLedger
from shifting_hulls.schemas import STREAMS
from shifting_hulls.simulator_ais import EPOCH
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_loop import (
    RecordingPublisher,
    StreamRun,
    ais_order,
    run_streams,
)

CONFIG = SimulatorConfig(
    n_hulls=300,
    shadow_fraction=0.1,
    inspection_budget=10,
    messages_per_hull_per_day=2,
    compliance_event_rate=0.1,
)
DAYS = 10


class StreamSystem:
    """A minimal running system: a random picker fed only by the published streams."""

    def __init__(self, publisher: RecordingPublisher, config: SimulatorConfig) -> None:
        self.publisher = publisher
        self.config = config
        self.rng = random.Random(7)
        self.plans: dict[int, list[str]] = {}
        #: What was visible at each decision, to check for leakage.
        self.seen: dict[int, tuple[datetime | None, datetime | None, int | None]] = {}

    def decide(self, day: int) -> tuple[str, Sequence[str]]:
        ais = self.publisher.messages("ais")
        events = self.publisher.messages("compliance")
        results = self.publisher.messages("results")
        self.seen[day] = (
            max((datetime.fromisoformat(m["ts"]) for m in ais), default=None),
            max((datetime.fromisoformat(e["publish_time"]) for e in events), default=None),
            max((r["day"] for r in results), default=None),
        )
        ledger = InspectionLedger(
            clean_cooldown_days=self.config.clean_cooldown_days,
            liveness_days=DEFAULT_LIVENESS_DAYS,
        )
        for result in results:
            ledger.record(result["day"], result["imo"], result["outcome"])
        for message in ais:
            if message["imo"] is not None:
                seen = (datetime.fromisoformat(message["ts"]) - EPOCH) // timedelta(days=1)
                ledger.record_sightings(seen, [message["imo"]])
        known = sorted({m["imo"] for m in ais if m["imo"] is not None})
        eligible = [imo for imo in known if ledger.is_eligible(imo, day)]
        plan = self.rng.sample(eligible, self.config.inspection_budget)
        self.plans[day] = plan
        return f"p-{day:04d}-random", plan


def _run(config: SimulatorConfig = CONFIG) -> tuple[RecordingPublisher, StreamSystem, StreamRun]:
    publisher = RecordingPublisher()
    system = StreamSystem(publisher, config)
    run = run_streams(1001, config, DAYS, publisher, system.decide)
    return publisher, system, run


def test_every_message_on_every_stream_validates() -> None:
    """Acceptance: every message validates against its stream's schema."""
    publisher, _, run = _run()
    for stream in STREAMS:
        messages = publisher.messages(stream)
        assert len(messages) == run.published[stream] > 0
        for message in messages:
            assert not isinstance(validate_message(stream, message), Rejection), message


def test_exactly_one_result_per_planned_hull_each_day() -> None:
    """Acceptance: one result per hull in the day's plan, none for any other hull."""
    publisher, system, run = _run()
    by_day: dict[int, list[str]] = defaultdict(list)
    for result in publisher.messages("results"):
        by_day[result["day"]].append(result["imo"])
        assert result["plan_id"] == f"p-{result['day']:04d}-random"
    assert sorted(by_day) == list(range(DAYS))
    for day, imos in by_day.items():
        assert len(imos) == len(set(imos))
        assert set(imos) == set(system.plans[day])
    assert run.published["results"] == DAYS * CONFIG.inspection_budget


def test_the_decision_for_a_day_sees_only_data_from_before_it() -> None:
    """The leakage rule: AIS, events and results visible on day d all predate it."""
    _, system, _ = _run()
    for day, (last_ais, last_event, last_result_day) in system.seen.items():
        start = EPOCH + timedelta(days=day)
        assert last_ais is not None and last_ais < start
        assert last_event is None or last_event < start
        assert last_result_day is None or last_result_day < day
    # By day 1 the previous day's events and results have arrived.
    assert system.seen[DAYS - 1][1] is not None
    assert system.seen[DAYS - 1][2] == DAYS - 2


def test_compliance_events_follow_the_hull_into_the_streams() -> None:
    """From the system's side: an event names a hull already seen in AIS.

    With every AIS message carrying its IMO, a hull is in the AIS stream from
    the moment it enters (its warm-start history or its first day), so an
    event published earlier than that would name an unseen hull.
    """
    publisher, _, run = _run(replace(CONFIG, imo_missing_rate=0.0))
    assert run.day_counts[-1].day == DAYS - 1
    assert sum(counts.catches for counts in run.day_counts) > 0, "need replacements"
    seen_imos: set[str] = set()
    for stream, fields in publisher.entries:
        message = json.loads(fields["data"])
        if stream == "ais":
            seen_imos.add(message["imo"])
        elif stream == "compliance" and message["imo"] is not None:
            assert message["imo"] in seen_imos


def test_unpublished_events_are_counted_not_lost() -> None:
    publisher, _, run = _run()
    assert run.unpublished_compliance > 0
    assert run.published["compliance"] == len(publisher.messages("compliance"))


def test_a_run_is_deterministic() -> None:
    first, _, _ = _run()
    second, _, _ = _run()
    assert first.entries == second.entries


def test_every_ais_batch_is_published_in_a_label_independent_order() -> None:
    """Stream order must not reveal the label (e.g. shadow newcomers listed first).

    Each run of consecutive AIS entries (warm start, then a day's newcomer
    history followed by the day's AIS) is sorted by (timestamp, MMSI), so the
    Redis order is a function of the content only. Results are sorted by IMO.
    """
    publisher, _, run = _run()
    assert sum(counts.catches for counts in run.day_counts) > 0, "need newcomers"
    runs: list[list[tuple[str, str]]] = [[]]
    for stream, fields in publisher.entries:
        if stream != "ais":
            runs.append([])
            continue
        message = json.loads(fields["data"])
        runs[-1].append((message["ts"], message["mmsi"]))
    for batch in runs:
        assert batch == sorted(batch)
    results = publisher.messages("results")
    for day in range(DAYS):
        imos = [r["imo"] for r in results if r["day"] == day]
        assert imos == sorted(imos)


def test_ais_order_ignores_the_input_order() -> None:
    messages = [
        {"ts": "2026-01-01T00:00:05+00:00", "mmsi": "273000002"},
        {"ts": "2026-01-01T00:00:01+00:00", "mmsi": "273000009"},
        {"ts": "2026-01-01T00:00:01+00:00", "mmsi": "273000001"},
    ]
    expected = [messages[2], messages[1], messages[0]]
    assert ais_order(messages) == ais_order(list(reversed(messages))) == expected


def test_a_day_without_an_executable_plan_inspects_nothing() -> None:
    """A short plan (``ShortPlanError`` in the real system) skips the day's inspections."""
    publisher = RecordingPublisher()
    system = StreamSystem(publisher, CONFIG)

    def decide(day: int) -> tuple[str, Sequence[str]] | None:
        return None if day == 2 else system.decide(day)

    run = run_streams(1001, CONFIG, 4, publisher, decide)
    assert run.skipped_days == (2,)
    days = [r["day"] for r in publisher.messages("results")]
    assert sorted(set(days)) == [0, 1, 3]
    assert len(days) == 3 * CONFIG.inspection_budget
    assert run.day_counts[2].catches == 0
