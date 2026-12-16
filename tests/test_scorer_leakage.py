"""The hidden truth cannot reach the scorer's training path (issue #15).

The training path is: published records -> feature service -> labelled rows
(the system's own outcomes joined with its features) -> ``train_scorer``.
Three checks, each of which fails if ``is_shadow`` or anything derived from
it can get in:

* **Static.** The modules of the path, and every project module they import,
  import no simulator module but the public config, and never name the
  hidden truth (``is_shadow``, ``day_counts``, ``shadow_imos``...). Every SQL
  statement they hold reads the ``clean_*`` tables only.
* **Poisoned run.** After a run, reading ``Hull.is_shadow`` or the world's
  hidden counts raises; the features and the model are then rebuilt from
  the recorded stream with the true label written into every payload, and
  come out identical, bit for bit.
* **Database.** ``tests/test_integration.py`` trains under a PostgreSQL role
  that can read the ``clean_*`` tables and nothing else.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import logging
import re
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from shifting_hulls import features as features_module
from shifting_hulls import scorer as scorer_module
from shifting_hulls import simulator_fleet, simulator_world
from shifting_hulls.features import FEATURE_NAMES, StreamFeatureStore
from shifting_hulls.scorer import TrainingSplit, labelled_rows, train_scorer
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_loop import RecordingPublisher, run_streams
from shifting_hulls.stream_system import StreamSystem

#: The modules of the training and scoring path.
PATH_MODULES = (
    "shifting_hulls.features",
    "shifting_hulls.scorer",
    "shifting_hulls.stream_system",
)
#: The only simulator module the path may import: seed lists and public rules.
ALLOWED_SIMULATOR_MODULES = {"shifting_hulls.simulator_config"}
#: Names of the hidden truth and of what holds it.
HIDDEN = {
    "is_shadow",
    "day_counts",
    "shadow_imos",
    "DayCounts",
    "SimulatedWorld",
    "Fleet",
    "Hull",
}
CLEAN_TABLES = {"clean_ais", "clean_compliance", "clean_results"}

SMALL = SimulatorConfig(
    n_hulls=200, shadow_fraction=0.1, inspection_budget=5, messages_per_hull_per_day=2
)
DAYS = 8


@pytest.fixture(autouse=True)
def _quiet() -> Iterator[None]:
    logging.disable(logging.WARNING)
    yield
    logging.disable(logging.NOTSET)


def _source(module: str) -> Path:
    spec = importlib.util.find_spec(module)
    assert spec is not None and spec.origin is not None
    return Path(spec.origin)


def _project_imports(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return {name for name in found if name.startswith("shifting_hulls")}


def _reachable(modules: tuple[str, ...]) -> set[str]:
    seen: set[str] = set()
    todo = list(modules)
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        seen.add(module)
        if module in ALLOWED_SIMULATOR_MODULES:
            continue
        todo.extend(_project_imports(ast.parse(_source(module).read_text(encoding="utf-8"))))
    return seen


def test_the_path_imports_no_simulator_module_even_indirectly() -> None:
    reachable = _reachable(PATH_MODULES)
    simulator = {m for m in reachable if m.split(".")[-1].startswith("simulator")}
    assert simulator <= ALLOWED_SIMULATOR_MODULES, simulator - ALLOWED_SIMULATOR_MODULES


def test_the_path_never_names_the_hidden_truth() -> None:
    for module in PATH_MODULES:
        tree = ast.parse(_source(module).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Name):
                names.append(node.id)
            elif isinstance(node, ast.Attribute):
                names.append(node.attr)
            elif isinstance(node, ast.arg):
                names.append(node.arg)
            elif isinstance(node, ast.keyword) and node.arg:
                names.append(node.arg)
            elif isinstance(node, ast.alias):
                names.append(node.asname or node.name.split(".")[-1])
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                names.extend(re.findall(r"\w+", node.value))
            assert not HIDDEN & set(names), (module, HIDDEN & set(names), node.lineno)


def test_every_training_query_reads_only_the_clean_tables() -> None:
    statements = [
        value
        for module in (features_module, scorer_module)
        for value in vars(module).values()
        if isinstance(value, str) and re.search(r"\bSELECT\b", value)
    ]
    assert len(statements) >= 3
    for sql in statements:
        # ``extract(epoch FROM ts ...)`` is not a table.
        tables = set(re.findall(r"\b(?:FROM|JOIN)\s+(\w+)", re.sub(r"extract\([^)]*\)", "", sql)))
        assert tables and tables <= CLEAN_TABLES, sql


class _Tee:
    def __init__(self, *targets: object) -> None:
        self.targets = targets

    def xadd(self, name: str, fields: Mapping[str, str]) -> object:
        for target in self.targets:
            target.xadd(name, fields)  # type: ignore[attr-defined]
        return None


def _model_and_features(
    entries: list[tuple[str, dict[str, str]]], seed: int
) -> tuple[str, str]:
    """Rebuild every day's features and train a scorer from recorded entries only."""
    store = StreamFeatureStore()
    for name, fields in entries:
        store.xadd(name, fields)
    by_day = {day: store.features(day) for day in range(DAYS)}
    rows = labelled_rows(seed, store.own_results(DAYS), by_day)
    model = train_scorer(rows, TrainingSplit(frozenset({seed}), DAYS))
    return model.info.version, json.dumps(by_day, sort_keys=True)


def _poison(monkeypatch: pytest.MonkeyPatch) -> None:
    def hidden(*_args: object) -> None:
        raise AssertionError("the training path read the hidden truth")

    # A data descriptor on the class wins over the instance attribute, so
    # every read of a hull's label from here on raises.
    monkeypatch.setattr(simulator_fleet.Hull, "is_shadow", property(hidden), raising=False)
    monkeypatch.setattr(simulator_world.SimulatedWorld, "day_counts", property(hidden))
    monkeypatch.setattr(simulator_world.SimulatedWorld, "shadow_imos", hidden)


def test_features_and_model_ignore_the_truth_written_into_the_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = 1001
    recording = RecordingPublisher()
    system = StreamSystem("churn_rule", seed, SMALL.inspection_budget, SMALL.clean_cooldown_days)
    run = run_streams(seed, SMALL, DAYS, _Tee(recording, system), system.decide)
    truth = run.shadow_imos
    assert any(r.outcome == "shadow" for r in run.results)

    clean_version, clean_features = _model_and_features(recording.entries, seed)

    _poison(monkeypatch)
    poisoned: list[tuple[str, dict[str, str]]] = []
    for name, fields in recording.entries:
        message = json.loads(fields["data"])
        message["is_shadow"] = message.get("imo") in truth
        poisoned.append((name, {"data": json.dumps(message)}))

    assert _model_and_features(poisoned, seed) == (clean_version, clean_features)
    # The features the running system decided on are the rebuilt ones.
    rebuilt = json.loads(clean_features)
    for day, decided in system.features_by_day.items():
        for imo, values in decided.items():
            assert json.dumps(values, sort_keys=True) == json.dumps(
                rebuilt[str(day)][imo], sort_keys=True
            )
    assert set(FEATURE_NAMES) == set(next(iter(rebuilt["0"].values())))
