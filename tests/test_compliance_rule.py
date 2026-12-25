"""The compliance rule of E19: a deterministic blend of the scorer and the evidence it cannot see.

The method is the headroom probe: whatever it cannot gain, an agent reading the
same channels cannot gain either, because it applies that evidence directly and
without the model's noise.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from shifting_hulls.baselines import RankedHull
from shifting_hulls.stream_system import COMPLIANCE_METHOD, METHODS, StreamSystem


class FlatScorer:
    """A scorer that rates every hull the same, so the blend alone orders the ranking."""

    def check_unseen(self, seed: int) -> None:
        return None

    def rank(self, features: dict[str, dict[str, float]]) -> list[RankedHull]:
        return [RankedHull(imo, 0.5) for imo in sorted(features)]


def _system() -> StreamSystem:
    return StreamSystem(
        COMPLIANCE_METHOD,
        seed=1,
        budget=20,
        clean_cooldown_days=7,
        scorer=cast(Any, FlatScorer()),
    )


def test_the_rule_lifts_a_flagged_hull_above_its_scorer_place() -> None:
    quiet = {"1111111": {"days_since_last_event": 400.0}}
    flagged = {
        "1111111": {"days_since_last_event": 400.0},
        "2222222": {
            "days_since_last_event": 3.0,
            "detentions": 1.0,
            "listings": 1.0,
            "registry_changes": 1.0,
            "events_30d": 2.0,
            "has_remark": 1.0,
        },
    }
    assert [hull.imo for hull in _system().rank(quiet)] == ["1111111"]
    # The scorer rates both hulls 0.5; only the evidence separates them.
    assert [hull.imo for hull in _system().rank(flagged)][0] == "2222222"


def test_the_rule_is_the_scorers_ranking_when_no_hull_has_evidence() -> None:
    features = {"1111111": {}, "2222222": {}}
    assert [hull.imo for hull in _system().rank(features)] == ["1111111", "2222222"]


def test_the_rule_needs_a_scorer() -> None:
    with pytest.raises(ValueError, match="needs a trained scorer"):
        StreamSystem(COMPLIANCE_METHOD, seed=1, budget=20, clean_cooldown_days=7)


def test_the_rule_is_a_method_of_the_experiment_harness() -> None:
    assert COMPLIANCE_METHOD in METHODS


def test_the_rule_is_deterministic() -> None:
    features = {
        "1111111": {"detentions": 1.0, "days_since_last_event": 400.0},
        "2222222": {"listings": 1.0, "days_since_last_event": 400.0},
        "3333333": {},
    }
    first = [(hull.imo, hull.score) for hull in _system().rank(features)]
    second = [(hull.imo, hull.score) for hull in _system().rank(features)]
    assert first == second
