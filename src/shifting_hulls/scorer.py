"""The risk scorer: gradient-boosted trees on selective labels.

The scorer ranks hulls by a risk score between 0 and 1 (Milestone 2 plan,
Section 4), from the features of ``shifting_hulls.features``. It is trained
only on labels a real office could have: the outcomes of the inspections the
system itself made (``clean_results``, or the ``results`` stream). Those are
selective labels: only inspected hulls get one, and which hulls were
inspected depended on the method that chose them. Listing events can be
added as extra positive labels (``listing_labels``); they are off by default
(``docs/decisions.md`` D28).

**Split by time and by seed** (plan Section 5). :class:`TrainingSplit` is
checked by :func:`train_scorer` and :func:`check_rows`, which raise
:class:`SplitViolation` if a training row is from a test seed, from an
evaluation seed, or from a day at or after the split. A scorer refuses to
score a run of a seed it was trained on (:meth:`RiskScorer.check_unseen`).

**Frozen, with a retraining branch.** The scorer trained on the development
seeds is frozen for every evaluation seed. :func:`retrain_scorer` is the
drift condition of plan Section 5: on day 15 of a run it retrains on the
frozen model's rows plus the run's own outcomes of the days before, and the
new version scores the rest of the run.

Nothing here reads the simulator or its hidden truth; the labels come in as
:class:`LabelledRow` built from published records (``tests/test_scorer_leakage.py``).
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

import lightgbm as lgb
import numpy as np
import psycopg

from shifting_hulls.baselines import RankedHull
from shifting_hulls.features import (
    MODEL_FEATURES,
    Features,
    load_features,
    load_results,
    vector,
)
from shifting_hulls.simulator_config import DEV_SEEDS, EVALUATION_SEEDS

#: The day of the drift condition's retraining (plan Section 5).
RETRAIN_DAY = 15

#: LightGBM settings: small trees for a few thousand rows, one thread and the
#: deterministic mode so a given training set always gives the same model.
PARAMS: dict[str, object] = {
    "objective": "binary",
    "learning_rate": 0.05,
    "num_leaves": 15,
    "min_data_in_leaf": 20,
    "lambda_l2": 1.0,
    "num_threads": 1,
    "deterministic": True,
    "force_col_wise": True,
    "seed": 0,
    "verbose": -1,
}
ROUNDS = 200


class SplitViolation(ValueError):
    """Raised when training data would break the split by time and by seed."""


@dataclass(frozen=True)
class LabelledRow:
    """One label: a hull's features as of a decision day, and what was learnt.

    ``source`` is ``"inspection"`` for the system's own inspection outcome on
    ``day``, or ``"listing"`` for a listing published before ``day``.
    """

    seed: int
    day: int
    imo: str
    features: Mapping[str, float]
    label: int
    source: str = "inspection"


def labelled_rows(
    seed: int,
    results: Iterable[tuple[int, str, str]],
    features_by_day: Mapping[int, Features],
) -> list[LabelledRow]:
    """Join the system's own outcomes with the features it decided on.

    ``results`` are ``(day, imo, outcome)``; the features are those as of the
    start of ``day``, the ones the plan for that day was made from.
    """
    rows = []
    for day, imo, outcome in results:
        rows.append(
            LabelledRow(
                seed=seed,
                day=day,
                imo=imo,
                features=features_by_day[day][imo],
                label=int(outcome == "shadow"),
            )
        )
    return rows


def load_labelled_rows(conn: psycopg.Connection, seed: int, before_day: int) -> list[LabelledRow]:
    """The training query: the system's stored outcomes before ``before_day``, with features.

    Reads ``clean_results`` and, through the feature service, ``clean_ais`` and
    ``clean_compliance``; nothing else. ``seed`` is the run the database holds.
    """
    results = load_results(conn, before_day)
    features_by_day = {day: load_features(conn, day) for day in sorted({r[0] for r in results})}
    return labelled_rows(seed, results, features_by_day)


def listing_rows(
    seed: int, features_by_day: Mapping[int, Features], days: Iterable[int]
) -> list[LabelledRow]:
    """Positive rows for hulls whose first listing became visible on each of ``days``.

    A listing published during day ``d - 1`` is visible from day ``d``; the
    row carries the hull's features as of day ``d``.
    """
    rows = []
    for day in sorted(days):
        if day == 0 or day - 1 not in features_by_day or day not in features_by_day:
            continue
        before, now = features_by_day[day - 1], features_by_day[day]
        for imo, values in now.items():
            if values["listings"] > 0 and before.get(imo, {}).get("listings", 0) == 0:
                rows.append(LabelledRow(seed, day, imo, values, 1, "listing"))
    return rows


@dataclass(frozen=True)
class TrainingSplit:
    """Which seeds and days may train a scorer, and which may test it.

    Training rows must come from ``train_seeds`` and from days before
    ``train_before_day``; test rows from ``test_seeds`` and from days at or
    after ``test_from_day`` (default: ``train_before_day``). The two seed
    sets are disjoint and no evaluation seed may train (spec 6.1).
    """

    train_seeds: frozenset[int]
    train_before_day: int
    test_seeds: frozenset[int] = frozenset()
    test_from_day: int | None = None

    def __post_init__(self) -> None:
        if not self.train_seeds:
            raise SplitViolation("a split needs at least one training seed")
        overlap = self.train_seeds & self.test_seeds
        if overlap:
            raise SplitViolation(f"seeds {sorted(overlap)} are both training and test seeds")
        evaluation = self.train_seeds & set(EVALUATION_SEEDS)
        if evaluation:
            raise SplitViolation(
                f"evaluation seeds {sorted(evaluation)} may never train the scorer"
            )
        if self.test_from_day is not None and self.test_from_day < self.train_before_day:
            raise SplitViolation(
                f"test days start at {self.test_from_day}, before the training "
                f"cutoff {self.train_before_day}"
            )

    @property
    def test_start(self) -> int:
        return self.train_before_day if self.test_from_day is None else self.test_from_day


def check_rows(rows: Iterable[LabelledRow], split: TrainingSplit, role: str) -> None:
    """Raise :class:`SplitViolation` if a ``role`` ("train" or "test") row breaks ``split``."""
    if role not in ("train", "test"):
        raise ValueError(f"role must be 'train' or 'test', got {role!r}")
    for row in rows:
        if role == "train":
            if row.seed not in split.train_seeds:
                raise SplitViolation(f"training row of seed {row.seed} is not a training seed")
            if row.day >= split.train_before_day:
                raise SplitViolation(
                    f"training row of day {row.day} is not before day {split.train_before_day}"
                )
        else:
            if row.seed not in split.test_seeds:
                raise SplitViolation(f"test row of seed {row.seed} is not a test seed")
            if row.day < split.test_start:
                raise SplitViolation(
                    f"test row of day {row.day} is before the test window ({split.test_start})"
                )


@dataclass(frozen=True)
class ScorerInfo:
    """What a scorer version was trained on; stored next to the model file."""

    version: str
    feature_names: tuple[str, ...]
    train_seeds: tuple[int, ...]
    train_before_day: int
    rows: int
    positives: int
    #: For a retrained version: the run seed and the day it was retrained on.
    retrained: tuple[int, int] | None = None
    base_version: str | None = None


@dataclass
class RiskScorer:
    """A trained scorer version: the booster and what it was trained on."""

    booster: lgb.Booster
    info: ScorerInfo
    rows: tuple[LabelledRow, ...] = field(default=(), repr=False)

    def predict(self, matrix: Sequence[Sequence[float]]) -> list[float]:
        if not matrix:
            return []
        values = self.booster.predict(np.asarray(matrix, dtype=float))
        return [float(v) for v in np.asarray(values)]

    def rank(self, features: Features) -> list[RankedHull]:
        """Every hull in ``features``, riskiest first; ties broken by IMO."""
        imos = sorted(features)
        scores = self.predict([vector(features[imo], self.info.feature_names) for imo in imos])
        ranked = [RankedHull(imo=imo, score=score) for imo, score in zip(imos, scores, strict=True)]
        return sorted(ranked, key=lambda hull: (-hull.score, hull.imo))

    def check_unseen(self, seed: int) -> None:
        """Raise :class:`SplitViolation` if this version learnt from run ``seed`` before scoring it.

        A retrained version has seen its own run's earlier days; that is the
        drift condition and is allowed for that run only.
        """
        if self.info.retrained is not None and self.info.retrained[0] == seed:
            return
        if seed in self.info.train_seeds:
            raise SplitViolation(
                f"scorer {self.info.version} was trained on seed {seed} and cannot score it"
            )

    def save(self, path: str | Path) -> None:
        """Write the model to ``path``, its :class:`ScorerInfo` (``.json``) and its rows.

        The training rows (``.rows.json``) are what :func:`retrain_scorer`
        starts from.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.booster.model_to_string())
        path.with_suffix(".json").write_text(json.dumps(asdict(self.info), indent=2) + "\n")
        path.with_suffix(".rows.json").write_text(
            json.dumps([{**asdict(row), "features": dict(row.features)} for row in self.rows])
        )

    @classmethod
    def load(cls, path: str | Path) -> RiskScorer:
        path = Path(path)
        booster = lgb.Booster(model_str=path.read_text())
        raw = json.loads(path.with_suffix(".json").read_text())
        raw["feature_names"] = tuple(raw["feature_names"])
        raw["train_seeds"] = tuple(raw["train_seeds"])
        if raw.get("retrained") is not None:
            raw["retrained"] = tuple(raw["retrained"])
        rows_file = path.with_suffix(".rows.json")
        rows = (
            tuple(LabelledRow(**row) for row in json.loads(rows_file.read_text()))
            if rows_file.exists()
            else ()
        )
        return cls(booster=booster, info=ScorerInfo(**raw), rows=rows)


