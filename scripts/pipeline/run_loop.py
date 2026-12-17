"""Run the closed loop for D days over all three streams, through Redis and PostgreSQL.

The simulator (``shifting_hulls.simulator_loop.run_streams``) publishes the
AIS, compliance and inspection-result streams to Redis. Before every
decision, an in-process ingestion consumer drains the streams into
PostgreSQL, and the day's plan is made from the database only, exactly as
``run_day.py`` makes it: from rows dated before the day, with eligibility from
stored results and AIS liveness (``load_ledger`` with ``before``), through
the plan validator, and logged in ``plans``. The plan then goes back to the
simulator, which inspects it and publishes the results. When fewer than K
eligible hulls are known, the validator logs a ``short`` plan and raises
``ShortPlanError``; the loop then inspects nothing that day and carries on. A
``PlanConflict`` (a stored plan with different content) cannot happen on the
empty database a run starts from, so it stops the run.

Methods: ``churn_rule`` (``run_day.plan_day``) or ``random`` (the random
picker over the eligible hulls the system has seen, the floor of plan
Section 6).

The database and the Redis streams must start empty: the tables have no
column for the seed or the run, so two runs in one database would mix. Use
one database (or one Redis database index and one PostgreSQL database) per
seed; the script refuses to start otherwise.

Usage:
    python -I scripts/pipeline/run_loop.py --seed 1001 --days 30 --method churn_rule

Reads DATABASE_URL and REDIS_URL from the environment, or pass
--database-url and --redis-url.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import psycopg
import redis

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_day  # noqa: E402

from shifting_hulls.baselines import pick_random  # noqa: E402
from shifting_hulls.consumer import Consumer, RedisStreamSource  # noqa: E402
from shifting_hulls.plan_validator import (  # noqa: E402
    decide_plan,
    load_identities,
    load_ledger,
)
from shifting_hulls.plans import ShortPlanError, write_decision  # noqa: E402
from shifting_hulls.schemas import STREAMS  # noqa: E402
from shifting_hulls.simrng import derive_rng  # noqa: E402
from shifting_hulls.simulator import RedisStreamPublisher  # noqa: E402
from shifting_hulls.simulator_config import SimulatorConfig, load_config  # noqa: E402
from shifting_hulls.simulator_loop import Decide, Plan, StreamRun, run_streams  # noqa: E402
from shifting_hulls.stores import PostgresStore  # noqa: E402

logger = logging.getLogger("run_loop")

METHODS = ("churn_rule", "random")

_TABLES = ("clean_ais", "clean_compliance", "clean_results", "plans", "quarantine")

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


def random_decider(conn: psycopg.Connection, config: SimulatorConfig, seed: int) -> Decide:
    """The random picker over the eligible hulls stored before the day."""
    rng = derive_rng(seed, "random-picker", 0)
    budget = config.inspection_budget

    def decide(day: int) -> Plan | None:
        before = run_day.history_cutoff(day)
        identities = load_identities(conn, before)
        ledger = load_ledger(
            conn, day, config.clean_cooldown_days, before=before, identities=identities
        )
        known = sorted(set(identities.values()))
        eligible = [imo for imo in known if ledger.is_eligible(imo, day)]
        decision = decide_plan(
            day,
            pick_random(eligible, budget, rng),
            known,
            budget=budget,
            ledger=ledger,
            identities=identities,
        )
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
) -> StreamRun:
    """Run the loop and return what it published; raise if storage is not empty."""
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}, got {method!r}")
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
            decide = (
                churn_rule_decider(conn, config)
                if method == "churn_rule"
                else random_decider(conn, config, seed)
            )

            def sync() -> None:
                drain(source, consumer)

            return run_streams(seed, config, days, publisher, decide, sync=sync)
    finally:
        source.close()
        publisher.close()
        client.close()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True, help="run seed")
    parser.add_argument("--days", type=int, default=30, help="simulated days (default 30)")
    parser.add_argument("--method", choices=METHODS, default="churn_rule")
    parser.add_argument("--config", default=None, help="path to a simulator YAML config")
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

    try:
        run = run_loop(
            args.seed,
            load_config(args.config),
            args.days,
            args.method,
            args.redis_url,
            args.database_url,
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
