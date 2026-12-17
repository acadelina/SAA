"""The risk scorer: the split by time and by seed, freezing, retraining and AUC."""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator
from dataclasses import replace
from functools import cache
from pathlib import Path

import pytest

from shifting_hulls.scorer import (
    LabelledRow,
    RiskScorer,
    SplitViolation,
    TrainingSplit,
    auc,
    check_rows,
    retrain_scorer,
    train_frozen_scorer,
    train_scorer,
)
from shifting_hulls.simulator_config import EVALUATION_SEEDS, SimulatorConfig
from shifting_hulls.simulator_loop import StreamRun, run_streams
from shifting_hulls.stream_system import StreamSystem

SMALL = SimulatorConfig(
    n_hulls=200, shadow_fraction=0.1, inspection_budget=5, messages_per_hull_per_day=2
)
DAYS = 10
SPLIT_DAY = 6


@pytest.fixture(autouse=True)
def _quiet() -> Iterator[None]:
    logging.disable(logging.WARNING)
    yield
    logging.disable(logging.NOTSET)


def run_method(seed: int, method: str, **kwargs: object) -> tuple[StreamSystem, StreamRun]:
    system = StreamSystem(
        method, seed, SMALL.inspection_budget, SMALL.clean_cooldown_days, **kwargs  # type: ignore[arg-type]
    )
    return system, run_streams(seed, SMALL, DAYS, system, system.decide)


@cache
def labels(seed: int) -> tuple[LabelledRow, ...]:
    """The selective labels of the churn rule's and the random picker's runs of ``seed``."""
    rows: list[LabelledRow] = []
    for method in ("churn_rule", "random"):
        system, _ = run_method(seed, method)
        rows.extend(system.own_labels())
    return tuple(rows)


def train_rows(seeds: tuple[int, ...] = (1001, 1002, 1003)) -> list[LabelledRow]:
    return [row for seed in seeds for row in labels(seed) if row.day < SPLIT_DAY]


def test_the_split_refuses_overlapping_seeds_and_evaluation_seeds() -> None:
    with pytest.raises(SplitViolation, match="both training and test"):
        TrainingSplit(frozenset({1001, 1002}), 5, frozenset({1002}))
    with pytest.raises(SplitViolation, match="evaluation seeds"):
        TrainingSplit(frozenset({1001, EVALUATION_SEEDS[0]}), 5)
    with pytest.raises(SplitViolation, match="before the training cutoff"):
        TrainingSplit(frozenset({1001}), 5, frozenset({1002}), test_from_day=4)


def test_training_rows_from_a_test_seed_or_a_late_day_raise() -> None:
    split = TrainingSplit(frozenset({1001, 1002, 1003}), SPLIT_DAY, frozenset({1004}))
    rows = train_rows()
    late = replace(rows[0], day=SPLIT_DAY)
    other = replace(rows[0], seed=1004)
    with pytest.raises(SplitViolation, match="not before day"):
        train_scorer([*rows, late], split)
    with pytest.raises(SplitViolation, match="not a training seed"):
        train_scorer([*rows, other], split)
    with pytest.raises(SplitViolation, match="before the test window"):
        check_rows([replace(rows[0], seed=1004, day=0)], split, "test")
    with pytest.raises(SplitViolation, match="not a training seed"):
        train_frozen_scorer([replace(rows[0], seed=EVALUATION_SEEDS[0])], DAYS)


def test_a_scorer_refuses_a_seed_it_was_trained_on() -> None:
    scorer = train_scorer(train_rows(), TrainingSplit(frozenset({1001, 1002, 1003}), SPLIT_DAY))
    with pytest.raises(SplitViolation, match="trained on seed 1001"):
        StreamSystem("scorer", 1001, 5, 7, scorer=scorer)
    StreamSystem("scorer", 1004, 5, 7, scorer=scorer)


def test_the_scorer_is_deterministic_and_round_trips_through_a_file(tmp_path: Path) -> None:
    split = TrainingSplit(frozenset({1001, 1002, 1003}), SPLIT_DAY)
    first = train_scorer(train_rows(), split)
    second = train_scorer(list(reversed(train_rows())), split)
    assert first.info.version == second.info.version

    first.save(tmp_path / "scorer.txt")
    loaded = RiskScorer.load(tmp_path / "scorer.txt")
    assert loaded.info == first.info
    assert len(loaded.rows) == len(first.rows)
    features = labels(1004)[0].features
    assert loaded.rank({"x": features}) == first.rank({"x": features})


def test_the_frozen_scorer_beats_random_on_an_unseen_seed() -> None:
    split = TrainingSplit(frozenset({1001, 1002, 1003}), SPLIT_DAY, frozenset({1004}))
    scorer = train_scorer(train_rows(), split)
    _, scored = run_method(1004, "scorer", scorer=scorer)
    _, random = run_method(1004, "random")
    catches = sum(c.catches for c in scored.day_counts)
    assert catches > sum(c.catches for c in random.day_counts)
    assert not scored.skipped_days


def test_retraining_uses_only_the_runs_own_earlier_labels() -> None:
    base = train_scorer(train_rows(), TrainingSplit(frozenset({1001, 1002, 1003}), SPLIT_DAY))
    system, run = run_method(1004, "scorer", scorer=base, retrain_day=SPLIT_DAY)
    assert system.scorer is not None
    info = system.scorer.info
    assert info.retrained == (1004, SPLIT_DAY)
    assert info.base_version == base.info.version
    own = [row for row in system.scorer.rows if row.seed == 1004]
    assert own and max(row.day for row in own) < SPLIT_DAY
    assert len(run.day_counts) == DAYS

    with pytest.raises(SplitViolation, match="not before day"):
        retrain_scorer(base, [replace(own[0], day=SPLIT_DAY)], 1004, SPLIT_DAY)
    with pytest.raises(SplitViolation, match="not from run"):
        retrain_scorer(base, [replace(own[0], seed=1005)], 1004, SPLIT_DAY)


def test_retraining_a_model_saved_without_its_rows_raises(tmp_path: Path) -> None:
    base = train_scorer(train_rows(), TrainingSplit(frozenset({1001, 1002, 1003}), SPLIT_DAY))
    base.save(tmp_path / "scorer.txt")
    (tmp_path / "scorer.rows.json").unlink()
    loaded = RiskScorer.load(tmp_path / "scorer.txt")
    own = [replace(row, seed=1004) for row in labels(1004) if row.day < SPLIT_DAY]
    with pytest.raises(ValueError, match="no training rows"):
        retrain_scorer(loaded, own, 1004, SPLIT_DAY)


def test_auc_counts_ties_as_half_and_needs_both_classes() -> None:
    assert auc([0.1, 0.4, 0.35, 0.8], [0, 0, 1, 1]) == 0.75
    assert auc([1, 1, 1], [0, 1, 0]) == 0.5
    assert math.isnan(auc([0.2, 0.3], [1, 1]))