def _fit(
    rows: Sequence[LabelledRow], feature_names: Sequence[str]
) -> tuple[lgb.Booster, str]:
    labels = [row.label for row in rows]
    if not any(labels) or all(labels):
        raise ValueError("training needs at least one positive and one negative label")
    matrix = np.asarray([vector(row.features, feature_names) for row in rows], dtype=float)
    dataset = lgb.Dataset(
        matrix, label=np.asarray(labels, dtype=float), feature_name=list(feature_names)
    )
    booster = lgb.train(PARAMS, dataset, num_boost_round=ROUNDS)
    version = hashlib.sha256(booster.model_to_string().encode()).hexdigest()[:12]
    return booster, version


def _ordered(rows: Iterable[LabelledRow]) -> list[LabelledRow]:
    # Training order must not depend on how the rows were collected.
    return sorted(rows, key=lambda r: (r.seed, r.day, r.imo, r.source, r.label))


def train_scorer(
    rows: Iterable[LabelledRow],
    split: TrainingSplit,
    feature_names: Sequence[str] = MODEL_FEATURES,
) -> RiskScorer:
    """Train a scorer on ``rows``, which must all satisfy ``split`` as training rows."""
    rows = _ordered(rows)
    check_rows(rows, split, "train")
    booster, version = _fit(rows, feature_names)
    info = ScorerInfo(
        version=version,
        feature_names=tuple(feature_names),
        train_seeds=tuple(sorted({row.seed for row in rows})),
        train_before_day=split.train_before_day,
        rows=len(rows),
        positives=sum(row.label for row in rows),
    )
    return RiskScorer(booster=booster, info=info, rows=tuple(rows))


