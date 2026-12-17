"""The feature service: per-hull features as of the decision for one day.

Every feature of a hull for day ``d`` is computed from data published before
the start of day ``d`` (:func:`cutoff`, the convention of
``scripts/pipeline/run_day.py``): AIS rows with ``ts`` before it, compliance
events with ``publish_time`` before it. The same inputs give the same
features, whenever they are computed, so a past day's features can be
rebuilt for training. One difference from the features the decision saw: a
hull that enters later arrives with back-dated AIS history, so a rebuilt
day can list hulls the decision did not know yet. Their identities are new,
so the hulls the decision knew keep exactly the same features.

**One definition, two backends.** Each backend reduces the raw rows to the
same small aggregates, and :func:`assemble_features` turns them into features:

* :func:`load_features` reads the clean tables in PostgreSQL (``clean_ais``,
  ``clean_compliance``), the source of truth in the running system;
* :class:`StreamFeatureStore` keeps the aggregates in memory from the
  published stream records, for fast in-process experiments.

The aggregates themselves (:func:`load_groups`, :func:`load_events`, or the
store's ``groups`` and ``events``) are also what the agent's tools read
(``shifting_hulls.agent_tools``): identity timelines with first and last
fixes, and events with their times and notes.

An AIS aggregate (:class:`IdentityGroup`) covers the rows that share an
``(imo, mmsi)`` pair, the IMO possibly missing. A row without an IMO counts
for a hull when its MMSI is linked to exactly one IMO by the AIS rows before
the cutoff (``plan_validator.identity_map``), as the plan validator resolves
identities. Compliance events count for a hull through their IMO, or through
their MMSI when the IMO is missing.

**What is not a feature.** The system's own inspection outcomes are the
training labels (``shifting_hulls.scorer``), never features. Port calls are not
derivable: the simulator has no ports, and the plan dropped port arrivals
anyway (Milestone 2 plan, Section 4). Two groups of features are computed
for the agent's tools and for sensitivity runs but are left out of
:data:`MODEL_FEATURES`, because free text and the timing link between the two
streams are the information the agent may use and the scorer may not
(``simulation_rules.md`` Section 4.1): the text hints (:data:`TEXT_FEATURES`)
and every compliance feature (:data:`COMPLIANCE_FEATURES`). A coupled event
follows an identity change within a day, and a newcomer's entry is one, so
recent events and even a young hull's all-time event count partly measure
that link (E10 to E12, ``docs/decisions.md`` D27). The scorer therefore uses
AIS features only.

**What this module may know.** Only published records. It reads no simulator
module and none of the hidden truth; ``tests/test_scorer_leakage.py`` checks
that.
"""

from __future__ import annotations

import json
import math
import re
from bisect import bisect_left
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import psycopg

from shifting_hulls.plan_validator import identity_map

#: Day 0 starts here (the simulator's ``EPOCH``; equality is tested).
DAY_ZERO = datetime(2026, 1, 1, tzinfo=UTC)

#: AIS ship-type codes 80-89 are tankers.
TANKER_TYPES = range(80, 90)

#: Prefix of the part of a compliance note that carries a registry remark.
REMARK_PREFIX = "Registry remark: "

#: Window for "recent" MMSIs and events, in days.
RECENT_DAYS = 30
#: Window for counting silent days, in days.
SILENCE_DAYS = 14
#: Window for the longest silence, in hours.
GAP_HOURS = 7 * 24

_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)
_DAYS_PER_YEAR = 365.25
_MMSI_PATTERN = re.compile(r"\b\d{9}\b")

#: Every feature, in the order of a feature vector.
FEATURE_NAMES: tuple[str, ...] = (
    "mmsi_count",
    "new_mmsis_30d",
    "history_years",
    "churn_per_year",
    "concurrent_mmsis_1d",
    "name_count",
    "flag_count",
    "is_tanker",
    "silent_days_14d",
    "longest_silence_hours_7d",
    "listings",
    "detentions",
    "registry_changes",
    "events_30d",
    "days_since_last_event",
    "has_remark",
    "remark_names_own_mmsi",
)

