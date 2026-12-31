"""Run the closed loop for D days over all three streams, through Redis and PostgreSQL.

The simulator (``shifting_hulls.simulator_loop.run_streams``) publishes the
AIS, compliance and inspection-result streams to Redis. Before every
decision, an in-process ingestion consumer drains the streams into
PostgreSQL, and the day's plan is made from the database only, exactly as
``run_day.py`` makes it: from rows dated before the day, with eligibility from
stored results and AIS liveness (``agent_tools.load_day_view``), through
the plan validator, and logged in ``plans``. The plan then goes back to the
simulator, which inspects it and publishes the results. When fewer than K
eligible hulls are known, the validator logs a ``short`` plan and raises
``ShortPlanError``; the loop then inspects nothing that day and carries on. A
``PlanConflict`` (a stored plan with different content) cannot happen on the
empty database a run starts from, so it stops the run.

Methods: ``churn_rule`` (``run_day.plan_day``), ``random`` (the random
picker over the eligible hulls the system has seen, the floor of plan
Section 6) or ``scorer`` (the risk scorer saved by
``scripts/analysis/measure_scorer.py --save``, ranking on the feature service's
features from the clean tables). The scorer is frozen; with
``--retrain-day 15`` it is retrained on that day on its training rows plus the
run's own outcomes stored so far, the drift condition of plan Section 5. A
scorer refuses a seed it was trained on. ``stub_agent`` plans through the
agent's MCP tools with the stub agent (``run_day.plan_agent_day``), on the
scorer's ranking (``--model``); its reasons go to ``plan_items.reason`` and
every tool call to ``agent_tool_calls``. ``agent`` does the same with the LLM
agent and the LLM resolver (``shifting_hulls.llm_agent``) on the LLM set by
``VLLM_BASE_URL`` and ``VLLM_MODEL``, and records the model and prompt
versions in ``plans.detail``; a day it submits no valid plan (the model server
is down, too many tool calls, an invalid plan) executes the scorer's top-K.

The database and the Redis streams must start empty: the tables have no
column for the seed or the run, so two runs in one database would mix. Use
one database (or one Redis database index and one PostgreSQL database) per
seed; the script refuses to start otherwise.

Usage:
    python -I scripts/pipeline/run_loop.py --seed 1001 --days 30 --method churn_rule
    python -I scripts/pipeline/run_loop.py --seed 2001 --method scorer --model models/scorer-dev.txt
    python -I scripts/pipeline/run_loop.py --seed 2001 --method stub_agent \
        --model models/scorer-dev.txt
    python -I scripts/pipeline/run_loop.py --seed 2001 --method agent --model models/scorer-dev.txt

Reads DATABASE_URL and REDIS_URL from the environment, or pass
--database-url and --redis-url; ``--method agent`` also reads the VLLM_*
settings (see .env.example).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

import psycopg
import redis

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_day  # noqa: E402

from shifting_hulls.agent import DEFAULT_TIMEOUT_SECONDS, STUB_AGENT, AgentSetup  # noqa: E402
from shifting_hulls.agent_tools import load_day_view  # noqa: E402
from shifting_hulls.baselines import RankedHull, pick_random  # noqa: E402
from shifting_hulls.consumer import Consumer, RedisStreamSource  # noqa: E402
from shifting_hulls.llm import LLMSettings  # noqa: E402
from shifting_hulls.llm_agent import llm_agent_setup  # noqa: E402
from shifting_hulls.model_store import open_scorer  # noqa: E402
from shifting_hulls.plans import (  # noqa: E402
    SCORER_SCORE_LABEL,
    ShortPlanError,
    write_decision,
)
from shifting_hulls.schemas import STREAMS  # noqa: E402
from shifting_hulls.scorer import RiskScorer, load_labelled_rows, retrain_scorer  # noqa: E402
from shifting_hulls.simrng import derive_rng  # noqa: E402
from shifting_hulls.simulator import RedisStreamPublisher  # noqa: E402
from shifting_hulls.simulator_config import SimulatorConfig, load_config  # noqa: E402
from shifting_hulls.simulator_loop import Decide, Plan, StreamRun, run_streams  # noqa: E402
from shifting_hulls.stores import PostgresStore  # noqa: E402

logger = logging.getLogger("run_loop")

METHODS = ("churn_rule", "random", "scorer", "stub_agent", "agent")
#: The methods that plan through the agent's MCP tools.
AGENT_METHODS = ("stub_agent", "agent")
#: The methods that rank with the risk scorer, so need one (``--model`` or the model store).
SCORED_METHODS = ("scorer", *AGENT_METHODS)

_TABLES = (
    "clean_ais",
    "clean_compliance",
    "clean_results",
    "plans",
    "quarantine",
    "agent_tool_calls",
)

#: Seconds a stream read may wait for Redis. The consumer service's 5 s
#: default is there to notice a dead connection quickly; this loop is a batch
#: job, and a Redis that stalls for a few seconds (an fsync of its append-only
#: file on a freshly created Docker volume, for example) should slow it down,
#: not fail it. A timed-out XREADGROUP may already have moved entries to the
#: pending list, so retrying the read would lose them; waiting longer is safer.
READ_TIMEOUT_S = 60.0


def drain(source: RedisStreamSource, consumer: Consumer, count: int = 1000) -> int:
    """Consume every entry already in the streams; return how many were acknowledged."""
    total = 0
    while True:
        records = source.read(STREAMS, block_ms=1, count=count)
        if not records:
            return total
        total += consumer.handle_records(records)


def churn_rule_decider(conn: psycopg.Connection, config: SimulatorConfig) -> Decide:
    """The churn rule's plan for each day, as ``run_day.py`` makes it."""

    def decide(day: int) -> Plan | None:
        try:
            result = run_day.plan_day(
                conn, day, config.inspection_budget, config.clean_cooldown_days
            )
        except ShortPlanError as error:
            logger.warning("%s", error)
            return None
        return result.plan_id, result.decision.hulls

    return decide


