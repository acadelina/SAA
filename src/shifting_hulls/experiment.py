"""In-process runs for the analysis scripts: one method on one seed, and a development scorer.

Both are what ``scripts/analysis/measure_scorer.py`` and
``scripts/analysis/run_experiment.py`` share, kept here so that no script
imports another:

* :func:`run_system` runs one method on one seed through
  ``simulator_loop.run_streams`` into a label-blind
  :class:`~shifting_hulls.stream_system.StreamSystem`, no Redis or PostgreSQL;
* :func:`train_dev_scorer` trains a scorer the way ``measure_scorer.py``
  trains the frozen one: on the own inspection outcomes of churn-rule and
  random-picker runs of the given development seeds (selective labels, D28).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from shifting_hulls.scorer import LabelledRow, RiskScorer, train_frozen_scorer
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_loop import StreamRun, run_streams
from shifting_hulls.stream_system import StreamSystem

#: The label-collecting methods of the scorer's training runs.
LABEL_METHODS = ("churn_rule", "random")


def run_system(
    seed: int, config: SimulatorConfig, days: int, method: str, **kwargs: Any
) -> tuple[StreamSystem, StreamRun]:
    """Run ``method`` on ``seed`` for ``days`` days; ``kwargs`` go to :class:`StreamSystem`."""
    system = StreamSystem(
        method, seed, config.inspection_budget, config.clean_cooldown_days, **kwargs
    )
    run = run_streams(seed, config, days, system, system.decide)
    return system, run


def label_rows(seed: int, config: SimulatorConfig, days: int) -> list[LabelledRow]:
    """The own outcomes of the churn-rule and random-picker runs of ``seed``, as training rows."""
    rows: list[LabelledRow] = []
    for method in LABEL_METHODS:
        system, _ = run_system(seed, config, days, method)
        rows.extend(system.own_labels())
    return rows


def train_dev_scorer(seeds: Iterable[int], config: SimulatorConfig, days: int) -> RiskScorer:
    """A frozen scorer trained on ``seeds``' label runs of ``days`` days.

    ``seeds`` must be development seeds (``TrainingSplit`` refuses the
    evaluation seeds), and the scorer then refuses to run on any of them, so
    an agent run on a held-out development seed is checked in code.
    """
    rows = [row for seed in seeds for row in label_rows(seed, config, days)]
    return train_frozen_scorer(rows, days)