#: Text hints: computed, but not used by the scorer (Section 4.1 of the spec).
TEXT_FEATURES: tuple[str, ...] = ("has_remark", "remark_names_own_mmsi")

#: Compliance counts and recency: computed, but not used by the scorer, since
#: together with a hull's age they partly read the coupling channel (Section
#: 4.1 of the spec).
COMPLIANCE_FEATURES: tuple[str, ...] = (
    "listings",
    "detentions",
    "registry_changes",
    "events_30d",
    "days_since_last_event",
)

#: The features the risk scorer is trained on: AIS only.
MODEL_FEATURES: tuple[str, ...] = tuple(
    f for f in FEATURE_NAMES if f not in TEXT_FEATURES + COMPLIANCE_FEATURES
)


def cutoff(day: int) -> datetime:
    """The exclusive upper bound on what the decision for ``day`` may use."""
    if day < 0:
        raise ValueError(f"day must be zero or greater, got {day}")
    return DAY_ZERO + timedelta(days=day)


@dataclass(frozen=True)
class IdentityGroup:
    """The AIS rows before the cutoff that share one ``(imo, mmsi)`` pair.

    ``days`` and ``hours`` hold the day and hour indices (from day 0, negative
    before it) of the rows within the last :data:`SILENCE_DAYS` days and
    :data:`GAP_HOURS` hours before the cutoff. ``first_position`` and
    ``last_position`` are the ``(lat, lon)`` of the first and last row; rows
    with the same timestamp are ordered by latitude, then longitude.
    """

    imo: str | None
    mmsi: str
    first_seen: datetime
    last_seen: datetime
    first_position: tuple[float, float]
    last_position: tuple[float, float]
    tanker: bool
    names: frozenset[str]
    flags: frozenset[str]
    days: frozenset[int]
    hours: frozenset[int]


@dataclass(frozen=True)
class EventRow:
    """One compliance event published before the cutoff."""

    event_type: str
    imo: str | None
    mmsi: str | None
    event_time: datetime
    publish_time: datetime
    note: str | None


#: Features of every known hull, by IMO, as name -> value.
Features = dict[str, dict[str, float]]


def _longest_silence(sighted: set[int], start: int, end: int) -> int:
    """Longest run of indices in ``[start, end)`` that are not in ``sighted``."""
    longest = run = 0
    for index in range(start, end):
        run = 0 if index in sighted else run + 1
        longest = max(longest, run)
    return longest


def _remark_mmsis(note: str | None) -> set[str] | None:
    """The MMSIs a note's registry remark names, or ``None`` if it has no remark."""
    if note is None or REMARK_PREFIX not in note:
        return None
    return set(_MMSI_PATTERN.findall(note.split(REMARK_PREFIX, 1)[1]))


