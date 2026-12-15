"""The newcomer leak must not come back through the compliance stream.

A hull draws compliance events only while it is in the fleet, so "first
compliance event recently" leans towards newcomers. Matched clean turnover
makes newcomers shadow at the base rate S / N, so that must say nothing about
the label beyond what spec Section 4.2 puts into the stream on purpose: at
strength ``coupling_signal`` an extra event for a shadow hull's identity
change (D19), which also raises the shadow hulls' event count.

The probes are label-blind pickers fed only by the published streams, like
the running system: hulls seen in AIS, eligibility from their own results
and AIS liveness, and the compliance events. What is checked, as mean
catches per day over the five development seeds and 30 days:

* **Negative control (s = 0).** With both channels off the stream carries no
  label information (spec 4.2), so none of "first event most recent", "most
  events" and "newcomer with an event on arrival" beats the random picker by
  more than ``TOLERANCE``: event timing, newcomer status and event counts
  (time in the fleet) alone are worth nothing.
* **Configured strength.** Neither newcomer probe beats the count probe, a
  reader of the intended channel's rate effect that ignores timing and
  newcomer status, by more than ``TOLERANCE``: what they gain over random is
  the coupling channel (a newcomer's entry hand-over is an identity change,
  coupled like a day-0 hull's), not newcomer status. The count probe does
  beat random, so the intended signal is there to find.
* **The probe can see a leak.** A stream that, wrongly, records an event when
  a shadow replacement enters (and none for clean newcomers) gives the
  arrival probe a large lift at s = 0, so the passes above are not blind.

Measured values are in ``docs/evidence_log.md``. Runs use a 1,000-hull fleet
with K = 20 as configured, with 2 AIS messages per hull-day instead of 20 to
keep them short (the probes read AIS only for presence and identities).
"""

from __future__ import annotations

import json
import random
import statistics
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from shifting_hulls import simulator_loop
from shifting_hulls.plan_validator import DEFAULT_LIVENESS_DAYS, InspectionLedger
from shifting_hulls.schemas import ComplianceEvent
from shifting_hulls.simrng import derive_rng
from shifting_hulls.simulator_ais import EPOCH
from shifting_hulls.simulator_compliance import ComplianceStream
from shifting_hulls.simulator_config import DEV_SEEDS, SimulatorConfig
from shifting_hulls.simulator_fleet import Hull
from shifting_hulls.simulator_loop import Plan, run_streams
from shifting_hulls.simulator_world import IdentityChange

DAYS = 30
CONFIG = SimulatorConfig(messages_per_hull_per_day=2)
NO_SIGNAL = replace(CONFIG, text_signal=0.0, coupling_signal=0.0)

#: One 30-day run's mean catches per day has an SD near 0.18 (E7); the mean
#: of five runs an SE near 0.08, and the difference of two such means about
#: 0.11. 0.3 is a little under 3 SE of that difference.
TOLERANCE = 0.3

#: Ranks the eligible hulls, given the probe and the shuffled eligible IMOs.
Ranking = Callable[["Probe", list[str]], list[str]]


class Probe:
    """A label-blind running system fed only by what the loop publishes."""

    def __init__(self, config: SimulatorConfig, seed: int, ranking: Ranking) -> None:
        self.budget = config.inspection_budget
        self.rng = random.Random(seed)
        self.ranking = ranking
        self.ledger = InspectionLedger(
            clean_cooldown_days=config.clean_cooldown_days, liveness_days=DEFAULT_LIVENESS_DAYS
        )
        self.known: set[str] = set()
        self.mmsi_to_imo: dict[str, str] = {}
        self.first_event: dict[str, datetime] = {}
        self.event_count: Counter[str] = Counter()
        self.events: list[tuple[str, datetime]] = []
        #: The decision day on which each hull was first seen in AIS.
        self.arrival: dict[str, int] = {}

    def xadd(self, name: str, fields: Mapping[str, str]) -> object:
        message = json.loads(fields["data"])
        if name == "ais" and message["imo"] is not None:
            imo = message["imo"]
            self.known.add(imo)
            self.mmsi_to_imo[message["mmsi"]] = imo
            seen = (datetime.fromisoformat(message["ts"]) - EPOCH) // timedelta(days=1)
            self.ledger.record_sightings(seen, [imo])
        elif name == "compliance":
            imo = message["imo"] or self.mmsi_to_imo.get(message["mmsi"])
            if imo is not None:
                published = datetime.fromisoformat(message["publish_time"])
                self.first_event.setdefault(imo, published)
                self.event_count[imo] += 1
                self.events.append((imo, published))
        elif name == "results":
            self.ledger.record(message["day"], message["imo"], message["outcome"])
        return None

    def decide(self, day: int) -> Plan:
        for imo in self.known:
            self.arrival.setdefault(imo, day)
        eligible = sorted(imo for imo in self.known if self.ledger.is_eligible(imo, day))
        self.rng.shuffle(eligible)
        return f"p-{day:04d}", self.ranking(self, eligible)[: self.budget]


