"""Measures real-world AIS noise from a Danish Maritime Authority day file.

Backs the "Start measuring noise on Danish AIS" item in Week 1 of the
Milestone 2 plan with a reproducible script, replacing the unverified team
counts in docs/evidence_log.md. The day file itself is never committed (CSV
and ZIP both land under data/, which .gitignore excludes); only this script
and the numbers it prints are meant to be.

Download one day's file before running this (one day is ~550-600 MB zipped,
~3 GB unzipped). Real daily files only exist as far as the provider has
published; at the time this script was written the most recent was
2025-02-26, not the "10 Nov 2026" the plan's prose names - that date was a
placeholder, not a real file. List what is actually available first:

    curl "http://aisdata.ais.dk.s3.eu-central-1.amazonaws.com/?list-type=2&prefix=2025" \
        | grep -o '<Key>[^<]*</Key>'

then download and unzip the latest:

    curl -o data/danish_ais/aisdk-<date>.zip \
        "http://aisdata.ais.dk.s3.eu-central-1.amazonaws.com/<year>/aisdk-<date>.zip"
    unzip data/danish_ais/aisdk-<date>.zip -d data/danish_ais/

Usage:
    python -I scripts/analysis/measure_danish_ais_noise.py data/danish_ais/aisdk-2025-02-26.csv \
        [--json data/danish_ais/noise-2025-02-26.json]

The text summary always goes to stdout. ``--json PATH`` also writes every
number in machine-readable form, plus the sorted list of gap lengths and one
record per hull-day, for fitting a simulator gap model (issue #14).

What is measured, and the definitions used (the plan does not pin these
down, so they are fixed here rather than left implicit):

* Missing fields. Draught and Cargo type are missing when the CSV field is
  blank; Navigational status is missing when it reads "Unknown value"; IMO
  is missing when it is the literal string "Unknown". Reported twice: over
  every record, and restricted to Class A/B vessel reports, since base
  stations, AtoN and SAR aircraft structurally never carry these fields and
  would inflate the rate without being a vessel-reporting problem.
* Vessel reports. "Type of mobile" Class A or Class B, except MMSIs of the
  form 111MIDxxx, which ITU-R M.585 reserves for SAR aircraft: the Danish
  file labels some of those Class A, and an aircraft's real speed of 50 to
  150 knots would otherwise be counted as position jumps. Only vessel
  reports feed the vessel-only rates, transitions, gaps and jumps.
* AIS gap. More than 15 minutes between two consecutive messages from the
  same MMSI (chosen as several times a typical Class A reporting interval,
  not a measured threshold). Every such interval counts, however long: a
  multi-hour silence is a gap, not noise to discard. Only silences between
  two messages inside the file are seen; one that runs past midnight at
  either end of the day is not.
* Position jump. Consecutive messages from the same MMSI whose implied
  speed (great-circle distance divided by elapsed time) exceeds 60 knots -
  well above the AIS SOG field's own maximum of 102.2, chosen as "clearly
  impossible for a ship," not a tight physical bound. Latitude 91 (AIS's own
  "no position fix" sentinel, found in this file paired with longitude 0) is
  excluded first: treating it as a real position turned every transition in
  and out of it into a bogus multi-million-knot "jump." Only intervals of
  at most six hours (JUMP_CHECK_MAX_MINUTES) are checked for a jump: after
  hours out of coverage, distance over time says nothing about a position
  error. Such a long interval still counts as a gap.
* Jump breakdown. Checked transitions and jumps are also counted by the
  interval between the two reports, and jumps by the distance between
  them. Timestamps have one-second resolution, so over a one- or
  two-second interval a few tens of metres of GPS scatter already exceed
  60 knots; the breakdown shows how much of the jump count is that kind of
  scatter rather than a real displaced position.
* Displaced reports. A jump covering more than 1 km (LARGE_JUMP_KM) is a
  large jump: a reported position that is really somewhere else, not GPS
  scatter. One wrong report among good ones produces two large jumps, out
  to it and back, so a large jump that lands within 1 km of where the
  previous large jump started is counted as a return, and large jumps
  minus returns is the number of displaced-position events. The distance
  of every jump is kept, for fitting the simulator's jump model (issue
  #14).
* Rates. Gap and jump rates are reported per transition actually examined
  (a pair of consecutive same-MMSI vessel reports with valid fixes and a
  forward-moving timestamp; for jumps, also at most six hours apart) and,
  for comparison with the first run, per vessel row. The per-transition
  rate is the one to quote. Pairs of reports in the same second and
  out-of-order pairs are counted separately and examined for neither.
* Gap lengths. The length of every gap, in minutes, is kept and summarised
  as count, mean, 50th/90th/99th percentile and maximum (percentiles use
  linear interpolation between order statistics, as numpy's default does).
* Per hull-day. A hull here is an MMSI (this file has no other identity)
  and its day is the UTC date of the report. For each hull-day: reports
  with a fix, no-fix reports, transitions examined, gaps and their lengths,
  jumps, and the first and last report time (so a silence running past
  either end of the day can be reasoned about). The text summary gives
  percentiles of gaps per hull-day and of each hull-day's gap and jump
  rate; the JSON output has every record.
* Parse failures. A vessel row whose timestamp or coordinates do not parse
  is left out of the transition logic and counted (timestamp first, then
  coordinates), so the number skipped is printed rather than hidden.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from dataclasses import dataclass, field
from datetime import datetime

GAP_THRESHOLD_MINUTES = 15.0
JUMP_SPEED_THRESHOLD_KNOTS = 60.0
# Longest interval checked for a position jump (gaps are counted at any length).
JUMP_CHECK_MAX_MINUTES = 6 * 60.0
# A jump longer than this is a displaced position, not GPS scatter; a large
# jump ending this close to where the previous one started is its return.
LARGE_JUMP_KM = 1.0
EARTH_RADIUS_KM = 6371.0
KM_PER_NM = 1.852

VESSEL_TYPES = {"Class A", "Class B"}


def is_sar_aircraft(mmsi: str) -> bool:
    """True for an MMSI of the SAR aircraft form 111MIDxxx (ITU-R M.585)."""
    return len(mmsi) == 9 and mmsi.startswith("111")

#: Percentiles reported for every distribution.
PERCENTILES = (50, 90, 99)

#: Upper bounds of the buckets that position jumps are broken down by: the
#: interval between the two reports (seconds) and the distance between them
#: (km). Each bound is inclusive ("1-5 s" is over 1 and at most 5 seconds);
#: the last bucket of each is open-ended.
INTERVAL_BUCKETS_SECONDS = (1, 5, 30, 300)
DISTANCE_BUCKETS_KM = (0.1, 1.0, 10.0)


def _bucket(value: float, bounds: tuple[float, ...], unit: str) -> str:
    lower = 0.0
    for upper in bounds:
        if value <= upper:
            return f"{lower:g}-{upper:g} {unit}"
        lower = upper
    return f">{lower:g} {unit}"


def _empty_buckets(bounds: tuple[float, ...], unit: str) -> dict[str, int]:
    edges = [*bounds, bounds[-1] + 1]
    return {_bucket(edge, bounds, unit): 0 for edge in edges}

#: Result keys that hold per-gap or per-hull-day lists: written by --json,
#: left out of the text summary.
DETAIL_KEYS = ("gap_lengths_minutes", "jump_distances_km", "hull_days")


@dataclass
class _Track:
    last_ts: datetime
    last_lat: float
    last_lon: float
    # Where the last transition started, if it was a large jump that was not
    # itself a return: a large jump back to near here is that jump's return.
    jumped_from: tuple[float, float] | None = None


@dataclass
class _HullDay:
    first_seen: datetime
    last_seen: datetime
    reports_with_fix: int = 0
    no_fix_reports: int = 0
    gap_checked_transitions: int = 0
    gaps: int = 0
    gap_minutes: list[float] = field(default_factory=list)
    jump_checked_transitions: int = 0
    jumps: int = 0


def _hull_day(
    hull_days: dict[tuple[str, str], _HullDay], mmsi: str, ts: datetime
) -> _HullDay:
    key = (mmsi, ts.date().isoformat())
    day = hull_days.get(key)
    if day is None:
        day = hull_days[key] = _HullDay(first_seen=ts, last_seen=ts)
    else:
        day.first_seen = min(day.first_seen, ts)
        day.last_seen = max(day.last_seen, ts)
    return day


def percentile(sorted_values: list[float], pct: float) -> float | None:
    """Linear-interpolation percentile of an ascending list (numpy's default)."""
    if not sorted_values:
        return None
    position = (len(sorted_values) - 1) * pct / 100.0
    lower = math.floor(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def summarise(values: list[float]) -> dict[str, float | int | None]:
    """Count, mean, the PERCENTILES and maximum of a list of numbers."""
    ordered = sorted(values)
    summary: dict[str, float | int | None] = {
        "count": len(ordered),
        "mean": sum(ordered) / len(ordered) if ordered else None,
    }
    for pct in PERCENTILES:
        summary[f"p{pct}"] = percentile(ordered, pct)
    summary["max"] = ordered[-1] if ordered else None
    return summary


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def measure(path: str) -> dict[str, object]:
    total = 0
    vessel_rows = 0
    missing = {"draught": 0, "nav_status": 0, "cargo_type": 0, "imo": 0}
    missing_vessel = {"draught": 0, "nav_status": 0, "cargo_type": 0, "imo": 0}
    mmsis: set[str] = set()
    gap_count = 0
    jump_count = 0
    # Denominators for the gap and jump rates: consecutive same-MMSI pairs
    # that were actually compared, as opposed to every vessel row (which
    # also holds each MMSI's first report, no-fix rows and parse failures).
    gap_checked = 0
    jump_checked = 0
    checked_by_interval = _empty_buckets(INTERVAL_BUCKETS_SECONDS, "s")
    jumps_by_interval = _empty_buckets(INTERVAL_BUCKETS_SECONDS, "s")
    jumps_by_distance = _empty_buckets(DISTANCE_BUCKETS_KM, "km")
    jump_distances: list[float] = []
    large_jumps = 0
    large_jump_returns = 0
    # Pairs whose timestamp does not move forward, neither checked for a gap
    # nor for a jump: two reports in the same second (timestamps have
    # one-second resolution, so elapsed time is zero and speed undefined),
    # or a row older than the previous one from that MMSI (out of order).
    same_second = 0
    out_of_order = 0
    no_fix_count = 0
    # Vessel rows dropped from the transition logic because a field did
    # not parse; counted so the skip is visible rather than silent.
    bad_timestamp = 0
    bad_coordinates = 0
    tracks: dict[str, _Track] = {}
    gap_minutes: list[float] = []
    hull_days: dict[tuple[str, str], _HullDay] = {}

    with open(path, newline="", encoding="utf-8", errors="replace") as handle:
        reader = csv.DictReader(handle)
        # The published header starts with "# Timestamp"; the comment marker
        # is part of the file format, not a real part of the column name.
        if reader.fieldnames:
            reader.fieldnames = [
                name.lstrip("#").strip() for name in reader.fieldnames
            ]
        for row in reader:
            total += 1
            mmsi = row["MMSI"]
            mmsis.add(mmsi)
            is_vessel = row["Type of mobile"] in VESSEL_TYPES and not is_sar_aircraft(mmsi)

            if row["Draught"] == "":
                missing["draught"] += 1
                if is_vessel:
                    missing_vessel["draught"] += 1
            if row["Navigational status"] == "Unknown value":
                missing["nav_status"] += 1
                if is_vessel:
                    missing_vessel["nav_status"] += 1
            if row["Cargo type"] == "":
                missing["cargo_type"] += 1
                if is_vessel:
                    missing_vessel["cargo_type"] += 1
            if row["IMO"] == "Unknown":
                missing["imo"] += 1
                if is_vessel:
                    missing_vessel["imo"] += 1
            if is_vessel:
                vessel_rows += 1

            if not is_vessel:
                continue
            try:
                ts = datetime.strptime(row["Timestamp"], "%d/%m/%Y %H:%M:%S")
            except ValueError:
                bad_timestamp += 1
                continue
            try:
                lat, lon = float(row["Latitude"]), float(row["Longitude"])
            except ValueError:
                bad_coordinates += 1
                continue

            # lat = 91 (sometimes paired with lon = 0) is AIS's own "no
            # position fix" sentinel, not a real position. Treating it as
            # real created a bogus "jump" on every transition in and out of
            # it (a 1-second gap to/from 91 degrees north looks like
            # millions of knots): skip it instead of tracking or comparing
            # against it, leaving the last known good position in place for
            # whenever a real fix returns.
            day = _hull_day(hull_days, mmsi, ts)
            if lat > 90 or lat < -90:
                no_fix_count += 1
                day.no_fix_reports += 1
                continue
            day.reports_with_fix += 1

            previous = tracks.get(mmsi)
            jumped_from: tuple[float, float] | None = None
            if previous is not None:
                elapsed_minutes = (ts - previous.last_ts).total_seconds() / 60.0
                if elapsed_minutes == 0:
                    same_second += 1
                elif elapsed_minutes < 0:
                    out_of_order += 1
                else:
                    gap_checked += 1
                    day.gap_checked_transitions += 1
                # Every silence over the threshold is a gap, however long:
                # the multi-hour ones are the behaviour this project is about.
                if elapsed_minutes > GAP_THRESHOLD_MINUTES:
                    gap_count += 1
                    gap_minutes.append(elapsed_minutes)
                    day.gaps += 1
                    day.gap_minutes.append(elapsed_minutes)
                # The cap applies to the jump check only: after hours out of
                # coverage, distance / time says nothing about teleporting.
                if 0 < elapsed_minutes <= JUMP_CHECK_MAX_MINUTES:
                    jump_checked += 1
                    interval = _bucket(elapsed_minutes * 60.0, INTERVAL_BUCKETS_SECONDS, "s")
                    checked_by_interval[interval] += 1
                    day.jump_checked_transitions += 1
                    distance_km = _haversine_km(
                        previous.last_lat, previous.last_lon, lat, lon
                    )
                    implied_knots = distance_km / KM_PER_NM / (elapsed_minutes / 60.0)
                    if implied_knots > JUMP_SPEED_THRESHOLD_KNOTS:
                        jump_count += 1
                        jumps_by_interval[interval] += 1
                        jumps_by_distance[
                            _bucket(distance_km, DISTANCE_BUCKETS_KM, "km")
                        ] += 1
                        day.jumps += 1
                        jump_distances.append(distance_km)
                        if distance_km > LARGE_JUMP_KM:
                            large_jumps += 1
                            start = previous.jumped_from
                            if start is not None and (
                                _haversine_km(start[0], start[1], lat, lon) <= LARGE_JUMP_KM
                            ):
                                large_jump_returns += 1
                            else:
                                jumped_from = (previous.last_lat, previous.last_lon)
            tracks[mmsi] = _Track(
                last_ts=ts, last_lat=lat, last_lon=lon, jumped_from=jumped_from
            )

    def rate(count: int, denominator: int) -> float | None:
        return count / denominator if denominator else None

    days = list(hull_days.values())
    per_hull_day = {
        "hull_days": len(days),
        "hull_days_with_a_transition": sum(1 for d in days if d.gap_checked_transitions),
        "hull_days_with_a_gap": sum(1 for d in days if d.gaps),
        "gaps_per_hull_day": summarise([float(d.gaps) for d in days]),
        # Rates only over hull-days that had something to examine.
        "gap_rate_per_transition": summarise(
            [d.gaps / d.gap_checked_transitions for d in days if d.gap_checked_transitions]
        ),
        "jump_rate_per_transition": summarise(
            [d.jumps / d.jump_checked_transitions for d in days if d.jump_checked_transitions]
        ),
    }

    return {
        "file": path,
        "thresholds": {
            "gap_minutes": GAP_THRESHOLD_MINUTES,
            "jump_knots": JUMP_SPEED_THRESHOLD_KNOTS,
            "jump_check_max_minutes": JUMP_CHECK_MAX_MINUTES,
            "large_jump_km": LARGE_JUMP_KM,
        },
        "total_messages": total,
        "distinct_mmsi": len(mmsis),
        "vessel_rows": vessel_rows,
        "missing_rate_all": {k: rate(v, total) for k, v in missing.items()},
        "missing_rate_vessel_only": {
            k: rate(v, vessel_rows) for k, v in missing_vessel.items()
        },
        "parse_failures_timestamp": bad_timestamp,
        "parse_failures_coordinates": bad_coordinates,
        "no_fix_count": no_fix_count,
        "no_fix_rate_per_vessel_row": rate(no_fix_count, vessel_rows),
        "same_second_pairs": same_second,
        "out_of_order_pairs": out_of_order,
        "gap_checked_transitions": gap_checked,
        "ais_gap_count": gap_count,
        "ais_gap_rate_per_transition": rate(gap_count, gap_checked),
        "ais_gap_rate_per_vessel_row": rate(gap_count, vessel_rows),
        "jump_checked_transitions": jump_checked,
        "position_jump_count": jump_count,
        "position_jump_rate_per_transition": rate(jump_count, jump_checked),
        "position_jump_rate_per_vessel_row": rate(jump_count, vessel_rows),
        "jump_checked_transitions_by_interval": checked_by_interval,
        "position_jumps_by_interval": jumps_by_interval,
        "position_jumps_by_distance": jumps_by_distance,
        "large_position_jumps": large_jumps,
        "large_jump_returns": large_jump_returns,
        "displaced_position_events": large_jumps - large_jump_returns,
        "displaced_position_rate_per_transition": rate(
            large_jumps - large_jump_returns, jump_checked
        ),
        "large_jump_distance_km": summarise(
            [km for km in jump_distances if km > LARGE_JUMP_KM]
        ),
        "gap_length_minutes": summarise(gap_minutes),
        "per_hull_day": per_hull_day,
        "gap_lengths_minutes": sorted(gap_minutes),
        "jump_distances_km": sorted(jump_distances),
        "hull_days": [
            {
                "mmsi": mmsi,
                "date": date,
                "first_seen": d.first_seen.isoformat(),
                "last_seen": d.last_seen.isoformat(),
                "reports_with_fix": d.reports_with_fix,
                "no_fix_reports": d.no_fix_reports,
                "gap_checked_transitions": d.gap_checked_transitions,
                "gaps": d.gaps,
                "gap_minutes": d.gap_minutes,
                "jump_checked_transitions": d.jump_checked_transitions,
                "jumps": d.jumps,
            }
            for (mmsi, date), d in sorted(hull_days.items())
        ],
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Measure AIS noise in a Danish Maritime Authority day file."
    )
    parser.add_argument("path", help="Danish AIS day file (CSV)")
    parser.add_argument(
        "--json",
        metavar="PATH",
        help="also write the full result, with per-gap and per-hull-day lists, as JSON",
    )
    args = parser.parse_args(argv)
    result = measure(args.path)
    for key, value in result.items():
        if key not in DETAIL_KEYS:
            print(f"{key}: {value}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as out:
            json.dump(result, out, indent=1)
            out.write("\n")


if __name__ == "__main__":
    main()
