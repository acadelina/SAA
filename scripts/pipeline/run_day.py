"""Turn one simulated day's data into a validated, logged plan.

Reads ``clean_ais`` (written by the ingestion consumer from the simulator's
AIS stream) and ``clean_results`` (the inspection outcomes), ranks hulls with
the churn-rule baseline or the risk scorer, and writes the top-K eligible
hulls as a plan row. The scorer (``--method scorer --model PATH``) ranks on the
feature service's features from the clean tables (``shifting_hulls.features``,
Section 4 of the Milestone 2 plan); the churn rule stays as the reference.
``--method stub_agent --model PATH`` plans through the agent's MCP tools
(``shifting_hulls.agent``) with the stub agent, which submits the scorer's
top-K; its reasons go to ``plan_items.reason`` and its tool calls to
``agent_tool_calls``.

Every plan goes through the plan validator (``shifting_hulls.plan_validator``),
on the path the agent's ``submit_inspection_plan`` uses. Eligibility
comes only from what the system has seen: a hull with a ``shadow`` outcome
has left the fleet, a hull with a ``clean`` outcome is on cooldown for
``clean_cooldown_days`` (``docs/specs/simulation_rules.md`` Section 1), and a
hull that sent no AIS in the 3 days before the decision is treated as
having left the fleet (``docs/decisions.md`` D12: matched clean turnover
retires hulls the system never inspected). An invalid plan is logged and
replaced by the method's own ranking's eligible top-K (the scorer's for
``scorer`` and ``stub_agent``). Sending the plan to the simulator and
publishing the results are the daily cycle's job, not this script's.

Usage:
    python -I scripts/pipeline/run_day.py --day 0 --budget 20
    python -I scripts/pipeline/run_day.py --day 3 --method scorer --model models/scorer-dev.txt
    python -I scripts/pipeline/run_day.py --day 3 --method stub_agent --model models/scorer-dev.txt

Reads DATABASE_URL from the environment (see .env.example), or pass
--database-url explicitly. ``--config`` takes the K and the cooldown from a
simulator YAML config; without it the defaults apply (K = 20, 7 days).

**Day convention.** A plan for day ``d`` is built from the fleet as it stood
at the end of day ``d - 1``: ``clean_ais`` rows are included only when
``ts < EPOCH + d`` (``history_cutoff``), and inspection results only for days
before ``d``. The day being planned is never in its own window, so the ranker
cannot see the day it is scored on. This is the convention in
``simulation_rules.md`` Section 1.2, where a replacement enters "before the
decision on day d + 1". With no history loaded, day 0 has nothing to rank,
which is why the simulator publishes the warm-start records before day 0
(``simulator_history``).
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

from shifting_hulls.agent import DEFAULT_TIMEOUT_SECONDS, Agent, run_agent_day, stub_agent
from shifting_hulls.agent_tools import load_day_view
from shifting_hulls.baselines import RankedHull, rank_by_churn
from shifting_hulls.features import load_features
from shifting_hulls.plan_validator import (
    PlanDecision,
    decide_plan,
    eligible_top_k,
    load_identities,
    load_ledger,
)
from shifting_hulls.plans import (
    CHURN_SCORE_LABEL,
    SCORER_SCORE_LABEL,
    ShortPlanError,
    plan_exists,
    plan_id_for,
    write_decision,
    write_tool_calls,
)
from shifting_hulls.scorer import RiskScorer
from shifting_hulls.simulator_ais import EPOCH
from shifting_hulls.simulator_config import load_config

METHOD = "churn_rule"
SCORER_METHOD = "scorer"
STUB_AGENT_METHOD = "stub_agent"

#: Ranks every known hull for a day, best first, from the database only.
Ranker = Callable[[psycopg.Connection, int, datetime], list[RankedHull]]


def history_cutoff(day: int) -> datetime:
    """Return the exclusive upper bound on timestamps a plan for ``day`` may use.

    That bound is the start of the day being planned, so the window covers
    everything before it, which is day ``d - 1`` and earlier.
    """
    if day < 0:
        raise ValueError(f"day must be zero or greater, got {day}")
    return EPOCH + timedelta(days=day)


@dataclass(frozen=True)
class DayPlan:
    """What ``plan_day`` did: the executed plan id, the decision and the ranking."""

    plan_id: str
    decision: PlanDecision
    ranked: list[RankedHull]
    eligible: int


def churn_ranker(conn: psycopg.Connection, day: int, before: datetime) -> list[RankedHull]:
    """The churn rule: distinct MMSIs in ``clean_ais`` before the day."""
    return rank_by_churn(conn, before)


def scorer_ranker(scorer: RiskScorer) -> Ranker:
    """The risk scorer over the feature service's features for the day."""

    def rank(conn: psycopg.Connection, day: int, before: datetime) -> list[RankedHull]:
        return scorer.rank(load_features(conn, day))

    return rank


