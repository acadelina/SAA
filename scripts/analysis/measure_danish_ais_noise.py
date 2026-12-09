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
    python -I scripts/analysis/measure_danish_ais_noise.py data/danish_ais/aisdk-2025-02-26.csv

What is measured, and the definitions used (the plan does not pin these
down, so they are fixed here rather than left implicit):

* Missing fields. Draught and Cargo type are missing when the CSV field is
  blank; Navigational status is missing when it reads "Unknown value"; IMO
  is missing when it is the literal string "Unknown". Reported twice: over
  every record, and restricted to Class A/B vessel reports, since base
  stations, AtoN and SAR aircraft structurally never carry these fields and
  would inflate the rate without being a vessel-reporting problem.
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
* Rates. Gap and jump rates are reported per transition actually examined
  (a pair of consecutive same-MMSI vessel reports with valid fixes and a
  forward-moving timestamp; for jumps, also at most six hours apart) and,
  for comparison with the first run, per vessel row. The per-transition
  rate is the one to quote.
* Parse failures. A vessel row whose timestamp or coordinates do not parse
  is left out of the transition logic and counted (timestamp first, then
  coordinates), so the number skipped is printed rather than hidden.
"""

from __future__ import annotations

import csv
import math
import sys
from dataclasses import dataclass
from datetime import datetime

GAP_THRESHOLD_MINUTES = 15.0
JUMP_SPEED_THRESHOLD_KNOTS = 60.0
# Longest interval checked for a position jump (gaps are counted at any length).
JUMP_CHECK_MAX_MINUTES = 6 * 60.0
EARTH_RADIUS_KM = 6371.0
KM_PER_NM = 1.852

VESSEL_TYPES = {"Class A", "Class B"}


@dataclass
class _Track:
    last_ts: datetime
    last_lat: float
    last_lon: float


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
    # Pairs whose timestamp does not move forward (duplicate reports in the
    # same second, or out-of-order rows): neither checked for a gap nor
    # for a jump.
    non_increasing = 0
    no_fix_count = 0
    # Vessel rows dropped from the transition logic because a field did
    # not parse; counted so the skip is visible rather than silent.
    bad_timestamp = 0
    bad_coordinates = 0
    tracks: dict[str, _Track] = {}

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
            is_vessel = row["Type of mobile"] in VESSEL_TYPES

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
            if lat > 90 or lat < -90:
                no_fix_count += 1
                continue

            previous = tracks.get(mmsi)
            if previous is not None:
                elapsed_minutes = (ts - previous.last_ts).total_seconds() / 60.0
                if elapsed_minutes <= 0:
                    non_increasing += 1
                else:
                    gap_checked += 1
                # Every silence over the threshold is a gap, however long:
                # the multi-hour ones are the behaviour this project is about.
                if elapsed_minutes > GAP_THRESHOLD_MINUTES:
                    gap_count += 1
                # The cap applies to the jump check only: after hours out of
                # coverage, distance / time says nothing about teleporting.
                if 0 < elapsed_minutes <= JUMP_CHECK_MAX_MINUTES:
                    jump_checked += 1
                    distance_km = _haversine_km(
                        previous.last_lat, previous.last_lon, lat, lon
                    )
                    implied_knots = distance_km / KM_PER_NM / (elapsed_minutes / 60.0)
                    if implied_knots > JUMP_SPEED_THRESHOLD_KNOTS:
                        jump_count += 1
            tracks[mmsi] = _Track(last_ts=ts, last_lat=lat, last_lon=lon)

    def rate(count: int, denominator: int) -> float:
        return count / denominator if denominator else float("nan")

    return {
        "file": path,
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
        "non_increasing_timestamp_pairs": non_increasing,
        "gap_checked_transitions": gap_checked,
        "ais_gap_count": gap_count,
        "ais_gap_rate_per_transition": rate(gap_count, gap_checked),
        "ais_gap_rate_per_vessel_row": rate(gap_count, vessel_rows),
        "jump_checked_transitions": jump_checked,
        "position_jump_count": jump_count,
        "position_jump_rate_per_transition": rate(jump_count, jump_checked),
        "position_jump_rate_per_vessel_row": rate(jump_count, vessel_rows),
    }


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} <path-to-csv>")
    result = measure(sys.argv[1])
    for key, value in result.items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()
