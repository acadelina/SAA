"""E13's resolver measurement: the labelled pairs, F1 and calibration (issue #23)."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

from shifting_hulls.simulator_config import SimulatorConfig
from tests.test_resolver import record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "analysis"))

import measure_resolver  # noqa: E402


def test_the_resolver_pairs_are_labelled_from_the_reported_imo_and_hide_it() -> None:
    config = SimulatorConfig(n_hulls=100, shadow_fraction=0.1, messages_per_hull_per_day=2)
    by_hull = measure_resolver.records_by_hull(measure_resolver.simulated_groups(1001, config, 1))
    hull_of = {(r.mmsi, r.first_seen): imo for imo, records in by_hull.items() for r in records}
    pairs = measure_resolver.build_pairs(by_hull, 20, random.Random(0))
    assert sum(p.same_hull for p in pairs) == 10
    for pair in pairs:
        left, right = (hull_of[(r.mmsi, r.first_seen)] for r in (pair.left, pair.right))
        assert (left == right) == pair.same_hull
        assert pair.left.imo is None and pair.right.imo is None
        assert pair.left.mmsi != pair.right.mmsi or not pair.same_hull


def test_f1_counts_every_verdict_and_calibration_leaves_errors_out() -> None:
    a, b = record("111111111", 0, 1), record("222222222", 2, 3)
    pairs = [measure_resolver.Pair(a, b, label) for label in (True, True, False, False)]
    verdicts = [
        {"same_hull": True, "confidence": 0.9},
        {"same_hull": False, "confidence": 0.6},
        {"same_hull": True, "confidence": 0.95},
        {"same_hull": False, "confidence": 0.0, "error": "no verdict"},
    ]
    assert measure_resolver.f1_scores(pairs, verdicts) == {
        "precision": 0.5,
        "recall": 0.5,
        "f1": 0.5,
    }
    rows, ece = measure_resolver.calibration(pairs, verdicts)
    counts = {label: count for label, count, _, _ in rows}
    assert counts == {
        "[0.0, 0.5)": 0,
        "[0.5, 0.6)": 0,
        "[0.6, 0.7)": 1,
        "[0.7, 0.8)": 0,
        "[0.8, 0.9)": 0,
        "[0.9, 1.0]": 2,
    }
    # Bins over the three verdicts: {0.6 wrong}, {0.9 right, 0.95 wrong}.
    assert ece == pytest.approx((1 * 0.6 + 2 * abs(0.5 - 0.925)) / 3)
