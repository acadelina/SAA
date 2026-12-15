"""Stream B for Simulator v1: listings, detentions and registry notes.

Produces :class:`~shifting_hulls.schemas.ComplianceEvent` objects for the
hulls in service, one simulated day at a time, and holds each one back until
its ``publish_time`` (plan Section 2.2: "slow, delayed", "hours or days
later and sometimes out of order"). Every rate is an assumption set in
``SimulatorConfig``; none is measured (``docs/evidence_log.md``).

What the events say about the hidden label follows
``docs/specs/simulation_rules.md`` Section 4.2 and nothing more:

* **Base events, label-blind.** Each hull in service gets one event on a
  given day with probability ``compliance_event_rate`` (5%), whether it is
  shadow or clean. The event's type, time, delay, identifiers and note are
  drawn the same way for both groups, from a stream keyed on (seed, day,
  hull). Listings are base events too, so at s = 0 the stream carries no
  label information at all.
* **Coupling channel, s_couple.** For each identity change of a shadow hull
  (``SimulatedWorld.identity_changes``), with probability
  ``coupling_signal`` one extra event is drawn the same way as a base event
  but timed to the change: it carries the hull's IMO or the new MMSI and is
  published within one day of the change, which is the spec's "matching
  compliance event" (Section 2.2). Clean hulls never get one. At s = 0 event
  timing is independent of identity changes for both groups.
* **Text channel, s_text.** Each hull has one registry remark, fixed when it
  is created, carried in the note of every event about it. With probability
  ``text_signal`` a shadow hull's remark is a true hint: it names one of the
  hull's real prior MMSIs, or, for a hull with no prior MMSI, says it was
  re-registered. Independently of the label, ``generic_remark_rate`` (5%) of
  all hulls carry a generic remark from the same templates that names an
  MMSI that is none of the hull's identities.

Every draw is keyed on the run seed and the hull (and the day or the change),
never on the signal strength, so a higher strength only adds coupled events
and true hints to what a lower one produced (spec 6.1: the strength changes
text and event content, not the hull list). The catch itself is not echoed
as a detention event: the outcome reaches the system on the results stream
only.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from shifting_hulls.schemas import ComplianceEvent, ComplianceEventType
from shifting_hulls.simrng import derive_rng
from shifting_hulls.simulator_ais import EPOCH
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_fleet import Hull
from shifting_hulls.simulator_identities import MID_PREFIXES
from shifting_hulls.simulator_world import IdentityChange

#: Spec 2.2: a matching compliance event is published within 1 day of the
#: identity change it matches.
MATCH_WINDOW = timedelta(days=1)

#: A coupled event happens within this long after the change, so that its
#: publication can still fall inside ``MATCH_WINDOW``. An assumption.
_COUPLED_EVENT_SPREAD = timedelta(hours=12)

_SECONDS_PER_DAY = 86400

#: Type notes are label-independent: the same pool for every hull.
_TYPE_NOTES: dict[ComplianceEventType, tuple[str, ...]] = {
    ComplianceEventType.listing: (
        "Added to a published watch list.",
        "Listed by an authority for follow-up.",
    ),
    ComplianceEventType.detention: (
        "Detained after a port state control inspection.",
        "Detention recorded; deficiencies to be rectified before departure.",
    ),
    ComplianceEventType.registry_change: (
        "Registry particulars updated.",
        "Change of registered owner or manager recorded.",
    ),
}

#: The one pool of registry remarks (spec 4.2: true hints and generic
#: remarks are drawn from the same templates). ``{mmsi}`` is a real prior
#: MMSI of the hull in a true hint, and an MMSI that is none of the hull's
#: identities in a generic remark.
REMARK_TEMPLATES: tuple[str, ...] = (
    "Previously reported under MMSI {mmsi}.",
    "Earlier identity MMSI {mmsi} closed on re-registration.",
    "Re-registered; earlier particulars not disclosed.",
)
_IDENTITY_TEMPLATES = REMARK_TEMPLATES[:2]
_PLAIN_TEMPLATE = REMARK_TEMPLATES[2]

#: Prefix of the note text that carries a hull's registry remark.
REMARK_PREFIX = "Registry remark: "


def _fabricated_mmsi(rng: random.Random, hull: Hull) -> str:
    """An MMSI shaped like the simulator's, that is none of ``hull``'s identities."""
    own = {hull.mmsi, *hull.prior_mmsis}
    if hull.secondary_mmsi is not None:
        own.add(hull.secondary_mmsi)
    while True:
        candidate = rng.choice(MID_PREFIXES) + "".join(rng.choices("0123456789", k=6))
        if candidate not in own:
            return candidate


def registry_remark(hull: Hull, seed: int, config: SimulatorConfig) -> str | None:
    """The registry remark ``hull`` carries for the whole run, or ``None``.

    Drawn from a stream keyed on (seed, hull IMO), so a replacement draws its
    own remark from the same distribution as a day-0 hull (spec 2.2, "Text
    hint"). Every draw is made whatever the label and the strengths, so at
    ``text_signal = 0`` a shadow and a clean hull with the same identities
    get the same remark, and raising ``text_signal`` only turns more shadow
    hulls' remarks into true hints.
    """
    rng = derive_rng(seed, "remark", hull.imo)
    true_draw = rng.random()
    generic_draw = rng.random()
    generic = rng.choice(REMARK_TEMPLATES).format(mmsi=_fabricated_mmsi(rng, hull))
    template = rng.choice(_IDENTITY_TEMPLATES)
    pick = rng.random()

    if hull.is_shadow and true_draw < config.text_signal:
        if not hull.prior_mmsis:
            return _PLAIN_TEMPLATE
        prior = hull.prior_mmsis[int(pick * len(hull.prior_mmsis))]
        return template.format(mmsi=prior)
    if generic_draw < config.generic_remark_rate:
        return generic
    return None


def _event_id(seed: int, *parts: object) -> str:
    """A stable id that does not reveal whether an event is coupled."""
    key = "|".join(str(part) for part in (seed, *parts)).encode()
    return "ce-" + hashlib.sha256(key).hexdigest()[:24]


class ComplianceStream:
    """Draws one run's compliance events and releases them by publish time.

    Call :meth:`generate_day` once per day, after the day's AIS (it needs the
    day's identity changes), then :meth:`release` to get the events whose
    ``publish_time`` falls on or before that day, in publication order. An
    event whose publication falls after the last simulated day is never
    released: it has not reached the system yet.
    """

    def __init__(self, seed: int, config: SimulatorConfig | None = None) -> None:
        self.seed = seed
        self.config = config or SimulatorConfig()
        self._remarks: dict[str, str | None] = {}
        self._queued: list[ComplianceEvent] = []
        self._subjects: dict[str, str] = {}

    def remark(self, hull: Hull) -> str | None:
        """``hull``'s registry remark (see :func:`registry_remark`), cached per hull."""
        if hull.imo not in self._remarks:
            self._remarks[hull.imo] = registry_remark(hull, self.seed, self.config)
        return self._remarks[hull.imo]

    def generate_day(
        self, day: int, hulls: Iterable[Hull], changes: Sequence[IdentityChange] = ()
    ) -> list[ComplianceEvent]:
        """Draw the events that happen on ``day`` and queue them for release.

        ``hulls`` are the hulls in service on ``day`` and ``changes`` the
        day's identity changes. Returns the new events, every one dated on
        ``day``.
        """
        config = self.config
        day_start = EPOCH + timedelta(days=day)
        in_service: dict[str, Hull] = {}
        events: list[ComplianceEvent] = []

        for hull in hulls:
            in_service[hull.imo] = hull
            rng = derive_rng(self.seed, "compliance", day, hull.imo)
            if rng.random() >= config.compliance_event_rate:
                continue
            event_time = day_start + timedelta(seconds=rng.uniform(0, _SECONDS_PER_DAY))
            delay = timedelta(hours=self._delay_hours(rng))
            events.append(
                self._event(
                    rng,
                    hull,
                    hull.mmsi,
                    event_time,
                    event_time + delay,
                    _event_id(self.seed, "base", day, hull.imo),
                )
            )

        for change in changes:
            changed = in_service.get(change.imo)
            if changed is None or not changed.is_shadow:
                continue
            rng = derive_rng(self.seed, "coupling", change.imo, change.day, change.new_mmsi)
            if rng.random() >= config.coupling_signal:
                continue
            event_time = change.at + _COUPLED_EVENT_SPREAD * rng.random()
            latest = change.at + MATCH_WINDOW - timedelta(seconds=1)
            publish_time = event_time + (latest - event_time) * rng.random()
            events.append(
                self._event(
                    rng,
                    changed,
                    change.new_mmsi,
                    event_time,
                    publish_time,
                    _event_id(self.seed, "coupled", change.day, change.imo, change.new_mmsi),
                )
            )

        self._queued.extend(events)
        return events

    def release(self, day: int) -> list[ComplianceEvent]:
        """Remove and return the queued events published before the end of ``day``.

        Sorted by ``publish_time``, so the stream order is publication order
        and, because delays differ, not always event order.
        """
        cutoff = EPOCH + timedelta(days=day + 1)
        due = [event for event in self._queued if event.publish_time < cutoff]
        self._queued = [event for event in self._queued if event.publish_time >= cutoff]
        return sorted(due, key=lambda event: (event.publish_time, event.event_id))

    @property
    def queued(self) -> tuple[ComplianceEvent, ...]:
        """Events drawn but not yet released."""
        return tuple(self._queued)

    def subject(self, event_id: str) -> str:
        """The IMO of the hull an event is about. Hidden truth, for tests and evaluation."""
        return self._subjects[event_id]

    def _delay_hours(self, rng: random.Random) -> float:
        mean = self.config.compliance_delay_mean_hours
        drawn = rng.expovariate(1.0 / mean) if mean > 0 else 0.0
        return min(drawn, self.config.compliance_delay_max_hours)

    def _event(
        self,
        rng: random.Random,
        hull: Hull,
        mmsi: str,
        event_time: datetime,
        publish_time: datetime,
        event_id: str,
    ) -> ComplianceEvent:
        """Draw the label-blind content of one event about ``hull``."""
        config = self.config
        draw = rng.random()
        if draw < config.compliance_listing_share:
            event_type = ComplianceEventType.listing
        elif draw < config.compliance_listing_share + config.compliance_detention_share:
            event_type = ComplianceEventType.detention
        else:
            event_type = ComplianceEventType.registry_change

        imo: str | None = hull.imo if rng.random() < config.compliance_imo_reported_rate else None
        reported_mmsi = mmsi if rng.random() < config.compliance_mmsi_reported_rate else None
        name = hull.name if rng.random() < config.compliance_name_reported_rate else None
        if imo is None and reported_mmsi is None:
            imo = hull.imo

        note = rng.choice(_TYPE_NOTES[event_type])
        remark = self.remark(hull)
        if remark is not None:
            note = f"{note} {REMARK_PREFIX}{remark}"

        self._subjects[event_id] = hull.imo
        return ComplianceEvent(
            event_id=event_id,
            event_type=event_type,
            imo=imo,
            name=name,
            mmsi=reported_mmsi,
            event_time=event_time,
            publish_time=publish_time,
            note=note,
        )
