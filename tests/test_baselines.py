"""Unit tests for the random picker baseline (no database needed)."""

from __future__ import annotations

import random

from shifting_hulls.baselines import pick_random


def test_pick_random_draws_distinct_hulls_from_the_eligible_set() -> None:
    eligible = [f"93000{i:02d}" for i in range(50)]
    plan = pick_random(eligible, 20, random.Random(1))
    assert len(plan) == len(set(plan)) == 20
    assert set(plan) <= set(eligible)


def test_pick_random_ignores_the_input_order() -> None:
    eligible = [f"93000{i:02d}" for i in range(50)]
    shuffled = list(reversed(eligible))
    assert pick_random(eligible, 5, random.Random(1)) == pick_random(
        shuffled, 5, random.Random(1)
    )


def test_pick_random_returns_every_hull_when_fewer_than_k_are_eligible() -> None:
    assert sorted(pick_random(["9300001", "9300002"], 20, random.Random(1))) == [
        "9300001",
        "9300002",
    ]
