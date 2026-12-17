"""AIS stream generation for Simulator v1.

Produces one simulated day of Stream A messages (plan Section 2.2) for every
hull in a :class:`~shifting_hulls.simulator_fleet.Fleet`, mutating the
fleet's position and identity state in place. Days must therefore be
generated in order for one fleet: ``generate_day(fleet, 0, config)``, then
``generate_day(fleet, 1, config)``, and so on.

What is modelled, all from plan Section 2.2 and
``docs/specs/simulation_rules.md`` Section 5:

* A simple motion step from each hull's speed and course.
* MMSI churn, at the measured annual rate for shadow and clean hulls,
  converted to a per-day probability.
* Messages drawn from a hull's secondary MMSI when it has one, so that
  identifier is visibly active at the same time as the primary one.
* AIS gaps: silences drawn per hull-day in continuous time, with the
  measured number and lengths (``simulator_noise``). A scheduled message
  inside a gap is not sent, but the hull keeps moving.
* A residual per-message loss at the measured no-position-fix rate.
* Occasional displaced positions: one report placed a measured distance
  away from the hull's true track.
* Missing or placeholder values for ``draft``, ``nav_status`` and ``imo`` at
  the rates measured on Danish AIS. ``AisMessage`` requires ``nav_status``
  to be present, so a "missing" reading is represented by AIS code 15, "not
  defined", which is what a receiver sees for a vessel that is not reporting
  it, rather than by omitting the field.

Compliance events and hull adaptation are later milestones and are not
generated here. Inspections and catches are ``simulator_world``'s job: a
caught hull is removed from ``fleet.hulls``, so this module never emits AIS
for it again.
"""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

from shifting_hulls.simrng import derive_rng
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_fleet import Fleet, Hull
from shifting_hulls.simulator_identities import random_mmsi
from shifting_hulls.simulator_noise import (
    check_quantile_knots,
    displace,
    draw_gap_windows,
    in_gap,
    sample_quantiles,
)

#: Day 0 start. Only elapsed simulated time matters; the calendar date is
#: arbitrary and chosen to postdate the schema's minimum timestamp.
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)

#: AIS navigational-status code for "not defined (default)".
NAV_STATUS_NOT_DEFINED = 15

#: Nautical miles per degree of latitude, used to turn speed into a position
#: step. Longitude is additionally scaled by cos(latitude).
NM_PER_DEGREE = 60.0

_MIN_COS_LAT = 0.01  # avoids a divide-by-near-zero approaching the poles
_SECONDS_PER_DAY = 86400


def _collect_active_mmsis(fleet: Fleet) -> set[str]:
    active = {hull.mmsi for hull in fleet.hulls}
    active.update(
        hull.secondary_mmsi for hull in fleet.hulls if hull.secondary_mmsi is not None
    )
    return active


def _apply_churn(
    hull: Hull,
    rng: random.Random,
    config: SimulatorConfig,
    used_mmsi: set[str],
) -> None:
    per_year = (
        config.shadow_mmsi_churn_per_year
        if hull.is_shadow
        else config.clean_mmsi_churn_per_year
    )
    if rng.random() < per_year / 365.0:
        used_mmsi.discard(hull.mmsi)
        hull.mmsi = random_mmsi(rng, used_mmsi)


def _step_position(hull: Hull, rng: random.Random, hours: float) -> None:
    hull.cog = (hull.cog + rng.uniform(-10.0, 10.0)) % 360.0
    hull.sog = min(25.0, max(0.0, hull.sog + rng.uniform(-1.0, 1.0)))

    distance_deg = hull.sog / NM_PER_DEGREE * hours
    heading_rad = math.radians(hull.cog)
    cos_lat = max(_MIN_COS_LAT, math.cos(math.radians(hull.lat)))

    hull.lat = max(-89.9, min(89.9, hull.lat + distance_deg * math.cos(heading_rad)))
    new_lon = hull.lon + distance_deg * math.sin(heading_rad) / cos_lat
    hull.lon = ((new_lon + 180.0) % 360.0) - 180.0


def _active_mmsi_for_message(hull: Hull, rng: random.Random) -> str:
    if hull.secondary_mmsi is not None and rng.random() < 0.5:
        return hull.secondary_mmsi
    return hull.mmsi