def at_random(probe: Probe, eligible: list[str]) -> list[str]:
    return eligible


def first_event_recently(probe: Probe, eligible: list[str]) -> list[str]:
    """Newest first compliance event first; hulls without one after, at random."""
    never = datetime.min.replace(tzinfo=EPOCH.tzinfo)
    return sorted(eligible, key=lambda imo: probe.first_event.get(imo, never), reverse=True)


def most_events(probe: Probe, eligible: list[str]) -> list[str]:
    return sorted(eligible, key=lambda imo: probe.event_count[imo], reverse=True)


def event_on_arrival(probe: Probe, eligible: list[str]) -> list[str]:
    """Hulls first seen mid-run with an event published on their arrival day first.

    The sharpest compliance-only reading of newcomer status: it picks exactly
    the newcomers whose arrival came with a compliance event.
    """
    flagged = {
        imo
        for imo, published in probe.events
        if probe.arrival.get(imo, 0) > 0
        and (published - EPOCH) // timedelta(days=1) == probe.arrival[imo]
    }
    return sorted(eligible, key=lambda imo: imo not in flagged)


def mean_catches(config: SimulatorConfig, ranking: Ranking) -> float:
    """Mean catches per day of ``ranking`` over the development seeds."""
    per_run = []
    for seed in DEV_SEEDS:
        probe = Probe(config, seed, ranking)
        run = run_streams(seed, config, DAYS, probe, probe.decide)
        assert not run.skipped_days
        per_run.append(statistics.mean(c.catches for c in run.day_counts))
    return statistics.mean(per_run)


class EntryLeakStream(ComplianceStream):
    """A deliberately wrong stream: an event when a shadow hull enters mid-run."""

    def __init__(self, seed: int, config: SimulatorConfig | None = None) -> None:
        super().__init__(seed, config)
        self._previous: set[str] | None = None

    def generate_day(
        self, day: int, hulls: Iterable[Hull], changes: Sequence[IdentityChange] = ()
    ) -> list[ComplianceEvent]:
        hulls = list(hulls)
        events = super().generate_day(day, hulls, changes)
        start = EPOCH + timedelta(days=day)
        for hull in hulls:
            if self._previous is not None and hull.imo not in self._previous and hull.is_shadow:
                rng = derive_rng(self.seed, "entry-leak", hull.imo)
                event = self._event(rng, hull, hull.mmsi, start, start, f"leak-{hull.imo}")
                self._queued.append(event)
                events.append(event)
        self._previous = {hull.imo for hull in hulls}
        return events


@pytest.fixture(scope="module")
def random_baseline() -> float:
    return mean_catches(CONFIG, at_random)


def test_at_zero_signal_compliance_timing_and_counts_are_worth_nothing(
    random_baseline: float,
) -> None:
    for ranking in (first_event_recently, most_events, event_on_arrival):
        assert mean_catches(NO_SIGNAL, ranking) <= random_baseline + TOLERANCE, ranking


def test_at_the_configured_strength_newcomer_probes_add_nothing_to_the_channel(
    random_baseline: float,
) -> None:
    count = mean_catches(CONFIG, most_events)
    assert count > random_baseline + TOLERANCE, "the coupling channel should be findable"
    assert mean_catches(CONFIG, first_event_recently) <= count + TOLERANCE
    assert mean_catches(CONFIG, event_on_arrival) <= count + TOLERANCE


def test_the_arrival_probe_finds_a_stream_that_marks_shadow_newcomers(
    random_baseline: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(simulator_loop, "ComplianceStream", EntryLeakStream)
    assert mean_catches(NO_SIGNAL, event_on_arrival) > random_baseline + TOLERANCE


if __name__ == "__main__":
    print("random", round(mean_catches(CONFIG, at_random), 3))
    for label, config in (("s = 0", NO_SIGNAL), ("s = 0.5", CONFIG)):
        for ranking in (first_event_recently, most_events, event_on_arrival):
            print(label, ranking.__name__, round(mean_catches(config, ranking), 3))