def scorer_decider(
    conn: psycopg.Connection,
    config: SimulatorConfig,
    seed: int,
    scorer: RiskScorer,
    retrain_day: int | None = None,
) -> Decide:
    """The risk scorer's plan for each day, made from the database like the churn rule's."""
    scorer.check_unseen(seed)
    current = scorer

    def decide(day: int) -> Plan | None:
        nonlocal current
        if retrain_day is not None and day == retrain_day:
            own = load_labelled_rows(conn, seed, day)
            current = retrain_scorer(current, own, seed, day)
            logger.info("day %d: retrained the scorer as %s", day, current.info.version)
        try:
            result = run_day.plan_day(
                conn,
                day,
                config.inspection_budget,
                config.clean_cooldown_days,
                method=run_day.SCORER_METHOD,
                rank=current.rank,
                score_label=SCORER_SCORE_LABEL,
            )
        except ShortPlanError as error:
            logger.warning("%s", error)
            return None
        return result.plan_id, result.decision.hulls

    return decide


def agent_decider(
    conn: psycopg.Connection,
    config: SimulatorConfig,
    seed: int,
    scorer: RiskScorer,
    method: str = "stub_agent",
    setup: AgentSetup = STUB_AGENT,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    llm_down_from_day: int | None = None,
) -> Decide:
    """An agent's plan for each day, through the MCP tools, from the database."""
    scorer.check_unseen(seed)

    def decide(day: int) -> Plan | None:
        try:
            result = run_day.plan_agent_day(
                conn,
                day,
                config.inspection_budget,
                config.clean_cooldown_days,
                scorer,
                method=method,
                setup=setup,
                timeout_seconds=timeout_seconds,
                llm_down_from_day=llm_down_from_day,
            )
        except ShortPlanError as error:
            logger.warning("%s", error)
            return None
        return result.plan_id, result.decision.hulls

    return decide


def random_decider(conn: psycopg.Connection, config: SimulatorConfig, seed: int) -> Decide:
    """The random picker over the eligible hulls stored before the day."""
    rng = derive_rng(seed, "random-picker", 0)
    budget = config.inspection_budget

    def decide(day: int) -> Plan | None:
        view = load_day_view(
            conn,
            day,
            budget,
            lambda features: [RankedHull(imo, 0.0) for imo in sorted(features)],
            clean_cooldown_days=config.clean_cooldown_days,
        )
        decision = view.decide(pick_random(view.eligible, budget, rng))
        try:
            plan_id = write_decision(
                conn, decision, method="random", fallback_method="random", budget=budget, scores={}
            )
        except ShortPlanError as error:
            logger.warning("%s", error)
            return None
        return plan_id, decision.hulls

    return decide


def check_empty(conn: psycopg.Connection, client: redis.Redis) -> list[str]:
    """Say what is not empty; a run must start from an empty database and streams."""
    problems: list[str] = []
    for table in _TABLES:
        rows = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
        if rows is not None and rows[0]:
            problems.append(f"table {table} has {rows[0]} rows")
    for stream in STREAMS:
        length = int(client.xlen(stream))  # type: ignore[arg-type]
        if length:
            problems.append(f"stream {stream} has {length} entries")
    return problems


