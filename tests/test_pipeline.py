"""Unit tests for the thin-vertical-slice plan writer, without Postgres.

``rank_by_churn``'s correctness lives in its SQL (COUNT DISTINCT, GROUP BY,
the day-boundary comparison), so it is covered by the real-Postgres tests in
tests/test_integration.py instead of a hand-rolled fake cursor. This file
only covers write_plan's plain-Python logic: budget truncation, rank
numbering and the plan id.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import pytest

from shifting_hulls.baselines import RankedHull
from shifting_hulls.plans import write_plan
from shifting_hulls.simulator_ais import EPOCH

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "pipeline"))

import run_day  # noqa: E402


@dataclass
class FakeConnection:
    """Records every statement instead of talking to Postgres."""

    calls: list[tuple[str, tuple[object, ...]]] = field(default_factory=list)

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
        self.calls.append((sql, tuple(params)))

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield


def _ranked(n: int) -> list[RankedHull]:
    return [RankedHull(imo=f"930000{i}", score=float(n - i)) for i in range(n)]


def test_write_plan_truncates_to_the_budget() -> None:
    conn = FakeConnection()
    plan_id = write_plan(conn, day=3, method="churn_rule", budget=2, ranked=_ranked(5))

    assert plan_id == "p-0003-churn_rule"
    item_inserts = [c for c in conn.calls if c[0].startswith("INSERT INTO plan_items")]
    assert len(item_inserts) == 2


def test_write_plan_numbers_ranks_from_one_in_score_order() -> None:
    conn = FakeConnection()
    write_plan(conn, day=0, method="churn_rule", budget=3, ranked=_ranked(3))

    item_inserts = [c for c in conn.calls if c[0].startswith("INSERT INTO plan_items")]
    ranks = [params[1] for _, params in item_inserts]
    imos = [params[2] for _, params in item_inserts]
    assert ranks == [1, 2, 3]
    assert imos == ["9300000", "9300001", "9300002"]


def test_write_plan_handles_fewer_ranked_hulls_than_the_budget() -> None:
    conn = FakeConnection()
    write_plan(conn, day=0, method="churn_rule", budget=20, ranked=_ranked(2))

    item_inserts = [c for c in conn.calls if c[0].startswith("INSERT INTO plan_items")]
    assert len(item_inserts) == 2


def test_write_plan_id_depends_only_on_day_and_method() -> None:
    first = write_plan(FakeConnection(), day=7, method="churn_rule", budget=1, ranked=_ranked(1))
    second = write_plan(FakeConnection(), day=7, method="churn_rule", budget=20, ranked=_ranked(9))
    assert first == second


def test_a_plan_uses_everything_before_its_own_day() -> None:
    day = 4
    cutoff = run_day.history_cutoff(day)

    assert EPOCH + timedelta(days=day - 1, hours=23, minutes=59) < cutoff
    assert run_day.history_cutoff(0) == EPOCH


def test_a_plan_never_sees_the_day_it_is_scored_on() -> None:
    day = 4
    cutoff = run_day.history_cutoff(day)

    start_of_the_day = EPOCH + timedelta(days=day)
    later_that_day = EPOCH + timedelta(days=day, hours=12)

    assert not (start_of_the_day < cutoff)
    assert not (later_that_day < cutoff)


def test_the_cutoff_rejects_a_negative_day() -> None:
    with pytest.raises(ValueError):
        run_day.history_cutoff(-1)
