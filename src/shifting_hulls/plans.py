"""Writes daily inspection plans, and the validator's decisions, to PostgreSQL.

A plan is a method name, a day and a budget, plus its ranked items. Every
plan goes through the plan validator (``shifting_hulls.plan_validator``)
first, and ``write_decision`` stores what it decided: the accepted plan, or
the rejected plan together with the fallback that replaced it
(``docs/specs/simulation_rules.md`` 1.3: both are logged). An agent's
tool calls for the day go to ``agent_tool_calls`` (``write_tool_calls``),
written only together with a freshly inserted plan (``plan_exists``), so a
rerun never mixes two runs' logs.
Submitting the plan back to the simulator is the daily cycle's job, not this
module's.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from shifting_hulls.agent_tools import ToolCall
from shifting_hulls.baselines import RankedHull
from shifting_hulls.plan_validator import PlanDecision

ACCEPTED = "accepted"
REJECTED = "rejected"
FALLBACK = "fallback"
#: A fallback that could not be filled to K: logged, never executed.
SHORT = "short"

#: What a plan item's score is, written after it as the item's reason.
CHURN_SCORE_LABEL = "distinct MMSIs observed"
SCORER_SCORE_LABEL = "risk score"


class ShortPlanError(RuntimeError):
    """Raised when fewer than K eligible hulls are known, so no plan can run.

    The rejected plan and the short fallback are stored before this is
    raised, so the log is complete; ``plan_id`` is the short fallback's id.
    """

    def __init__(self, decision: PlanDecision, budget: int, plan_id: str) -> None:
        self.decision = decision
        self.budget = budget
        self.plan_id = plan_id
        super().__init__(
            f"day {decision.day}: only {len(decision.hulls)} eligible hulls are known, "
            f"fewer than K = {budget}, so no plan can be executed (logged as {plan_id})"
        )


class PlanConflict(RuntimeError):
    """Raised when a rerun would store a different plan under an existing id."""

    def __init__(self, plan_id: str, stored: object, new: object) -> None:
        self.plan_id = plan_id
        super().__init__(
            f"plan {plan_id} is already stored with different content "
            f"(stored {stored!r}, new {new!r}); the inputs changed since it was "
            "written, so it is not overwritten"
        )


def _check_rerun(
    conn: psycopg.Connection,
    plan_id: str,
    row: tuple[int, str, int, str, Mapping[str, Any] | None],
    top: Sequence[RankedHull],
) -> None:
    day, method, budget, status, detail = row
    stored_row = conn.execute(
        "SELECT day, method, budget, status, detail FROM plans WHERE plan_id = %s",
        (plan_id,),
    ).fetchone()
    new_row = (day, method, budget, status, None if detail is None else dict(detail))
    if stored_row is None or tuple(stored_row) != new_row:
        raise PlanConflict(plan_id, stored_row, new_row)
    stored_items = [
        tuple(item)
        for item in conn.execute(
            "SELECT rank, imo, score FROM plan_items WHERE plan_id = %s ORDER BY rank",
            (plan_id,),
        ).fetchall()
    ]
    new_items = [(rank, hull.imo, hull.score) for rank, hull in enumerate(top, start=1)]
    if stored_items != new_items:
        raise PlanConflict(plan_id, stored_items, new_items)


def plan_id_for(day: int, method: str) -> str:
    """The plan id for ``method`` on ``day``; the same inputs give the same id."""
    return f"p-{day:04d}-{method}"


def plan_exists(conn: psycopg.Connection, plan_id: str) -> bool:
    """Whether a plan is already stored under ``plan_id``."""
    row = conn.execute("SELECT 1 FROM plans WHERE plan_id = %s", (plan_id,)).fetchone()
    return row is not None


def write_plan(
    conn: psycopg.Connection,
    day: int,
    method: str,
    budget: int,
    ranked: Sequence[RankedHull],
    *,
    status: str = ACCEPTED,
    detail: Mapping[str, Any] | None = None,
    plan_id: str | None = None,
    score_label: str = CHURN_SCORE_LABEL,
    reasons: Mapping[str, str] | None = None,
) -> str:
    """Write the top ``budget`` hulls from ``ranked`` as a plan. Returns the plan id.

    ``plan_id`` defaults to one derived from ``day`` and ``method``, so
    rerunning the same day and method never creates a second, competing
    plan. A rerun that would store exactly the same plan is a no-op. A rerun
    whose plan differs, because the inputs changed since the first run, raises
    :class:`PlanConflict` and changes nothing: a stored plan may already have
    been executed, so it is never overwritten silently. ``status`` and
    ``detail`` record what the validator made of the plan (see
    ``sql/001_init.sql``). Each item's reason is its entry in ``reasons``
    (an agent's), or else its score followed by ``score_label``, which says
    what the score is.
    """
    plan_id = plan_id or plan_id_for(day, method)
    top = ranked[:budget]
    with conn.transaction():
        inserted = conn.execute(
            "INSERT INTO plans (plan_id, day, method, budget, status, detail) "
            "VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (plan_id) DO NOTHING RETURNING plan_id",
            (
                plan_id,
                day,
                method,
                budget,
                status,
                None if detail is None else Jsonb(dict(detail)),
            ),
        ).fetchone()
        if inserted is None:
            _check_rerun(conn, plan_id, (day, method, budget, status, detail), top)
            return plan_id
        for rank, hull in enumerate(top, start=1):
            conn.execute(
                "INSERT INTO plan_items (plan_id, rank, imo, score, reason) "
                "VALUES (%s, %s, %s, %s, %s)",
                (
                    plan_id,
                    rank,
                    hull.imo,
                    hull.score,
                    (reasons or {}).get(hull.imo) or f"{hull.score:g} {score_label}",
                ),
            )
    return plan_id


def write_decision(
    conn: psycopg.Connection,
    decision: PlanDecision,
    *,
    method: str,
    fallback_method: str,
    budget: int,
    scores: Mapping[str, float],
    score_label: str = CHURN_SCORE_LABEL,
    reasons: Mapping[str, str] | None = None,
    detail: Mapping[str, Any] | None = None,
) -> str:
    """Store a validator decision and return the id of the plan that is executed.

    An accepted plan is one row with status ``accepted``. A rejected plan is
    stored under ``method`` with status ``rejected``, no items, and its
    proposed items and the validator's reasons in ``detail``; the fallback is
    stored under its own plan id with status ``fallback`` and the id of the
    plan it replaces. A fallback with fewer than ``budget`` hulls is stored
    with status ``short`` instead and :class:`ShortPlanError` is raised: the
    simulator only inspects exactly K hulls, so there is no executed plan
    that day. ``scores`` gives each hull's score under the ranking the items
    came from, and ``score_label`` says what that score is. ``reasons`` are an
    agent's reasons by IMO, written for an accepted plan's items. ``detail``
    (an agent's error, the LLM agent's model and prompt versions) is added to
    the ``detail`` of the plan stored under ``method``, the accepted or the
    rejected one.
    """
    items = [RankedHull(imo=imo, score=scores.get(imo, 0.0)) for imo in decision.hulls]
    if not decision.fell_back:
        return write_plan(
            conn,
            decision.day,
            method,
            budget,
            items,
            detail=detail or None,
            score_label=score_label,
            reasons=reasons,
        )

    short = len(decision.hulls) < budget
    with conn.transaction():
        rejected_id = write_plan(
            conn,
            decision.day,
            method,
            budget,
            [],
            status=REJECTED,
            detail={
                "proposed": list(decision.proposed),
                "reasons": list(decision.reasons),
                **(detail or {}),
            },
        )
        fallback_id = write_plan(
            conn,
            decision.day,
            fallback_method,
            budget,
            items,
            status=SHORT if short else FALLBACK,
            detail={"replaces": rejected_id},
            plan_id=f"{rejected_id}-fallback",
            score_label=score_label,
        )
    if short:
        raise ShortPlanError(decision, budget, fallback_id)
    return fallback_id


def write_tool_calls(
    conn: psycopg.Connection, day: int, method: str, plan_id: str, calls: Iterable[ToolCall]
) -> None:
    """Store an agent's tool calls for ``day``, with each call's JSON output.

    Called once, with the day's freshly inserted plan: a second call for the
    same day and method fails on the primary key instead of mixing two runs.
    """
    with conn.transaction(), conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO agent_tool_calls "
            "(day, method, seq, plan_id, tool, arguments, result, ok, error, latency_ms) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    day,
                    method,
                    call.seq,
                    plan_id,
                    call.tool,
                    Jsonb(call.arguments),
                    None if call.result is None else Jsonb(call.result),
                    call.ok,
                    call.error,
                    call.latency_ms,
                )
                for call in calls
            ],
        )