def plan_day(
    conn: psycopg.Connection,
    day: int,
    budget: int,
    clean_cooldown_days: int,
    *,
    method: str = METHOD,
    rank: Ranker = churn_ranker,
    score_label: str = CHURN_SCORE_LABEL,
) -> DayPlan:
    """Rank, validate and store ``method``'s plan for ``day`` (the churn rule by default).

    The plan is the top-K eligible hulls of ``rank``'s ranking, which is also
    the fallback. Raises ``ShortPlanError`` after logging, when fewer than
    ``budget`` eligible hulls are known and no plan can be executed.
    """
    before = history_cutoff(day)
    identities = load_identities(conn, before)
    ledger = load_ledger(conn, day, clean_cooldown_days, before=before, identities=identities)
    ranked = rank(conn, day, before)
    ranked_imos = [hull.imo for hull in ranked]

    proposed = eligible_top_k(day, ranked_imos, budget=budget, ledger=ledger)
    decision = decide_plan(
        day, proposed, ranked_imos, budget=budget, ledger=ledger, identities=identities
    )
    plan_id = write_decision(
        conn,
        decision,
        method=method,
        fallback_method=method,
        budget=budget,
        scores={hull.imo: hull.score for hull in ranked},
        score_label=score_label,
    )
    eligible = sum(1 for imo in ranked_imos if ledger.is_eligible(imo, day))
    return DayPlan(plan_id=plan_id, decision=decision, ranked=ranked, eligible=eligible)


def plan_agent_day(
    conn: psycopg.Connection,
    day: int,
    budget: int,
    clean_cooldown_days: int,
    scorer: RiskScorer,
    *,
    method: str = STUB_AGENT_METHOD,
    agent: Agent = stub_agent,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> DayPlan:
    """Let ``agent`` plan ``day`` through the MCP tools, then store the plan and its tool calls.

    The tools read the day's view from the clean tables, ranked by ``scorer``,
    which is also the fallback. The agent's reasons become the items'
    reasons and its error, if any, goes to the plan's ``detail`` as
    ``agent_error``. The tool calls are stored only with a freshly inserted
    plan: rerunning a stored day writes nothing new (or raises
    ``PlanConflict`` if the plan differs). Raises ``ShortPlanError`` after
    logging, as :func:`plan_day`.
    """
    view = load_day_view(conn, day, budget, scorer.rank, clean_cooldown_days=clean_cooldown_days)
    result = run_agent_day(view, agent, timeout_seconds=timeout_seconds)
    short: ShortPlanError | None = None
    with conn.transaction():
        fresh = not plan_exists(conn, plan_id_for(day, method))
        try:
            plan_id = write_decision(
                conn,
                result.decision,
                method=method,
                fallback_method=method,
                budget=budget,
                scores={hull.imo: hull.score for hull in view.ranking},
                score_label=SCORER_SCORE_LABEL,
                reasons=result.reasons,
                detail=None if result.error is None else {"agent_error": result.error},
            )
        except ShortPlanError as error:
            short, plan_id = error, error.plan_id
        if fresh:
            write_tool_calls(conn, day, method, plan_id, result.tool_calls)
    if short is not None:
        raise short
    return DayPlan(
        plan_id=plan_id,
        decision=result.decision,
        ranked=list(view.ranking),
        eligible=len(view.eligible),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--day",
        type=int,
        required=True,
        help="simulated day to plan for; the plan uses data from before this day",
    )
    parser.add_argument(
        "--budget", type=int, default=None, help="K, hulls per plan (default: from the config)"
    )
    parser.add_argument("--config", default=None, help="path to a simulator YAML config")
    parser.add_argument(
        "--method", choices=(METHOD, SCORER_METHOD, STUB_AGENT_METHOD), default=METHOD
    )
    parser.add_argument(
        "--model", default=None, help="scorer model file (--method scorer or stub_agent)"
    )
    parser.add_argument(
        "--database-url", default=os.environ.get("DATABASE_URL"), help="PostgreSQL DSN"
    )
    args = parser.parse_args()
    if not args.database_url:
        raise SystemExit(
            "DATABASE_URL is not set (copy .env.example to .env, or pass --database-url)"
        )
    if args.method != METHOD and not args.model:
        raise SystemExit(
            f"--method {args.method} needs --model (see scripts/analysis/measure_scorer.py)"
        )
    config = load_config(args.config)
    budget = args.budget if args.budget is not None else config.inspection_budget
    scorer = RiskScorer.load(args.model) if args.method != METHOD else None

    with psycopg.connect(args.database_url, autocommit=True) as conn:
        try:
            if args.method == STUB_AGENT_METHOD:
                assert scorer is not None
                result = plan_agent_day(
                    conn, args.day, budget, config.clean_cooldown_days, scorer
                )
            elif args.method == SCORER_METHOD:
                assert scorer is not None
                result = plan_day(
                    conn,
                    args.day,
                    budget,
                    config.clean_cooldown_days,
                    method=SCORER_METHOD,
                    rank=scorer_ranker(scorer),
                    score_label=SCORER_SCORE_LABEL,
                )
            else:
                result = plan_day(conn, args.day, budget, config.clean_cooldown_days)
        except ShortPlanError as error:
            print(f"{error}; the rejected plan was:")
            for reason in error.decision.reasons:
                print(f"  - {reason}")
            raise SystemExit(1) from error

    decision = result.decision
    print(
        f"day {args.day}: wrote plan {result.plan_id!r} with {len(decision.hulls)} hull(s) "
        f"(ranked {len(result.ranked)}, eligible {result.eligible})"
    )
    if decision.fell_back:
        print("the proposed plan was rejected and the fallback was used:")
        for reason in decision.reasons:
            print(f"  - {reason}")
    if not result.ranked:
        print(
            f"no clean_ais rows before {history_cutoff(args.day).isoformat()}: run the "
            "simulator with its warm-start history, or plan a later day"
        )


if __name__ == "__main__":
    main()
