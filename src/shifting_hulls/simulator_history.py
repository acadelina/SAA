"""Warm-start identity history for Simulator v1.

Turns the prior MMSIs a hull carries at day 0 (``simulator_fleet``) into AIS
messages dated before the first simulated day. Without these records a hull
has no identity history in ``clean_ais``, so for the first days of a run every
hull looks identical to a churn rule that counts distinct MMSIs, and the
baseline the project exists to beat is degenerate (``simulation_rules.md``
Section 1.2).

The records are ordinary AIS messages with the same fields and the same
missing-value rates as a live day, so they enter the database through the
normal consumer path. Only their timestamps are in the past: each retired
identity is given one active window of the hull's life, ending where the next
identity begins, and its messages are spread across that window. The newest
retired identity ends at day 0, when the hull's current identifier takes over.

Every hull also sends a few messages under its current MMSI during the day
before it enters (``_presence``). Without them a hull with no prior MMSIs has
no record before day 0, and since clean hulls have fewer prior MMSIs than
shadow hulls, the hulls the day-0 decision could see were skewed toward
shadow (6.8% shadow instead of 5% on the development seeds). With them, every
hull is visible before its first decision, whatever its label.

Positions are the hull's day-0 position with a small offset. A vessel's
historic track is not recoverable from the pilot data, and the churn features
this history feeds depend on which MMSIs appear and when, not on where the
hull was years ago.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

from shifting_hulls.simrng import derive_rng
from shifting_hulls.simulator_ais import EPOCH, in_label_free_order, make_message
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_fleet import Fleet, Hull

_SECONDS_PER_DAY = 86400

#: Days per year, used only to turn a hull's age in years into a span of time.
_DAYS_PER_YEAR = 365.25

#: Historic positions are scattered within this many degrees of the hull's
#: day-0 position. Arbitrary and deliberately small: it keeps the records
#: plausible without implying a track we do not have.
_JITTER_DEGREES = 2.0

_LAT_LIMIT = 89.9
_LON_LIMIT = 179.9


def _scatter(value: float, limit: float, rng: random.Random) -> float:
    """Offset ``value`` by a small random amount without leaving ``[-limit, limit]``."""
    return max(-limit, min(limit, value + rng.uniform(-_JITTER_DEGREES, _JITTER_DEGREES)))


def hull_history(
    hull: Hull,
    seed: int,
    config: SimulatorConfig,
    end: datetime = EPOCH,
) -> list[dict[str, object]]:
    """Return the warm-start AIS messages for one hull, all dated before ``end``.

    ``end`` is when the hull's current identifier takes over: ``EPOCH`` for a
    day-0 hull, and the start of its entry day for a replacement hull
    (``simulator_world``), so a replacement's history has the same shape
    relative to its entry as a day-0 hull's has relative to day 0.

    Deterministic for a given hull: its messages come from a stream derived
    from (run seed, ``"history"``, hull IMO).
    """
    messages: list[dict[str, object]] = []
    rng = derive_rng(seed, "history", hull.imo)

    identity_count = len(hull.prior_mmsis)
    window_days = hull.age_years * _DAYS_PER_YEAR / (identity_count + 1)
    for index, mmsi in enumerate(hull.prior_mmsis):
        # Identities are ordered oldest first. The last one hands over to
        # the current MMSI at ``end``; every earlier one hands over to the
        # next identity in the list.
        days_ago_end = (identity_count - 1 - index) * window_days
        for slot in range(config.history_messages_per_mmsi):
            # Spread messages through the window, never on its edges, so
            # no record lands on or after ``end``.
            fraction = (slot + 0.5) / config.history_messages_per_mmsi
            days_ago = days_ago_end + window_days * (1.0 - fraction)
            ts = end - timedelta(days=days_ago)
            messages.append(
                make_message(
                    hull,
                    ts,
                    _scatter(hull.lat, _LAT_LIMIT, rng),
                    _scatter(hull.lon, _LON_LIMIT, rng),
                    mmsi,
                    rng,
                    config,
                )
            )
    messages.extend(_presence(hull, seed, config, end))
    return messages


def _presence(
    hull: Hull, seed: int, config: SimulatorConfig, end: datetime
) -> list[dict[str, object]]:
    """Messages under the hull's current MMSI during the last day before ``end``.

    As many as each retired identity leaves (``history_messages_per_mmsi``),
    with the usual missing-field rates, from their own random stream so the
    retired-identity records above are unchanged.
    """
    rng = derive_rng(seed, "presence", hull.imo)
    offsets = sorted(
        rng.uniform(1, _SECONDS_PER_DAY - 1) for _ in range(config.history_messages_per_mmsi)
    )
    return [
        make_message(
            hull,
            end - timedelta(seconds=offset),
            _scatter(hull.lat, _LAT_LIMIT, rng),
            _scatter(hull.lon, _LON_LIMIT, rng),
            hull.mmsi,
            rng,
            config,
        )
        for offset in reversed(offsets)
    ]


def generate_history(
    fleet: Fleet, config: SimulatorConfig | None = None
) -> list[dict[str, object]]:
    """Return the warm-start AIS messages for ``fleet``, all dated before ``EPOCH``.

    Deterministic for a given fleet: each hull's messages come from a stream
    derived from (fleet seed, ``"history"``, hull IMO), so this can be called
    before or after the first day without changing any other result.
    """
    config = config or SimulatorConfig()
    messages: list[dict[str, object]] = []
    for hull in fleet.hulls:
        messages.extend(hull_history(hull, fleet.seed, config))
    return in_label_free_order(messages)
