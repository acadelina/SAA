"""Unit tests for scripts/analysis/measure_danish_ais_noise.py.

The fixture, tests/fixtures/danish_ais_sample.csv, is a 15-row file in the
Danish Maritime Authority format with known answers. It pins the
definitions behind the numbers in docs/evidence_log.md:

* Hull A (211000001): a 25-minute gap, then a 7 h 25 min gap to a point
  about 480 nm away (65 knots if it were checked, so it must not be), then
  a latitude-91 "no fix" report, then two ordinary one-minute steps.
* Hull B (211000002): a one-minute step of 0.14 degrees of latitude
  (about 504 knots), a same-second duplicate, one row with an unparseable
  timestamp, one with a blank latitude and one older than the row before.
* One base-station row and two rows from a SAR aircraft (MMSI 111219510,
  labelled Class A, flying at 80 knots), which count for the all-records
  missing-field rate but never for the vessel-only rates or transitions.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "analysis"))

import measure_danish_ais_noise as noise  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "danish_ais_sample.csv"


@pytest.fixture(scope="module")
def result() -> dict[str, Any]:
    return noise.measure(str(FIXTURE))


def _hull_day(result: dict[str, Any], mmsi: str) -> dict[str, Any]:
    (record,) = [d for d in result["hull_days"] if d["mmsi"] == mmsi]
    return record


def test_row_counts(result: dict[str, Any]) -> None:
    assert result["total_messages"] == 15
    assert result["vessel_rows"] == 12
    assert result["distinct_mmsi"] == 4


def test_missing_fields_use_both_bases(result: dict[str, Any]) -> None:
    # Hull A's six rows, the base station and the aircraft have IMO "Unknown".
    assert result["missing_rate_all"]["imo"] == pytest.approx(9 / 15)
    assert result["missing_rate_vessel_only"]["imo"] == pytest.approx(6 / 12)


def test_25_minute_gap_counts(result: dict[str, Any]) -> None:
    assert 25.0 in result["gap_lengths_minutes"]


def test_gap_longer_than_the_jump_cap_is_a_gap_but_not_jump_checked(
    result: dict[str, Any],
) -> None:
    assert 445.0 in result["gap_lengths_minutes"]
    assert 445.0 > noise.JUMP_CHECK_MAX_MINUTES
    hull_a = _hull_day(result, "211000001")
    # Four forward transitions, all checked for a gap; the 7 h 25 min one
    # is the only one not checked for a jump, so its 65 knots never count.
    assert hull_a["gap_checked_transitions"] == 4
    assert hull_a["jump_checked_transitions"] == 3
    assert hull_a["gaps"] == 2
    assert hull_a["jumps"] == 0


def test_no_fix_sentinel_is_excluded_without_a_bogus_jump(result: dict[str, Any]) -> None:
    assert result["no_fix_count"] == 1
    hull_a = _hull_day(result, "211000001")
    assert hull_a["no_fix_reports"] == 1
    assert hull_a["reports_with_fix"] == 5
    assert hull_a["jumps"] == 0


def test_504_knot_transition_is_a_jump(result: dict[str, Any]) -> None:
    hull_b = _hull_day(result, "211000002")
    assert hull_b["jumps"] == 1
    assert result["position_jump_count"] == 1


def test_sar_aircraft_labelled_class_a_is_not_a_vessel(result: dict[str, Any]) -> None:
    assert noise.is_sar_aircraft("111219510")
    assert not noise.is_sar_aircraft("211000001")
    assert [d for d in result["hull_days"] if d["mmsi"] == "111219510"] == []
    # Its 80-knot step would otherwise be a second jump.
    assert result["position_jump_count"] == 1


def test_jumps_are_broken_down_by_interval_and_distance(result: dict[str, Any]) -> None:
    # Bucket bounds are inclusive at the top: "30-300 s" is (30, 300].
    # Checked: hull A's 120 s and 60 s steps and hull B's 60 s step, plus
    # hull A's 25-minute gap; the 7 h 25 min interval is not checked.
    assert result["jump_checked_transitions_by_interval"] == {
        "0-1 s": 0,
        "1-5 s": 0,
        "5-30 s": 0,
        "30-300 s": 3,
        ">300 s": 1,
    }
    assert result["position_jumps_by_interval"]["30-300 s"] == 1
    # Hull B's 504-knot step covers about 15.6 km.
    assert result["position_jumps_by_distance"][">10 km"] == 1
    assert sum(result["position_jumps_by_distance"].values()) == 1


def test_parse_failures_are_counted(result: dict[str, Any]) -> None:
    assert result["parse_failures_timestamp"] == 1
    assert result["parse_failures_coordinates"] == 1


def test_pairs_that_do_not_move_forward_are_counted_apart(result: dict[str, Any]) -> None:
    assert result["same_second_pairs"] == 1
    assert result["out_of_order_pairs"] == 1


def test_rates_use_examined_transitions(result: dict[str, Any]) -> None:
    # Hull A: 4 gap-checked, 3 jump-checked. Hull B: 1 of each.
    assert result["gap_checked_transitions"] == 5
    assert result["jump_checked_transitions"] == 4
    assert result["ais_gap_count"] == 2
    assert result["ais_gap_rate_per_transition"] == pytest.approx(2 / 5)
    assert result["ais_gap_rate_per_vessel_row"] == pytest.approx(2 / 12)
    assert result["position_jump_rate_per_transition"] == pytest.approx(1 / 4)
    assert result["position_jump_rate_per_vessel_row"] == pytest.approx(1 / 12)


def test_gap_length_percentiles(result: dict[str, Any]) -> None:
    lengths = result["gap_length_minutes"]
    assert lengths["count"] == 2
    assert lengths["max"] == pytest.approx(445.0)
    # Linear interpolation between 25 and 445.
    assert lengths["p50"] == pytest.approx(235.0)
    assert lengths["p90"] == pytest.approx(403.0)
    assert lengths["p99"] == pytest.approx(440.8)


def test_per_hull_day_summary(result: dict[str, Any]) -> None:
    per_day = result["per_hull_day"]
    assert per_day["hull_days"] == 2
    assert per_day["hull_days_with_a_gap"] == 1
    assert per_day["gaps_per_hull_day"]["max"] == 2


def test_percentile_matches_linear_interpolation() -> None:
    values = [1.0, 2.0, 3.0, 4.0]
    assert noise.percentile(values, 50) == pytest.approx(2.5)
    assert noise.percentile(values, 100) == pytest.approx(4.0)
    assert noise.percentile([7.0], 99) == pytest.approx(7.0)
    assert noise.percentile([], 50) is None


def test_main_writes_json_with_the_lists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "noise.json"
    noise.main([str(FIXTURE), "--json", str(out)])
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["gap_lengths_minutes"] == [25.0, 445.0]
    assert len(data["hull_days"]) == 2
    printed = capsys.readouterr().out
    assert "ais_gap_count: 2" in printed
    # The long lists go to the JSON file only, not the text summary.
    keys = {line.split(":", 1)[0] for line in printed.splitlines()}
    assert "gap_lengths_minutes" not in keys
    assert "hull_days" not in keys


def test_jump_distances_are_kept(result: dict[str, Any]) -> None:
    # Hull B's 504-knot step: 0.14 degrees of latitude, about 15.6 km.
    (distance,) = result["jump_distances_km"]
    assert distance == pytest.approx(15.57, abs=0.01)
    assert result["large_position_jumps"] == 1
    assert result["large_jump_returns"] == 0
    assert result["displaced_position_events"] == 1
    assert result["displaced_position_rate_per_transition"] == pytest.approx(1 / 4)


_HEADER = (
    "# Timestamp,Type of mobile,MMSI,Latitude,Longitude,Navigational status,"
    "IMO,Draught,Cargo type\n"
)


def _row(ts: str, lat: float, lon: float = 10.0, mmsi: str = "211000009") -> str:
    return f"26/02/2025 {ts},Class A,{mmsi},{lat},{lon},Moored,Unknown,5.0,\n"


def test_one_displaced_report_is_one_event_not_two(tmp_path: Path) -> None:
    # Moored at 55.0 N, one report 50 km north, then back: two large jumps,
    # the second a return, so one displaced-position event. Then a single
    # one-way large jump that never comes back.
    path = tmp_path / "displaced.csv"
    path.write_text(
        _HEADER
        + _row("00:00:00", 55.0)
        + _row("00:00:10", 55.45)
        + _row("00:00:20", 55.0)
        + _row("00:00:30", 55.0)
        + _row("00:00:40", 56.0),
        encoding="utf-8",
    )
    result = noise.measure(str(path))
    assert result["position_jump_count"] == 3
    assert result["large_position_jumps"] == 3
    assert result["large_jump_returns"] == 1
    assert result["displaced_position_events"] == 2
    assert len(result["jump_distances_km"]) == 3


def test_small_jumps_are_kept_but_are_not_displaced_positions(tmp_path: Path) -> None:
    # 200 m in one second is a jump (about 389 knots) but only scatter.
    path = tmp_path / "scatter.csv"
    path.write_text(
        _HEADER + _row("00:00:00", 55.0) + _row("00:00:01", 55.0018), encoding="utf-8"
    )
    result = noise.measure(str(path))
    assert result["position_jump_count"] == 1
    assert result["large_position_jumps"] == 0
    assert result["displaced_position_events"] == 0
    assert result["jump_distances_km"][0] == pytest.approx(0.2, abs=0.01)
