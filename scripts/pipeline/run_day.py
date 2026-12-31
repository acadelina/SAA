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
``agent_tool_calls``. ``--method agent --model PATH`` does the same with the
LLM agent and the LLM resolver (``shifting_hulls.llm_agent``) on the LLM set
by ``VLLM_BASE_URL`` and ``VLLM_MODEL``; the model and prompt versions go to
``plans.detail``. If the agent submits no valid plan (the model server is
down, it runs out of tool calls, or its plan is invalid), the scorer's top-K
is executed and the cause logged.

Every plan goes through the plan validator (``shifting_hulls.plan_validator``),
on the path the agent's ``submit_inspection_plan`` uses. Eligibility
comes only from what the system has seen: a hull with a ``shadow`` outcome
has left the fleet, a hull with a ``clean`` outcome is on cooldown for
``clean_cooldown_days`` (``docs/specs/simulation_rules.md`` Section 1), and a
hull that sent no AIS in the 3 days before the decision is treated as
having left the fleet (matched clean turnover
retires hulls the system never inspected). An invalid plan is logged and
replaced by the method's own ranking's eligible top-K (the scorer's for
``scorer`` and ``stub_agent``). Sending the plan to the simulator and
publishing the results are the daily cycle's job, not this script's.

Usage:
    python -I scripts/pipeline/run_day.py --day 0 --budget 20
    python -I scripts/pipeline/run_day.py --day 3 --method scorer --model models/scorer-dev.txt
    python -I scripts/pipeline/run_day.py --day 3 --method stub_agent --model models/scorer-dev.txt
    python -I scripts/pipeline/run_day.py --day 3 --method agent --model models/scorer-dev.txt

Reads DATABASE_URL (and for ``--method agent`` the VLLM_* settings) from the
environment (see .env.example), or pass --database-url explicitly.
``--config`` takes the K and the cooldown from a simulator YAML config;
without it the defaults apply (K = 20, 7 days).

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
import logging
import os
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

import psycopg

from shifting_hulls.agent import (
    DEFAULT_TIMEOUT_SECONDS,
    STUB_AGENT,
    AgentSetup,
    run_agent_day,
    setup_for_day,
)
from shifting_hulls.agent_tools import Rank, load_day_view
from shifting_hulls.baselines import RankedHull
from shifting_hulls.llm import LLMSettings
from shifting_hulls.llm_agent import llm_agent_setup
from shifting_hulls.model_store import open_scorer
from shifting_hulls.plan_validator import PlanDecision, eligible_top_k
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
from shifting_hulls.stream_system import rank_by_churn_features

METHOD = "churn_rule"
SCORER_METHOD = "scorer"
STUB_AGENT_METHOD = "stub_agent"
AGENT_METHOD = "agent"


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


def plan_day(
    conn: psycopg.Connection,
    day: int,
    budget: int,
    clean_cooldown_days: int,
    *,
    method: str = METHOD,
    rank: Rank = rank_by_churn_features,
    score_label: str = CHURN_SCORE_LABEL,
) -> DayPlan:
    """Rank, validate and store ``method``'s plan for ``day`` (the churn rule by default).

    The plan is the top-K eligible hulls of ``rank``'s ranking, which is also
    the fallback. Raises ``ShortPlanError`` after logging, when fewer than
    ``budget`` eligible hulls are known and no plan can be executed.
    """
    view = load_day_view(conn, day, budget, rank, clean_cooldown_days=clean_cooldown_days)
    decision = view.decide(
        eligible_top_k(day, view.ranked_imos, budget=budget, ledger=view.ledger)
    )
    plan_id = write_decision(
        conn,
        decision,
        method=method,
        fallback_method=method,
        budget=budget,
        scores={hull.imo: hull.score for hull in view.ranking},
        score_label=score_label,
    )
    return DayPlan(
        plan_id=plan_id,
        decision=decision,
        ranked=list(view.ranking),
        eligible=len(view.eligible),
    )


def plan_agent_day(
    conn: psycopg.Connection,
    day: int,
    budget: int,
    clean_cooldown_days: int,
    scorer: RiskScorer,
    *,
    method: str = STUB_AGENT_METHOD,
    setup: AgentSetup = STUB_AGENT,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    llm_down_from_day: int | None = None,
) -> DayPlan:
    """Let ``setup``'s agent plan ``day`` through the MCP tools, then store the plan and calls.

    The tools read the day's view from the clean tables, ranked by ``scorer``,
    which is also the fallback. The agent's reasons become the items'
    reasons. The plan's ``detail`` gets ``setup.plan_detail`` (the LLM agent's model
    and prompt versions) and the agent's error, if any, as ``agent_error``.
    The tool calls are stored only with a freshly inserted plan: rerunning a
    stored day writes nothing new (or raises ``PlanConflict`` if the plan
    differs). From ``llm_down_from_day`` on the agent fails as if the model
    server were down. Raises ``ShortPlanError`` after logging, as :func:`plan_day`.
    """
    view = load_day_view(conn, day, budget, scorer.rank, clean_cooldown_days=clean_cooldown_days)
    setup = setup_for_day(setup, day, llm_down_from_day)
    result = run_agent_day(view, setup.agent, setup.resolve, timeout_seconds=timeout_seconds)
    detail = dict(setup.plan_detail)
    if result.error is not None:
        detail["agent_error"] = result.error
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
                detail=detail,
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
        "--method",
        choices=(METHOD, SCORER_METHOD, STUB_AGENT_METHOD, AGENT_METHOD),
        default=METHOD,
    )
    parser.add_argument(
        "--model",
        default=None,
        help="scorer model file; default: the current version in the models table",
    )
    parser.add_argument(
        "--seed", type=int, default=0, help="sampling seed sent to the LLM (--method agent)"
    )
    parser.add_argument(
        "--agent-timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"seconds an agent may take before the day falls back "
        f"(default {DEFAULT_TIMEOUT_SECONDS:g})",
    )
    parser.add_argument(
        "--database-url", default=os.environ.get("DATABASE_URL"), help="PostgreSQL DSN"
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # The MCP SDK and the HTTP client log every request at INFO.
    for noisy in ("mcp", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if not args.database_url:
        raise SystemExit(
            "DATABASE_URL is not set (copy .env.example to .env, or pass --database-url)"
        )
    config = load_config(args.config)
    budget = args.budget if args.budget is not None else config.inspection_budget
    setup = STUB_AGENT
    if args.method == AGENT_METHOD:
        try:
            setup = llm_agent_setup(replace(LLMSettings.from_env(), sampling_seed=args.seed))
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc

    with psycopg.connect(args.database_url, autocommit=True) as conn:
        try:
            scorer = open_scorer(conn, args.model) if args.method != METHOD else None
        except LookupError as exc:
            raise SystemExit(str(exc)) from exc
        try:
            if args.method in (STUB_AGENT_METHOD, AGENT_METHOD):
                assert scorer is not None
                result = plan_agent_day(
                    conn,
                    args.day,
                    budget,
                    config.clean_cooldown_days,
                    scorer,
                    method=args.method,
                    setup=setup,
                    timeout_seconds=args.agent_timeout,
                )
            elif args.method == SCORER_METHOD:
                assert scorer is not None
                result = plan_day(
                    conn,
                    args.day,
                    budget,
                    config.clean_cooldown_days,
                    method=SCORER_METHOD,
                    rank=scorer.rank,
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