def make_message(
    hull: Hull,
    ts: datetime,
    lat: float,
    lon: float,
    mmsi: str,
    rng: random.Random,
    config: SimulatorConfig,
) -> dict[str, object]:
    """Build one AIS message for ``hull``, applying the missing-field rates.

    Shared with ``simulator_history`` so warm-start records are the same shape
    and carry the same missing values as a live day's messages.
    """
    return {
        "ts": ts.isoformat(),
        "mmsi": mmsi,
        "imo": None if rng.random() < config.imo_missing_rate else hull.imo,
        "name": hull.name,
        "flag": hull.flag,
        "call_sign": hull.call_sign,
        "lat": lat,
        "lon": lon,
        "sog": hull.sog,
        "cog": hull.cog,
        "heading": round(hull.cog) % 360,
        "nav_status": (
            NAV_STATUS_NOT_DEFINED
            if rng.random() < config.nav_status_missing_rate
            else 0
        ),
        "draft": None if rng.random() < config.draft_missing_rate else hull.draft,
        "ship_type": hull.ship_type,
    }


def _check_noise_config(config: SimulatorConfig) -> None:
    check_quantile_knots(
        "ais_gap_length_quantiles_minutes", config.ais_gap_length_quantiles_minutes
    )
    check_quantile_knots(
        "position_jump_distance_quantiles_km", config.position_jump_distance_quantiles_km
    )
    if config.ais_gap_mean_per_hull_day < 0:
        raise ValueError("ais_gap_mean_per_hull_day must not be negative")
    if config.ais_gap_count_dispersion <= 0:
        raise ValueError("ais_gap_count_dispersion must be positive")


def draw_hull_day_gaps(
    seed: int, day: int, hull: Hull, config: SimulatorConfig
) -> list[tuple[float, float]]:
    """The AIS gaps of ``hull`` on ``day``, as ``(start, end)`` seconds after the day starts.

    Drawn from their own generator, so the gaps neither shift nor are
    shifted by the hull's other draws for the day.
    """
    return draw_gap_windows(
        derive_rng(seed, "ais-gaps", day, hull.imo),
        config.ais_gap_mean_per_hull_day,
        config.ais_gap_count_dispersion,
        config.ais_gap_length_quantiles_minutes,
    )


def generate_day(
    fleet: Fleet, day: int, config: SimulatorConfig | None = None
) -> list[dict[str, object]]:
    """Advance every hull in ``fleet`` by one simulated day and return its AIS messages.

    Mutates ``fleet`` in place (current MMSI, position, speed, course), so
    this must be called once per day, in increasing day order, for a given
    fleet. Messages are returned in one global order, by timestamp and then
    MMSI (:func:`in_label_free_order`), not grouped by hull.
    """
    config = config or SimulatorConfig()
    _check_noise_config(config)
    used_mmsi = _collect_active_mmsis(fleet)
    day_start = EPOCH + timedelta(days=day)

    messages: list[dict[str, object]] = []
    for hull in fleet.hulls:
        rng = derive_rng(fleet.seed, day, hull.imo)
        _apply_churn(hull, rng, config, used_mmsi)
        gaps = draw_hull_day_gaps(fleet.seed, day, hull, config)

        offsets = sorted(
            rng.uniform(0, _SECONDS_PER_DAY)
            for _ in range(config.messages_per_hull_per_day)
        )
        previous = day_start
        for offset in offsets:
            ts = day_start + timedelta(seconds=offset)
            elapsed_hours = max((ts - previous).total_seconds() / 3600.0, 0.0)
            previous = ts

            no_fix = rng.random() < config.ais_off_prob
            # The hull sails on whether or not this slot is reported.
            _step_position(hull, rng, elapsed_hours)
            if no_fix or in_gap(offset, gaps):
                continue

            if rng.random() < config.position_jump_prob:
                distance_km = sample_quantiles(rng, config.position_jump_distance_quantiles_km)
                lat, lon = displace(hull.lat, hull.lon, distance_km, rng.uniform(0.0, 360.0))
            else:
                lat, lon = hull.lat, hull.lon

            mmsi = _active_mmsi_for_message(hull, rng)
            messages.append(make_message(hull, ts, lat, lon, mmsi, rng, config))

    return in_label_free_order(messages)


def in_label_free_order(messages: list[dict[str, object]]) -> list[dict[str, object]]:
    """Sort a batch by timestamp, then MMSI, so its order says nothing about labels.

    A batch is published to the stream in list order. Grouped by hull, it
    would follow the order of ``fleet.hulls``, where newcomers are appended
    after the hulls already in service; sorting removes that and any other
    hull ordering from what the system can see.
    """
    return sorted(messages, key=lambda m: (str(m["ts"]), str(m["mmsi"])))