def run_loop(
    seed: int,
    config: SimulatorConfig,
    days: int,
    method: str,
    redis_url: str,
    database_url: str,
    group: str = "ingest",
    *,
    scorer: RiskScorer | None = None,
    retrain_day: int | None = None,
    agent: AgentSetup | None = None,
    agent_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    llm_down_from_day: int | None = None,
) -> StreamRun:
    """Run the loop and return what it published; raise if storage is not empty.

    ``agent`` is the ``agent`` method's setup (``llm_agent_setup``); the
    ``stub_agent`` method uses the stub. An agent day that takes longer than
    ``agent_timeout_seconds`` falls back to the scorer's top-K.
    """
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}, got {method!r}")
    if (method in SCORED_METHODS) != (scorer is not None):
        raise ValueError(f"a scorer is needed for the methods {SCORED_METHODS}, and only for them")
    if retrain_day is not None and method != "scorer":
        raise ValueError("only the scorer method can be retrained")
    if (method == "agent") != (agent is not None):
        raise ValueError("the agent method needs an agent setup, and only it takes one")
    client: redis.Redis = redis.Redis.from_url(redis_url, decode_responses=True)
    publisher = RedisStreamPublisher(redis_url)
    source = RedisStreamSource(
        redis_url, group=group, consumer=f"{group}-loop", socket_timeout=READ_TIMEOUT_S
    )
    try:
        with (
            psycopg.connect(database_url, autocommit=True) as conn,
            PostgresStore(database_url) as store,
        ):
            problems = check_empty(conn, client)
            if problems:
                raise RuntimeError(
                    "a run needs an empty database and empty streams: " + "; ".join(problems)
                )
            consumer = Consumer(source, store)
            if method in AGENT_METHODS:
                assert scorer is not None
                decide = agent_decider(
                    conn,
                    config,
                    seed,
                    scorer,
                    method,
                    agent or STUB_AGENT,
                    agent_timeout_seconds,
                    llm_down_from_day,
                )
            elif scorer is not None:
                decide = scorer_decider(conn, config, seed, scorer, retrain_day)
            elif method == "churn_rule":
                decide = churn_rule_decider(conn, config)
            else:
                decide = random_decider(conn, config, seed)

            # Queue lag: how long the day's backlog keeps the decision waiting.
            def sync() -> None:
                start = time.perf_counter()
                entries = drain(source, consumer)
                logger.info("queue: %d entries in %.1f s", entries, time.perf_counter() - start)

            def timed_decide(day: int) -> Plan | None:
                start = time.perf_counter()
                plan = decide(day)
                logger.info("day %d: decided in %.1f s", day, time.perf_counter() - start)
                return plan

            return run_streams(seed, config, days, publisher, timed_decide, sync=sync)
    finally:
        source.close()
        publisher.close()
        client.close()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # The MCP SDK and the HTTP client log every request at INFO; an agent day
    # makes several.
    for noisy in ("mcp", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True, help="run seed")
    parser.add_argument("--days", type=int, default=30, help="simulated days (default 30)")
    parser.add_argument("--method", choices=METHODS, default="churn_rule")
    parser.add_argument("--config", default=None, help="path to a simulator YAML config")
    parser.add_argument(
        "--model",
        default=None,
        help="scorer model file; default: the current version in the models table",
    )
    parser.add_argument(
        "--llm-down-from-day",
        type=int,
        default=None,
        help="scenario: the model server is down from this day on (agent methods)",
    )
    parser.add_argument(
        "--retrain-day", type=int, default=None, help="retrain the scorer on this day (drift)"
    )
    parser.add_argument(
        "--agent-timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"seconds an agent day may take before it falls back "
        f"(default {DEFAULT_TIMEOUT_SECONDS:g})",
    )
    parser.add_argument(
        "--redis-url", default=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
    )
    parser.add_argument(
        "--database-url", default=os.environ.get("DATABASE_URL"), help="PostgreSQL DSN"
    )
    args = parser.parse_args()
    if not args.database_url:
        raise SystemExit(
            "DATABASE_URL is not set (copy .env.example to .env, or pass --database-url)"
        )
    agent = None
    if args.method == "agent":
        try:
            agent = llm_agent_setup(replace(LLMSettings.from_env(), sampling_seed=args.seed))
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc

    scorer = None
    if args.method in SCORED_METHODS:
        try:
            with psycopg.connect(args.database_url, autocommit=True) as conn:
                scorer = open_scorer(conn, args.model)
        except LookupError as exc:
            raise SystemExit(str(exc)) from exc

    try:
        run = run_loop(
            args.seed,
            load_config(args.config),
            args.days,
            args.method,
            args.redis_url,
            args.database_url,
            scorer=scorer,
            retrain_day=args.retrain_day,
            agent=agent,
            agent_timeout_seconds=args.agent_timeout,
            llm_down_from_day=args.llm_down_from_day,
        )
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc

    catches = [counts.catches for counts in run.day_counts]
    print(
        f"seed {run.seed}, {run.days} day(s), method {args.method}: published "
        + ", ".join(f"{run.published.get(s, 0)} {s}" for s in STREAMS)
        + f"; {run.unpublished_compliance} compliance event(s) due after the last day"
    )
    print(f"catches per day: {catches} (mean {sum(catches) / max(len(catches), 1):.2f})")
    if run.skipped_days:
        print(f"no executable plan (short) on day(s) {list(run.skipped_days)}")


if __name__ == "__main__":
    main()