def assemble_features(
    groups: Iterable[IdentityGroup], events: Iterable[EventRow], day: int
) -> Features:
    """Turn the aggregates before ``cutoff(day)`` into features per known hull.

    The known hulls are the IMOs that some AIS row before the cutoff carries.
    """
    before = cutoff(day)
    groups = list(groups)
    identities = identity_map((g.mmsi, g.imo) for g in groups if g.imo is not None)

    by_hull: dict[str, list[IdentityGroup]] = {}
    for group in groups:
        hull = group.imo if group.imo is not None else identities.get(group.mmsi)
        if hull is not None:
            by_hull.setdefault(hull, []).append(group)

    events_by_hull: dict[str, list[EventRow]] = {}
    for event in events:
        hull = event.imo if event.imo is not None else identities.get(event.mmsi or "")
        if hull is not None and hull in by_hull:
            events_by_hull.setdefault(hull, []).append(event)

    hour_end = day * 24
    features: Features = {}
    for hull, hull_groups in by_hull.items():
        first_by_mmsi: dict[str, datetime] = {}
        for group in hull_groups:
            seen = first_by_mmsi.get(group.mmsi)
            first_by_mmsi[group.mmsi] = (
                group.first_seen if seen is None else min(seen, group.first_seen)
            )
        first_seen = min(first_by_mmsi.values())
        history_years = (before - first_seen) / _DAY / _DAYS_PER_YEAR
        mmsi_count = len(first_by_mmsi)
        days = set().union(*(g.days for g in hull_groups))
        hours = set().union(*(g.hours for g in hull_groups))
        first_day = (first_seen - DAY_ZERO) // _DAY
        first_hour = (first_seen - DAY_ZERO) // _HOUR
        day_start = max(day - SILENCE_DAYS, first_day)
        hour_start = max(hour_end - GAP_HOURS, first_hour)

        hull_events = events_by_hull.get(hull, [])
        types = [event.event_type for event in hull_events]
        last_event = max((event.publish_time for event in hull_events), default=None)
        remarks = [_remark_mmsis(event.note) for event in hull_events]
        named = set().union(*(r for r in remarks if r is not None))

        features[hull] = {
            "mmsi_count": float(mmsi_count),
            "new_mmsis_30d": float(
                sum(1 for t in first_by_mmsi.values() if t >= before - RECENT_DAYS * _DAY)
            ),
            "history_years": history_years,
            "churn_per_year": (mmsi_count - 1) / max(history_years, 0.1),
            "concurrent_mmsis_1d": float(
                len({g.mmsi for g in hull_groups if day - 1 in g.days})
            ),
            "name_count": float(len(set().union(*(g.names for g in hull_groups)))),
            "flag_count": float(len(set().union(*(g.flags for g in hull_groups)))),
            "is_tanker": float(any(g.tanker for g in hull_groups)),
            "silent_days_14d": float(
                sum(1 for d in range(day_start, day) if d not in days)
            ),
            "longest_silence_hours_7d": float(
                _longest_silence(hours, hour_start, hour_end)
            ),
            "listings": float(types.count("listing")),
            "detentions": float(types.count("detention")),
            "registry_changes": float(types.count("registry_change")),
            "events_30d": float(
                sum(1 for e in hull_events if e.publish_time >= before - RECENT_DAYS * _DAY)
            ),
            "days_since_last_event": (
                math.nan if last_event is None else (before - last_event) / _DAY
            ),
            "has_remark": float(any(r is not None for r in remarks)),
            "remark_names_own_mmsi": float(bool(named & set(first_by_mmsi))),
        }
    return features


# -- PostgreSQL backend ----------------------------------------------------

#: Every query of the feature service; they read the clean tables only.
AIS_GROUPS_SQL = (
    "SELECT imo, mmsi, min(ts), max(ts), "
    "(array_agg(lat ORDER BY ts, lat, lon))[1], (array_agg(lon ORDER BY ts, lat, lon))[1], "
    "(array_agg(lat ORDER BY ts DESC, lat DESC, lon DESC))[1], "
    "(array_agg(lon ORDER BY ts DESC, lat DESC, lon DESC))[1], "
    "bool_or(ship_type BETWEEN 80 AND 89), "
    "array_agg(DISTINCT name), array_agg(DISTINCT flag), "
    "coalesce(array_agg(DISTINCT floor(extract(epoch FROM ts - %(zero)s) / 86400)::int) "
    "FILTER (WHERE ts >= %(days_from)s), '{}'), "
    "coalesce(array_agg(DISTINCT floor(extract(epoch FROM ts - %(zero)s) / 3600)::int) "
    "FILTER (WHERE ts >= %(hours_from)s), '{}') "
    "FROM clean_ais WHERE ts < %(before)s GROUP BY imo, mmsi"
)
EVENTS_SQL = (
    "SELECT event_type, imo, mmsi, event_time, publish_time, note "
    "FROM clean_compliance WHERE publish_time < %(before)s"
)
RESULTS_SQL = "SELECT day, imo, outcome FROM clean_results WHERE day < %(day)s ORDER BY day, imo"


