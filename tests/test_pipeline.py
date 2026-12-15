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
from shifting_hulls.plan_validator import PlanDecision
from shifting_hulls.plans import ShortPlanError, write_decision, write_plan
from shifting_hulls.simulator_ais import EPOCH

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "pipeline"))

import run_day  # noqa: E402


@dataclass
class FakeCursor:
    row: tuple[object, ...] | None

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


@dataclass
class FakeConnection:
    """Records every statement instead of talking to Postgres; every insert is new."""

    calls: list[tuple[str, tuple[object, ...]]] = field(default_factory=list)

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> FakeCursor:
        self.calls.append((sql, tuple(params)))
        return FakeCursor(tuple(params[:1]) if "RETURNING" in sql else None)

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


def _plan_rows(conn: FakeConnection) -> list[tuple[object, ...]]:
    return [params for sql, params in conn.calls if sql.startswith("INSERT INTO plans")]


def _item_rows(conn: FakeConnection) -> list[tuple[object, ...]]:
    return [params for sql, params in conn.calls if sql.startswith("INSERT INTO plan_items")]


def test_an_accepted_decision_is_one_accepted_plan() -> None:
    conn = FakeConnection()
    decision = PlanDecision(day=2, proposed=("9300001", "9300002"), hulls=("9300001", "9300002"))

    plan_id = write_decision(
        conn,
        decision,
        method="churn_rule",
        fallback_method="churn_rule",
        budget=2,
        scores={"9300001": 4.0, "9300002": 3.0},
    )

    assert plan_id == "p-0002-churn_rule"
    [row] = _plan_rows(conn)
    assert row[:5] == ("p-0002-churn_rule", 2, "churn_rule", 2, "accepted")
    assert row[5] is None
    assert [(r[2], r[3]) for r in _item_rows(conn)] == [("9300001", 4.0), ("9300002", 3.0)]


def test_a_rejected_decision_logs_the_invalid_plan_and_the_fallback() -> None:
    conn = FakeConnection()
    decision = PlanDecision(
        day=5,
        proposed=("273000001", "273000002"),
        hulls=("9300003", "9300004"),
        reasons=("273000001 and 273000002 are two identities of the same hull 9300001",),
    )

    plan_id = write_decision(
        conn,
        decision,
        method="agent",
        fallback_method="churn_rule",
        budget=2,
        scores={"9300003": 5.0, "9300004": 2.0},
    )

    assert plan_id == "p-0005-agent-fallback"
    rejected, fallback = _plan_rows(conn)
    assert rejected[:5] == ("p-0005-agent", 5, "agent", 2, "rejected")
    assert rejected[5].obj == {
        "proposed": ["273000001", "273000002"],
        "reasons": list(decision.reasons),
    }
    assert fallback[:5] == ("p-0005-agent-fallback", 5, "churn_rule", 2, "fallback")
    assert fallback[5].obj == {"replaces": "p-0005-agent"}
    items = _item_rows(conn)
    assert {r[0] for r in items} == {"p-0005-agent-fallback"}
    assert [r[2] for r in items] == ["9300003", "9300004"]


def test_a_short_fallback_is_logged_but_never_stored_as_executed() -> None:
    conn = FakeConnection()
    decision = PlanDecision(
        day=5, proposed=("9300001",), hulls=("9300003",), reasons=("plan has 1 items",)
    )

    with pytest.raises(ShortPlanError, match="only 1 eligible hulls are known, fewer than K = 2"):
        write_decision(
            conn, decision, method="agent", fallback_method="churn_rule", budget=2, scores={}
        )

    statuses = [row[4] for row in _plan_rows(conn)]
    assert statuses == ["rejected", "short"]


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