def train_frozen_scorer(
    rows: Iterable[LabelledRow],
    days: int,
    feature_names: Sequence[str] = MODEL_FEATURES,
) -> RiskScorer:
    """The scorer for the evaluation seeds: every development seed, days before ``days``."""
    return train_scorer(rows, TrainingSplit(frozenset(DEV_SEEDS), days), feature_names)


def retrain_scorer(
    base: RiskScorer, own_rows: Iterable[LabelledRow], seed: int, day: int = RETRAIN_DAY
) -> RiskScorer:
    """The drift condition: retrain on ``base``'s rows plus run ``seed``'s earlier own labels.

    The run's own labels are its inspection outcomes of the days before
    ``day`` (selective labels), never
    the hidden truth. Raises :class:`SplitViolation` if a row is from another
    run or from ``day`` or later, and ``ValueError`` if ``base`` has no
    training rows (a model loaded without its ``.rows.json``), since the run's
    own few hundred labels alone would make a different, weaker scorer.
    """
    if not base.rows:
        raise ValueError(
            f"scorer {base.info.version} has no training rows to retrain from; "
            "keep the .rows.json written next to the model file"
        )
    own = _ordered(own_rows)
    for row in own:
        if row.seed != seed:
            raise SplitViolation(f"retraining row of seed {row.seed} is not from run {seed}")
        if row.day >= day:
            raise SplitViolation(f"retraining row of day {row.day} is not before day {day}")
    rows = _ordered([*base.rows, *own])
    booster, version = _fit(rows, base.info.feature_names)
    info = ScorerInfo(
        version=version,
        feature_names=base.info.feature_names,
        train_seeds=base.info.train_seeds,
        train_before_day=base.info.train_before_day,
        rows=len(rows),
        positives=sum(row.label for row in rows),
        retrained=(seed, day),
        base_version=base.info.version,
    )
    return RiskScorer(booster=booster, info=info, rows=tuple(rows))


def auc(scores: Sequence[float], labels: Sequence[int]) -> float:
    """Area under the ROC curve (Mann-Whitney U), ties counted as half.

    ``nan`` when one class is absent.
    """
    if len(scores) != len(labels):
        raise ValueError("scores and labels differ in length")
    positives = sum(1 for label in labels if label)
    negatives = len(labels) - positives
    if positives == 0 or negatives == 0:
        return math.nan
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    rank_sum = 0.0
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        mean_rank = (i + j) / 2 + 1
        rank_sum += sum(mean_rank for k in range(i, j + 1) if labels[order[k]])
        i = j + 1
    return (rank_sum - positives * (positives + 1) / 2) / (positives * negatives)
