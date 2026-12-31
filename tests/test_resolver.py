"""The plain track-matching baseline of the identity resolver."""

from __future__ import annotations

from datetime import timedelta

import pytest

from shifting_hulls.features import DAY_ZERO
from shifting_hulls.resolver import IdentityRecord, distance_nm, merge_by_mmsi, track_match


def record(
    mmsi: str,
    first_hour: float,
    last_hour: float,
    *,
    imo: str | None = None,
    tanker: bool = True,
    start: tuple[float, float] = (55.0, 11.0),
    end: tuple[float, float] = (55.0, 11.0),
) -> IdentityRecord:
    return IdentityRecord(
        mmsi=mmsi,
        imo=imo,
        names=["SEA STAR"],
        flags=["PA"],
        tanker=tanker,
        first_seen=DAY_ZERO + timedelta(hours=first_hour),
        last_seen=DAY_ZERO + timedelta(hours=last_hour),
        first_position=start,
        last_position=end,
    )


def test_reported_imos_decide_first() -> None:
    same = track_match([record("1", 0, 10, imo="9000001"), record("2", 5, 20, imo="9000001")])
    assert same == {
        "same_hull": True,
        "confidence": 1.0,
        "reason": "every MMSI reports IMO 9000001",
    }
    different = track_match([record("1", 0, 10, imo="9000001"), record("2", 20, 30, imo="9000002")])
    assert not different["same_hull"] and different["confidence"] == 1.0


def test_records_sharing_an_mmsi_are_one_transponder() -> None:
    # A hull's own timeline: the same MMSI with and without the IMO, overlapping.
    own = [record("1", 0, 10, imo="9000001"), record("1", 5, 8)]
    assert track_match(own) == {
        "same_hull": True,
        "confidence": 1.0,
        "reason": "every record has MMSI 1",
    }
    # Merged, MMSI 1 carries the IMO and runs from hour 0 to hour 10.
    with_second = own + [record("2", 4, 20, imo="9000001")]
    assert track_match(with_second)["reason"] == "every MMSI reports IMO 9000001"
    merged = merge_by_mmsi([*own, record("2", 12, 20)])
    assert [(r.mmsi, r.imo) for r in merged] == [("1", "9000001"), ("2", None)]
    assert merged[0].last_seen == DAY_ZERO + timedelta(hours=10)
    assert track_match([*own, record("2", 12, 20)])["same_hull"]
    assert not track_match([*own, record("2", 9, 20)])["same_hull"]


def test_a_possible_hand_over_of_the_same_ship_type_is_one_hull() -> None:
    # One degree of latitude is 60 nm; 10 hours at 30 knots covers 300 nm.
    verdict = track_match(
        [
            record("1", 0, 10, imo="9000001", end=(55.0, 11.0)),
            record("2", 20, 30, start=(56.0, 11.0)),
        ]
    )
    assert verdict["same_hull"] and verdict["confidence"] == 0.6


def test_an_impossible_move_overlap_or_other_ship_type_means_two_hulls() -> None:
    too_far = track_match(
        [record("1", 0, 10, end=(55.0, 11.0)), record("2", 11, 20, start=(60.0, 11.0))]
    )
    assert not too_far["same_hull"] and "knots" in too_far["reason"]
    overlap = track_match([record("1", 0, 10), record("2", 5, 20)])
    assert not overlap["same_hull"] and "same time" in overlap["reason"]
    other_type = track_match([record("1", 0, 10), record("2", 20, 30, tanker=False)])
    assert not other_type["same_hull"] and "ship types" in other_type["reason"]


def test_records_need_a_second_record_and_a_time_zone() -> None:
    with pytest.raises(ValueError, match="at least two"):
        track_match([record("1", 0, 10)])
    with pytest.raises(ValueError, match="timezone"):
        IdentityRecord.model_validate(
            {**record("1", 0, 10).model_dump(), "first_seen": "2026-01-01T00:00:00"}
        )


def test_distance_is_in_nautical_miles() -> None:
    assert distance_nm((55.0, 11.0), (56.0, 11.0)) == pytest.approx(60.0, rel=0.01)