def load_groups(conn: psycopg.Connection, day: int) -> list[IdentityGroup]:
    """The AIS aggregates before ``day``, from ``clean_ais``."""
    before = cutoff(day)
    params = {
        "zero": DAY_ZERO,
        "before": before,
        "days_from": before - SILENCE_DAYS * _DAY,
        "hours_from": before - GAP_HOURS * _HOUR,
    }
    return [
        IdentityGroup(
            imo=imo,
            mmsi=mmsi,
            first_seen=first_seen,
            last_seen=last_seen,
            first_position=(first_lat, first_lon),
            last_position=(last_lat, last_lon),
            tanker=bool(tanker),
            names=frozenset(names),
            flags=frozenset(flags),
            days=frozenset(days),
            hours=frozenset(hours),
        )
        for (
            imo,
            mmsi,
            first_seen,
            last_seen,
            first_lat,
            first_lon,
            last_lat,
            last_lon,
            tanker,
            names,
            flags,
            days,
            hours,
        ) in conn.execute(AIS_GROUPS_SQL, params).fetchall()
    ]


def load_events(conn: psycopg.Connection, day: int) -> list[EventRow]:
    """The compliance events published before ``day``, from ``clean_compliance``."""
    return [
        EventRow(
            event_type=event_type,
            imo=imo,
            mmsi=mmsi,
            event_time=event_time,
            publish_time=publish_time,
            note=note,
        )
        for event_type, imo, mmsi, event_time, publish_time, note in conn.execute(
            EVENTS_SQL, {"before": cutoff(day)}
        ).fetchall()
    ]


def load_features(conn: psycopg.Connection, day: int) -> Features:
    """Features of every hull known before ``day``, from the clean tables."""
    return assemble_features(load_groups(conn, day), load_events(conn, day), day)


def load_results(conn: psycopg.Connection, before_day: int) -> list[tuple[int, str, str]]:
    """The system's own inspection outcomes of days before ``before_day``."""
    return [
        (day, imo, outcome)
        for day, imo, outcome in conn.execute(RESULTS_SQL, {"day": before_day}).fetchall()
    ]


# -- In-process backend ----------------------------------------------------


#: One AIS row's time and position: ``(ts, lat, lon)``. Tuples compare in
#: the order of :data:`AIS_GROUPS_SQL`'s ``ORDER BY ts, lat, lon``.
_Fix = tuple[datetime, float, float]


@dataclass
class _GroupState:
    first_fix: _Fix
    tanker_from: datetime | None = None
    names: dict[str, datetime] = field(default_factory=dict)
    flags: dict[str, datetime] = field(default_factory=dict)
    #: The last fix of every sighted hour, by hour index.
    last_fix_by_hour: dict[int, _Fix] = field(default_factory=dict)
    _sorted_hours: list[int] = field(default_factory=list)

    def _hours(self) -> list[int]:
        if len(self._sorted_hours) != len(self.last_fix_by_hour):
            self._sorted_hours = sorted(self.last_fix_by_hour)
        return self._sorted_hours

    def hours_between(self, start: int, end: int) -> list[int]:
        """The sighted hour indices in ``[start, end)``."""
        hours = self._hours()
        return hours[bisect_left(hours, start) : bisect_left(hours, end)]

    def last_fix_before(self, end: int) -> _Fix:
        """The last fix in an hour before hour index ``end`` (there must be one)."""
        hours = self._hours()
        return self.last_fix_by_hour[hours[bisect_left(hours, end) - 1]]


def _note_first(seen: dict[str, datetime], key: str, ts: datetime) -> None:
    if key not in seen or ts < seen[key]:
        seen[key] = ts


