"""The feature service: definitions, the in-process backend and reproducibility."""

from __future__ import annotations

import json
import math
from datetime import timedelta

from shifting_hulls import simulator_compliance
from shifting_hulls.features import (
    COMPLIANCE_FEATURES,
    DAY_ZERO,
    FEATURE_NAMES,
    MODEL_FEATURES,
    REMARK_PREFIX,
    TEXT_FEATURES,
    StreamFeatureStore,
    cutoff,
)
from shifting_hulls.simulator_ais import EPOCH
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_loop import RecordingPublisher, run_streams
from shifting_hulls.stream_system import StreamSystem

SMALL = SimulatorConfig(
    n_hulls=200, shadow_fraction=0.1, inspection_budget=5, messages_per_hull_per_day=2
)


def _ais(imo: str | None, mmsi: str, hours: float, ship_type: int = 70) -> dict[str, object]:
    return {
        "ts": (DAY_ZERO + timedelta(hours=hours)).isoformat(),
        "mmsi": mmsi,
        "imo": imo,
        "name": "SEA STAR",
        "flag": "PA",
        "ship_type": ship_type,
        "lat": 55.0,
        "lon": 11.0,
    }


def _event(imo: str | None, mmsi: str | None, hours: float, kind: str, note: str = "") -> dict:
    return {
        "event_type": kind,
        "imo": imo,
        "mmsi": mmsi,
        "event_time": (DAY_ZERO + timedelta(hours=hours - 1)).isoformat(),
        "publish_time": (DAY_ZERO + timedelta(hours=hours)).isoformat(),
        "note": note,
    }


def test_constants_match_the_simulator_without_importing_it_in_the_service() -> None:
    assert DAY_ZERO == EPOCH
    assert REMARK_PREFIX == simulator_compliance.REMARK_PREFIX
    reserved = set(TEXT_FEATURES) | set(COMPLIANCE_FEATURES)
    assert set(MODEL_FEATURES) | reserved == set(FEATURE_NAMES)
    assert not set(MODEL_FEATURES) & reserved


def test_features_use_only_data_before_the_day_and_resolve_identities() -> None:
    store = StreamFeatureStore()
    # Hull 9000001: two MMSIs linked by IMO, plus an IMO-less row of the
    # second, which counts through the link; a tanker.
    store.add("ais", _ais("9000001", "111111111", -400 * 24, ship_type=84))
    store.add("ais", _ais("9000001", "222222222", 5))
    store.add("ais", _ais(None, "222222222", 30))
    # Day 2 onwards must not count for a plan on day 2.
    store.add("ais", _ais("9000001", "333333333", 48))
    store.add("compliance", _event(None, "222222222", 20, "listing"))
    store.add("compliance", _event("9000001", None, 47, "detention", REMARK_PREFIX + "x"))
    store.add("compliance", _event("9000001", None, 48, "detention"))
    # An IMO-less row of an MMSI nobody linked belongs to no hull.
    store.add("ais", _ais(None, "999999999", 10))

    features = store.features(2)
    assert set(features) == {"9000001"}
    hull = features["9000001"]
    assert hull["mmsi_count"] == 2
    assert hull["is_tanker"] == 1
    assert hull["listings"] == 1 and hull["detentions"] == 1
    assert hull["has_remark"] == 1 and hull["remark_names_own_mmsi"] == 0
    assert math.isclose(hull["days_since_last_event"], 1 / 24)
    # In the 7-day window (hours -120 to 47) the hull was seen at hours 5
    # and 30 only; in the 14-day window on days 0 and 1 only.
    assert hull["longest_silence_hours_7d"] == 125
    assert hull["concurrent_mmsis_1d"] == 1
    assert hull["silent_days_14d"] == 12
    assert hull["new_mmsis_30d"] == 1

    assert math.isnan(store.features(0)["9000001"]["days_since_last_event"])
    assert store.features(3)["9000001"]["mmsi_count"] == 3


def test_a_remark_naming_one_of_the_hulls_own_mmsis_is_flagged() -> None:
    store = StreamFeatureStore()
    store.add("ais", _ais("9000001", "111111111", -50))
    store.add("ais", _ais("9000001", "222222222", -5))
    store.add(
        "compliance",
        _event("9000001", None, -1, "registry_change", REMARK_PREFIX + "Previously 111111111."),
    )
    assert store.features(0)["9000001"]["remark_names_own_mmsi"] == 1


def test_a_past_day_is_rebuilt_identically_after_more_data_arrives() -> None:
    system = StreamSystem("churn_rule", 1001, SMALL.inspection_budget, SMALL.clean_cooldown_days)
    run_streams(1001, SMALL, 6, system, system.decide)
    for day in (0, 3, 5):
        rebuilt = system.store.features(day)
        # Hulls that entered later bring back-dated history, so they appear;
        # the hulls the decision knew keep exactly their features.
        assert system.features_by_day[day].keys() <= rebuilt.keys()
        for imo, decided in system.features_by_day[day].items():
            values = rebuilt[imo]
            assert all(
                values[n] == decided[n] or (math.isnan(values[n]) and math.isnan(decided[n]))
                for n in FEATURE_NAMES
            )


def test_the_store_reads_the_published_envelope() -> None:
    publisher = RecordingPublisher()
    run_streams(1001, SMALL, 2, publisher, lambda day: None)
    store = StreamFeatureStore()
    for name, fields in publisher.entries:
        store.xadd(name, fields)
    decoded = StreamFeatureStore()
    for name, fields in publisher.entries:
        decoded.add(name, json.loads(fields["data"]))
    assert json.dumps(store.features(1), sort_keys=True) == json.dumps(
        decoded.features(1), sort_keys=True
    )
    assert len(store.features(1)) >= SMALL.n_hulls


def test_cutoff_is_the_start_of_the_day() -> None:
    assert cutoff(3) == DAY_ZERO + timedelta(days=3)