class StreamFeatureStore:
    """The aggregates :func:`load_groups` and :func:`load_events` read, from stream records.

    Has the publisher interface (``xadd``) so the simulator can publish into it
    directly, and :meth:`add` for decoded payloads. Only the fields the
    features use are read; anything else in a payload is ignored. Everything
    is kept with its timestamp, so :meth:`features` can rebuild any past day.
    """

    def __init__(self) -> None:
        self._groups: dict[tuple[str | None, str], _GroupState] = {}
        self._events: list[EventRow] = []
        self.results: list[tuple[int, str, str]] = []

    def xadd(self, name: str, fields: Mapping[str, str]) -> object:
        self.add(name, json.loads(fields["data"]))
        return None

    def add(self, stream: str, message: Mapping[str, object]) -> None:
        """Take one decoded message of ``stream``."""
        if stream == "ais":
            self._add_ais(message)
        elif stream == "compliance":
            self._events.append(
                EventRow(
                    event_type=str(message["event_type"]),
                    imo=_optional_str(message.get("imo")),
                    mmsi=_optional_str(message.get("mmsi")),
                    event_time=_timestamp(message["event_time"]),
                    publish_time=_timestamp(message["publish_time"]),
                    note=_optional_str(message.get("note")),
                )
            )
        elif stream == "results":
            day = message["day"]
            if not isinstance(day, int):
                raise ValueError(f"result day must be an integer, got {day!r}")
            self.results.append((day, str(message["imo"]), str(message["outcome"])))

    def _add_ais(self, message: Mapping[str, object]) -> None:
        ts = _timestamp(message["ts"])
        fix = (ts, _number(message["lat"]), _number(message["lon"]))
        key = (_optional_str(message.get("imo")), str(message["mmsi"]))
        state = self._groups.get(key)
        if state is None:
            state = self._groups[key] = _GroupState(first_fix=fix)
        state.first_fix = min(state.first_fix, fix)
        ship_type = message["ship_type"]
        if isinstance(ship_type, int) and ship_type in TANKER_TYPES:
            if state.tanker_from is None or ts < state.tanker_from:
                state.tanker_from = ts
        _note_first(state.names, str(message["name"]), ts)
        _note_first(state.flags, str(message["flag"]), ts)
        hour = (ts - DAY_ZERO) // _HOUR
        state.last_fix_by_hour[hour] = max(fix, state.last_fix_by_hour.get(hour, fix))

    def groups(self, day: int) -> list[IdentityGroup]:
        """The AIS aggregates as :func:`load_groups` reads them for ``day``."""
        before = cutoff(day)
        hour_end = day * 24
        groups = []
        for (imo, mmsi), state in self._groups.items():
            first_seen, first_lat, first_lon = state.first_fix
            if first_seen >= before:
                continue
            last_seen, last_lat, last_lon = state.last_fix_before(hour_end)
            recent = state.hours_between(hour_end - SILENCE_DAYS * 24, hour_end)
            groups.append(
                IdentityGroup(
                    imo=imo,
                    mmsi=mmsi,
                    first_seen=first_seen,
                    last_seen=last_seen,
                    first_position=(first_lat, first_lon),
                    last_position=(last_lat, last_lon),
                    tanker=state.tanker_from is not None and state.tanker_from < before,
                    names=frozenset(n for n, t in state.names.items() if t < before),
                    flags=frozenset(f for f, t in state.flags.items() if t < before),
                    days=frozenset(h // 24 for h in recent),
                    hours=frozenset(h for h in recent if h >= hour_end - GAP_HOURS),
                )
            )
        return groups

    def events(self, day: int) -> list[EventRow]:
        """The compliance events as :func:`load_events` reads them for ``day``."""
        before = cutoff(day)
        return [event for event in self._events if event.publish_time < before]

    def features(self, day: int) -> Features:
        """Features of every hull known before ``day``, equal to :func:`load_features`."""
        return assemble_features(self.groups(day), self.events(day), day)

    def own_results(self, before_day: int) -> list[tuple[int, str, str]]:
        """The inspection outcomes of days before ``before_day``, as :func:`load_results`."""
        return sorted(r for r in self.results if r[0] < before_day)


def _optional_str(value: object) -> str | None:
    return None if value is None else str(value)


def _number(value: object) -> float:
    if not isinstance(value, int | float):
        raise ValueError(f"expected a number, got {value!r}")
    return float(value)


def _timestamp(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def vector(features: Mapping[str, float], names: Iterable[str] = MODEL_FEATURES) -> list[float]:
    """A hull's features as a list, in the order of ``names``."""
    return [features[name] for name in names]
