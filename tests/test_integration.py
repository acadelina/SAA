"""Integration tests against a real PostgreSQL and Redis started by Docker.

These tests are marked ``integration`` and are not part of ``make test``. Run
them with ``make test-integration``. They start an isolated Compose project on
free host ports, apply the real schema, and remove the containers, networks and
volumes afterwards. If Docker or the Compose plugin is unavailable, the whole
module skips with a message that says why.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
import redis
from fastapi.testclient import TestClient
from mcp import ClientSession
from openai import APIConnectionError

from shifting_hulls.agent import AgentSetup, call_tool, stub_agent
from shifting_hulls.api import create_app
from shifting_hulls.baselines import RankedHull, rank_by_churn
from shifting_hulls.consumer import RedisStreamSource, process_message, run_consumer
from shifting_hulls.features import StreamFeatureStore, load_events, load_features, load_groups
from shifting_hulls.ingest import Rejection
from shifting_hulls.interfaces import StreamRecord
from shifting_hulls.llm import LLMSettings
from shifting_hulls.llm_agent import make_llm_agent
from shifting_hulls.model_store import open_scorer
from shifting_hulls.plan_validator import decide_plan, load_identities, load_ledger
from shifting_hulls.plans import PlanConflict, ShortPlanError, write_plan
from shifting_hulls.prompts import AGENT_PROMPT_VERSION
from shifting_hulls.schemas import STREAMS
from shifting_hulls.scorer import (
    RiskScorer,
    TrainingSplit,
    load_labelled_rows,
    train_scorer,
)
from shifting_hulls.simulator_ais import EPOCH
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_loop import RecordingPublisher, run_streams
from shifting_hulls.stores import PostgresStore
from shifting_hulls.stream_system import StreamSystem
from tests.fakes import FAKE_MODEL, FakeAsyncLLM, shortlist_then_top_k
from tests.test_schemas import ais_payload, compliance_payload

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "pipeline"))

import run_day  # noqa: E402
import run_loop  # noqa: E402

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
SCHEMA_FILE = REPO_ROOT / "sql" / "001_init.sql"


@dataclass(frozen=True)
class Services:
    """Connection details for one isolated Compose project."""

    redis_url: str
    postgres_dsn: str
    project: str
    env: dict[str, str]
    user: str
    database: str


def _docker_unavailable_reason() -> str | None:
    if shutil.which("docker") is None:
        return "the docker executable was not found"
    try:
        daemon = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker info could not run: {exc}"
    if daemon.returncode != 0:
        return f"the Docker daemon is not reachable: {daemon.stderr.strip()}"
    try:
        compose = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker compose could not run: {exc}"
    if compose.returncode != 0:
        return "the docker compose plugin is not available"
    return None


def _free_port(used: set[int]) -> int:
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in used:
            used.add(port)
            return port


def _compose(
    project: str,
    args: list[str],
    env: dict[str, str],
    *,
    input_text: str | None = None,
    timeout: int = 240,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            project,
            "-f",
            str(COMPOSE_FILE),
            *args,
        ],
        cwd=REPO_ROOT,
        env=env,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _teardown(project: str, env: dict[str, str]) -> None:
    try:
        result = _compose(
            project, ["down", "-v", "--remove-orphans"], env, timeout=120
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if result.returncode != 0:
        print(f"compose teardown warning: {result.stderr.strip()}")


def _wait_for_postgres(dsn: str, attempts: int = 60) -> None:
    last_error: Exception | None = None
    for _ in range(attempts):
        try:
            with psycopg.connect(dsn, connect_timeout=3):
                return
        except psycopg.OperationalError as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(f"PostgreSQL did not become ready: {last_error}")


def _wait_for_redis(url: str, attempts: int = 60) -> None:
    last_error: Exception | None = None
    for _ in range(attempts):
        client = redis.Redis.from_url(url, socket_connect_timeout=3)
        try:
            client.ping()
            return
        except redis.RedisError as exc:
            last_error = exc
            time.sleep(0.5)
        finally:
            client.close()
    raise RuntimeError(f"Redis did not become ready: {last_error}")


@pytest.fixture(scope="session")
def services() -> Iterator[Services]:
    reason = _docker_unavailable_reason()
    if reason is not None:
        pytest.skip(f"integration tests skipped: {reason}")

    used_ports: set[int] = set()
    redis_port = int(
        os.environ.get("IT_REDIS_PORT") or _free_port(used_ports)
    )
    postgres_port = int(
        os.environ.get("IT_POSTGRES_PORT") or _free_port(used_ports)
    )
    used_ports.update({redis_port, postgres_port})

    project = f"shifting-hulls-it-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    user = "shifting_hulls_it"
    password = "integration-only"
    database = "shifting_hulls_it"
    env = os.environ.copy()
    env.update(
        {
            "REDIS_PORT": str(redis_port),
            "POSTGRES_PORT": str(postgres_port),
            "POSTGRES_USER": user,
            "POSTGRES_PASSWORD": password,
            "POSTGRES_DB": database,
        }
    )
    redis_url = f"redis://127.0.0.1:{redis_port}/0"
    postgres_dsn = (
        f"postgresql://{user}:{password}@127.0.0.1:{postgres_port}/{database}"
    )

    up = _compose(
        project,
        ["up", "-d", "--wait", "--wait-timeout", "120"],
        env,
    )
    if up.returncode != 0:
        _teardown(project, env)
        pytest.skip(
            "integration services could not start: "
            f"{(up.stderr or up.stdout).strip()}"
        )

    try:
        _wait_for_postgres(postgres_dsn)
        _wait_for_redis(redis_url)
        # The image also applies the schema on first init. Running it again
        # here proves that 001_init.sql stays idempotent.
        applied = _compose(
            project,
            [
                "exec",
                "-T",
                "postgres",
                "psql",
                "-U",
                user,
                "-d",
                database,
                "-v",
                "ON_ERROR_STOP=1",
            ],
            env,
            input_text=SCHEMA_FILE.read_text(),
        )
        if applied.returncode != 0:
            pytest.fail(
                "could not apply sql/001_init.sql: "
                f"{(applied.stderr or applied.stdout).strip()}"
            )
        yield Services(
            redis_url=redis_url,
            postgres_dsn=postgres_dsn,
            project=project,
            env=env,
            user=user,
            database=database,
        )
    finally:
        _teardown(project, env)


@pytest.fixture()
def db(services: Services) -> Iterator[psycopg.Connection]:
    connection = psycopg.connect(services.postgres_dsn, autocommit=True)
    connection.execute(
        "TRUNCATE raw_messages, clean_ais, clean_compliance, "
        "clean_results, quarantine, plan_items, plans, agent_tool_calls, models"
    )
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture()
def redis_client(services: Services) -> Iterator[redis.Redis]:
    client: redis.Redis = redis.Redis.from_url(
        services.redis_url, decode_responses=True
    )
    client.flushdb()
    try:
        yield client
    finally:
        client.close()


@pytest.fixture()
def store(services: Services, db: psycopg.Connection) -> Iterator[PostgresStore]:
    with PostgresStore(services.postgres_dsn) as postgres_store:
        yield postgres_store


def _add(client: redis.Redis, stream: str, payload: dict[str, object]) -> str:
    return client.xadd(stream, {"data": json.dumps(payload)})


def _pending(client: redis.Redis, stream: str, group: str) -> int:
    info = client.xpending(stream, group)
    return int(info["pending"])


def test_values_land_in_the_right_columns_and_raw_keeps_the_entry(
    services: Services,
    redis_client: redis.Redis,
    store: PostgresStore,
    db: psycopg.Connection,
) -> None:
    long_name = "A" * 130
    payload = ais_payload(lat=44.1, lon=28.7, name=long_name)
    entry_id = _add(redis_client, "ais", payload)
    source = RedisStreamSource(
        services.redis_url, group="g-columns", consumer="c1"
    )
    try:
        processed = run_consumer(
            source,
            store,
            streams=("ais",),
            block_ms=100,
            count=10,
            max_batches=1,
            min_idle_ms=0,
        )
    finally:
        source.close()

    assert processed == 1
    row = db.execute("SELECT lat, lon, name FROM clean_ais").fetchone()
    assert row == (44.1, 28.7, "A" * 120)

    raw = db.execute(
        "SELECT stream, entry_id, payload_sha256, payload FROM raw_messages"
    ).fetchone()
    assert raw[0] == "ais"
    assert raw[1] == entry_id
    assert len(raw[2]) == 64
    assert raw[3]["lat"] == 44.1
    assert raw[3]["lon"] == 28.7
    assert raw[3]["name"] == long_name
    assert _pending(redis_client, "ais", "g-columns") == 0


def test_replay_deduplicates_clean_rows_and_ack_clears_pending(
    services: Services,
    redis_client: redis.Redis,
    store: PostgresStore,
    db: psycopg.Connection,
) -> None:
    payload = ais_payload()
    entry_id = _add(redis_client, "ais", payload)
    source = RedisStreamSource(
        services.redis_url, group="g-replay", consumer="c1"
    )
    try:
        assert (
            run_consumer(
                source,
                store,
                streams=("ais",),
                block_ms=100,
                count=10,
                max_batches=1,
                min_idle_ms=0,
            )
            == 1
        )
    finally:
        source.close()
    assert _pending(redis_client, "ais", "g-replay") == 0

    # Same entry id delivered twice must not add a second raw or clean row.
    record = StreamRecord("ais", entry_id, payload)
    process_message("ais", record.entry_id, record.payload, store)
    process_message("ais", record.entry_id, record.payload, store)
    assert db.execute("SELECT count(*) FROM raw_messages").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM clean_ais").fetchone()[0] == 1

    # The producer resends the content under a new entry id: keep both raw
    # deliveries, but deduplicate the clean row by validated content.
    _add(redis_client, "ais", payload)
    source = RedisStreamSource(
        services.redis_url, group="g-replay", consumer="c1"
    )
    try:
        run_consumer(
            source,
            store,
            streams=("ais",),
            block_ms=100,
            count=10,
            max_batches=1,
            min_idle_ms=0,
        )
    finally:
        source.close()
    assert db.execute("SELECT count(*) FROM raw_messages").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM clean_ais").fetchone()[0] == 1
    assert _pending(redis_client, "ais", "g-replay") == 0


def test_a_crash_between_read_and_ack_is_recovered(
    services: Services,
    redis_client: redis.Redis,
    store: PostgresStore,
    db: psycopg.Connection,
) -> None:
    _add(redis_client, "ais", ais_payload(mmsi=273456781))
    group = "g-crash"

    crashed = RedisStreamSource(services.redis_url, group=group, consumer="c1")
    try:
        records = crashed.read(("ais",), block_ms=100, count=10)
    finally:
        crashed.close()
    assert len(records) == 1
    assert _pending(redis_client, "ais", group) == 1

    recovered = RedisStreamSource(
        services.redis_url, group=group, consumer="c1"
    )
    try:
        processed = run_consumer(
            recovered,
            store,
            streams=("ais",),
            block_ms=100,
            count=10,
            max_batches=0,
            min_idle_ms=0,
        )
    finally:
        recovered.close()

    assert processed == 1
    assert _pending(redis_client, "ais", group) == 0
    assert db.execute("SELECT count(*) FROM clean_ais").fetchone()[0] == 1


def test_stale_entry_from_another_consumer_is_claimed(
    services: Services,
    redis_client: redis.Redis,
    store: PostgresStore,
    db: psycopg.Connection,
) -> None:
    _add(redis_client, "ais", ais_payload(mmsi=273456782))
    group = "g-stale"

    first = RedisStreamSource(services.redis_url, group=group, consumer="a")
    try:
        assert len(first.read(("ais",), block_ms=100, count=10)) == 1
    finally:
        first.close()
    assert _pending(redis_client, "ais", group) == 1

    second = RedisStreamSource(services.redis_url, group=group, consumer="b")
    try:
        processed = run_consumer(
            second,
            store,
            streams=("ais",),
            block_ms=100,
            count=10,
            max_batches=0,
            min_idle_ms=0,
        )
    finally:
        second.close()

    assert processed == 1
    assert _pending(redis_client, "ais", group) == 0
    assert db.execute("SELECT count(*) FROM clean_ais").fetchone()[0] == 1


def test_poison_messages_are_quarantined_and_the_consumer_continues(
    services: Services,
    redis_client: redis.Redis,
    store: PostgresStore,
    db: psycopg.Connection,
) -> None:
    _add(redis_client, "ais", ais_payload(mmsi=273456783))
    _add(redis_client, "ais", ais_payload(name="BAD\x00NAME"))
    _add(redis_client, "ais", ais_payload(lat=float("nan")))
    redis_client.xadd("ais", {"mmsi": "273456784"})  # no data envelope
    redis_client.xadd(
        "ais", {"data": json.dumps(ais_payload()), "extra": "sibling"}
    )

    source = RedisStreamSource(
        services.redis_url, group="g-poison", consumer="c1"
    )
    try:
        processed = run_consumer(
            source,
            store,
            streams=("ais",),
            block_ms=100,
            count=10,
            max_batches=1,
            min_idle_ms=0,
        )
    finally:
        source.close()

    assert processed == 5
    assert db.execute("SELECT count(*) FROM clean_ais").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM quarantine").fetchone()[0] == 4
    assert _pending(redis_client, "ais", "g-poison") == 0

    reasons = [
        row[0]
        for row in db.execute("SELECT reason FROM quarantine").fetchall()
    ]
    assert any("control characters" in reason for reason in reasons)
    assert any("finite number" in reason for reason in reasons)
    assert any("data field" in reason or "data" in reason for reason in reasons)

    payloads = [
        json.loads(row[0])
        for row in db.execute("SELECT payload FROM quarantine").fetchall()
    ]
    nan_payloads = [
        payload
        for payload in payloads
        if isinstance(payload.get("lat"), float)
        and math.isnan(payload["lat"])
    ]
    assert len(nan_payloads) == 1


def test_raw_and_clean_rows_are_atomic(
    services: Services,
    store: PostgresStore,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("simulated failure after the raw insert")

    monkeypatch.setattr(store, "insert_clean", explode)

    with pytest.raises(RuntimeError, match="simulated failure"):
        process_message("ais", "1-0", ais_payload(), store)

    assert db.execute("SELECT count(*) FROM raw_messages").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM clean_ais").fetchone()[0] == 0


def test_conflicting_duplicate_is_quarantined_not_dropped(
    services: Services,
    redis_client: redis.Redis,
    store: PostgresStore,
    db: psycopg.Connection,
) -> None:
    _add(redis_client, "compliance", compliance_payload())
    _add(
        redis_client,
        "compliance",
        compliance_payload(event_type="detention"),
    )
    source = RedisStreamSource(
        services.redis_url, group="g-conflict", consumer="c1"
    )
    try:
        processed = run_consumer(
            source,
            store,
            streams=("compliance",),
            block_ms=100,
            count=10,
            max_batches=1,
            min_idle_ms=0,
        )
    finally:
        source.close()

    assert processed == 2
    assert (
        db.execute("SELECT count(*) FROM clean_compliance").fetchone()[0] == 1
    )
    row = db.execute("SELECT reason FROM quarantine").fetchone()
    assert row is not None
    assert row[0] == "conflicting duplicate"
    assert len(db.execute("SELECT * FROM raw_messages").fetchall()) == 2


def test_conflicting_duplicate_returns_a_rejection(
    services: Services,
    store: PostgresStore,
) -> None:
    process_message("compliance", "2-0", compliance_payload(), store)
    result = process_message(
        "compliance", "2-1", compliance_payload(event_type="detention"), store
    )

    assert isinstance(result, Rejection)
    assert result.reason == "conflicting duplicate"


def test_rank_by_churn_counts_distinct_mmsi_before_the_cutoff(
    services: Services,
    redis_client: redis.Redis,
    store: PostgresStore,
    db: psycopg.Connection,
) -> None:
    # Hull A: two distinct MMSIs before the cutoff, a third one after it.
    _add(redis_client, "ais", ais_payload(imo=9319703, mmsi=273456780, ts="2026-01-01T00:00:00Z"))
    _add(redis_client, "ais", ais_payload(imo=9319703, mmsi=273456781, ts="2026-01-01T01:00:00Z"))
    _add(redis_client, "ais", ais_payload(imo=9319703, mmsi=273456782, ts="2026-01-02T00:00:00Z"))
    # Hull B: one MMSI before the cutoff.
    _add(redis_client, "ais", ais_payload(imo=9074028, mmsi=273456790, ts="2026-01-01T00:00:00Z"))
    # No IMO: excluded from the ranking entirely, not just uncounted.
    _add(redis_client, "ais", ais_payload(imo=None, mmsi=273456799, ts="2026-01-01T00:00:00Z"))

    source = RedisStreamSource(services.redis_url, group="g-churn", consumer="c1")
    try:
        processed = run_consumer(
            source,
            store,
            streams=("ais",),
            block_ms=100,
            count=10,
            max_batches=1,
            min_idle_ms=0,
        )
    finally:
        source.close()
    assert processed == 5

    ranked = rank_by_churn(db, before=datetime(2026, 1, 2, tzinfo=UTC))

    assert [(hull.imo, hull.score) for hull in ranked] == [
        ("9319703", 2.0),
        ("9074028", 1.0),
    ]


def test_write_plan_is_idempotent_and_respects_the_budget(
    services: Services,
    db: psycopg.Connection,
) -> None:
    ranked = [RankedHull(imo=f"930000{i}", score=float(5 - i)) for i in range(4)]

    plan_id = write_plan(db, day=3, method="churn_rule", budget=2, ranked=ranked)
    assert plan_id == "p-0003-churn_rule"

    plan_row = db.execute(
        "SELECT day, method, budget FROM plans WHERE plan_id = %s", (plan_id,)
    ).fetchone()
    assert plan_row == (3, "churn_rule", 2)

    items = db.execute(
        "SELECT rank, imo, score FROM plan_items WHERE plan_id = %s ORDER BY rank",
        (plan_id,),
    ).fetchall()
    assert items == [(1, ranked[0].imo, 5.0), (2, ranked[1].imo, 4.0)]

    # Rerunning the same day and method must not create a second plan or
    # duplicate items, so the day-runner script is safe to retry.
    write_plan(db, day=3, method="churn_rule", budget=2, ranked=ranked)
    assert db.execute("SELECT count(*) FROM plans").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM plan_items").fetchone()[0] == 2

    # A rerun after the inputs changed fails loudly and leaves the plan alone.
    with pytest.raises(PlanConflict, match="p-0003-churn_rule is already stored"):
        write_plan(db, day=3, method="churn_rule", budget=2, ranked=ranked[1:])
    assert db.execute(
        "SELECT imo FROM plan_items WHERE plan_id = %s ORDER BY rank", (plan_id,)
    ).fetchall() == [(ranked[0].imo,), (ranked[1].imo,)]


def test_rerunning_a_day_after_its_inputs_changed_fails_loudly(
    services: Services,
    db: psycopg.Connection,
) -> None:
    """An accepted day must never also get a rejected plan and a fallback."""
    _seed_fleet(db)
    first = run_day.plan_day(db, day=3, budget=2, clean_cooldown_days=7)
    assert run_day.plan_day(db, day=3, budget=2, clean_cooldown_days=7) == first

    _insert_result(db, 2, "9300003", "clean")
    with pytest.raises(PlanConflict):
        run_day.plan_day(db, day=3, budget=2, clean_cooldown_days=7)
    assert db.execute("SELECT plan_id, status FROM plans").fetchall() == [
        ("p-0003-churn_rule", "accepted")
    ]


def _insert_ais(db: psycopg.Connection, imo: str | None, mmsi: str, day: float) -> None:
    db.execute(
        "INSERT INTO clean_ais (message_id, ts, mmsi, imo, name, flag, call_sign, lat, lon, "
        "sog, cog, heading, nav_status, ship_type) "
        "VALUES (%s, %s, %s, %s, 'SUN STAR1', 'PA', 'A1234', 1, 1, 10, 90, 90, 0, 80)",
        (f"ais:{imo}:{mmsi}:{day}", EPOCH + timedelta(days=day), mmsi, imo),
    )


def _insert_result(db: psycopg.Connection, day: int, imo: str, outcome: str) -> None:
    db.execute(
        "INSERT INTO clean_results (message_id, day, plan_id, imo, mmsi, outcome, reported_at) "
        "VALUES (%s, %s, %s, %s, '273000000', %s, %s)",
        (
            f"results:{day}:{imo}",
            day,
            f"p-{day:04d}-churn_rule",
            imo,
            outcome,
            EPOCH + timedelta(days=day + 1),
        ),
    )


def _seed_fleet(db: psycopg.Connection) -> None:
    """Five hulls with churn 3, 2, 2, 1, 1 and three past outcomes, plus a silent one.

    Each of the five also sends one message on day 2, so it is still in the
    fleet when day 3 is planned. Hull 9300006 has the most churn but sent
    nothing after day -1, like a clean hull retired by the matched turnover.
    """
    for imo, mmsis in [
        ("9300001", ["273000011", "273000012", "273000013"]),
        ("9300002", ["273000021", "273000022"]),
        ("9300003", ["273000031", "273000032"]),
        ("9300004", ["273000041"]),
        ("9300005", ["273000051"]),
        ("9300006", ["273000061", "273000062", "273000063", "273000064"]),
    ]:
        for mmsi in mmsis:
            _insert_ais(db, imo, mmsi, -1.5)
        if imo != "9300006":
            _insert_ais(db, imo, mmsis[-1], 2.5)
    _insert_result(db, 1, "9300001", "shadow")  # caught: left the fleet
    _insert_result(db, 0, "9300002", "clean")  # on cooldown until day 7
    _insert_result(db, 3, "9300003", "clean")  # reported at the end of day 3: not yet known


def test_plan_day_plans_only_hulls_eligible_from_past_outcomes(
    services: Services,
    db: psycopg.Connection,
) -> None:
    _seed_fleet(db)

    result = run_day.plan_day(db, day=3, budget=2, clean_cooldown_days=7)

    assert not result.decision.fell_back
    assert result.plan_id == "p-0003-churn_rule"
    assert result.eligible == 3
    row = db.execute(
        "SELECT method, status, detail FROM plans WHERE plan_id = %s", (result.plan_id,)
    ).fetchone()
    assert row == ("churn_rule", "accepted", None)
    items = db.execute(
        "SELECT imo FROM plan_items WHERE plan_id = %s ORDER BY rank", (result.plan_id,)
    ).fetchall()
    assert items == [("9300003",), ("9300004",)]


def test_plan_day_logs_a_short_fallback_and_executes_nothing(
    services: Services,
    db: psycopg.Connection,
) -> None:
    _seed_fleet(db)

    # Three eligible hulls cannot fill a plan of K = 5, so the plan is invalid
    # and the fallback is short: logged, but no plan is executed that day.
    with pytest.raises(ShortPlanError) as raised:
        run_day.plan_day(db, day=3, budget=5, clean_cooldown_days=7)

    assert raised.value.plan_id == "p-0003-churn_rule-fallback"
    rows = db.execute("SELECT plan_id, status, detail FROM plans ORDER BY plan_id").fetchall()
    assert [(plan_id, status) for plan_id, status, _ in rows] == [
        ("p-0003-churn_rule", "rejected"),
        ("p-0003-churn_rule-fallback", "short"),
    ]
    assert rows[0][2]["reasons"] == ["plan has 3 items, expected exactly K = 5"]
    assert rows[1][2] == {"replaces": "p-0003-churn_rule"}


def test_identities_from_stored_ais_reject_two_mmsis_of_one_hull(
    services: Services,
    db: psycopg.Connection,
) -> None:
    _seed_fleet(db)
    before = run_day.history_cutoff(3)
    ledger = load_ledger(db, 3, clean_cooldown_days=7, before=before)
    identities = load_identities(db, before)

    decision = decide_plan(
        3,
        ["273000031", "273000032"],
        ["9300003", "9300004", "9300005"],
        budget=2,
        ledger=ledger,
        identities=identities,
    )

    assert decision.reasons == (
        "273000031 and 273000032 are two identities of the same hull 9300003; "
        "one hull is one plan item (simulation_rules.md 1.5)",
    )
    assert decision.hulls == ("9300003", "9300004")


LOOP_CONFIG = SimulatorConfig(
    n_hulls=200,
    shadow_fraction=0.1,
    inspection_budget=5,
    messages_per_hull_per_day=3,
    compliance_event_rate=0.1,
)
LOOP_DAYS = 4


@pytest.fixture(scope="module")
def loop_scorer() -> RiskScorer:
    """A scorer trained in process on two other development seeds of ``LOOP_CONFIG``."""
    rows = []
    for seed in (1002, 1003):
        for method in ("churn_rule", "random"):
            system = StreamSystem(
                method, seed, LOOP_CONFIG.inspection_budget, LOOP_CONFIG.clean_cooldown_days
            )
            run_streams(seed, LOOP_CONFIG, 6, system, system.decide)
            rows.extend(system.own_labels())
    return train_scorer(rows, TrainingSplit(frozenset({1002, 1003}), 6))


@pytest.mark.parametrize("method", run_loop.METHODS)
def test_the_loop_carries_all_three_streams_to_the_database(
    services: Services,
    db: psycopg.Connection,
    redis_client: redis.Redis,
    method: str,
    request: pytest.FixtureRequest,
) -> None:
    """Acceptance: simulator to consumer to database, row counts per stream."""
    scored = method in run_loop.SCORED_METHODS
    scorer = request.getfixturevalue("loop_scorer") if scored else None
    agent = None
    if method == "agent":
        settings = LLMSettings(base_url="http://127.0.0.1:9/v1", model=FAKE_MODEL)
        fake = FakeAsyncLLM([shortlist_then_top_k] * 2 * LOOP_DAYS)
        agent = AgentSetup(make_llm_agent(settings, fake))  # type: ignore[arg-type]
    run = run_loop.run_loop(
        1001,
        LOOP_CONFIG,
        LOOP_DAYS,
        method,
        services.redis_url,
        services.postgres_dsn,
        scorer=scorer,
        agent=agent,
    )

    stored = {
        stream: db.execute(f"SELECT count(*) FROM clean_{stream}").fetchone()[0]
        for stream in ("ais", "compliance", "results")
    }
    assert stored == run.published
    assert all(count > 0 for count in stored.values())
    assert db.execute("SELECT count(*) FROM raw_messages").fetchone()[0] == sum(stored.values())
    assert db.execute("SELECT count(*) FROM quarantine").fetchone()[0] == 0
    assert stored["results"] == LOOP_DAYS * LOOP_CONFIG.inspection_budget

    # Exactly one result per hull of each day's executed plan, and no other.
    for day in range(LOOP_DAYS):
        plan = db.execute(
            "SELECT plan_id FROM plans WHERE day = %s AND status IN ('accepted', 'fallback')",
            (day,),
        ).fetchall()
        assert len(plan) == 1
        planned = db.execute(
            "SELECT imo FROM plan_items WHERE plan_id = %s ORDER BY imo", (plan[0][0],)
        ).fetchall()
        results = db.execute(
            "SELECT imo FROM clean_results WHERE day = %s AND plan_id = %s ORDER BY imo",
            (day, plan[0][0]),
        ).fetchall()
        assert results == planned
    assert db.execute("SELECT count(DISTINCT day) FROM clean_results").fetchone()[0] == LOOP_DAYS

    # Every stored compliance event was published no later than the run's end.
    last = db.execute("SELECT max(publish_time) FROM clean_compliance").fetchone()[0]
    assert last < EPOCH + timedelta(days=LOOP_DAYS)


def test_the_loop_refuses_a_database_that_is_not_empty(
    services: Services,
    db: psycopg.Connection,
    redis_client: redis.Redis,
) -> None:
    _insert_result(db, 0, "9300001", "clean")
    with pytest.raises(RuntimeError, match="table clean_results has 1 rows"):
        run_loop.run_loop(
            1001, LOOP_CONFIG, 1, "random", services.redis_url, services.postgres_dsn
        )
    assert redis_client.xlen("ais") == 0


def test_a_hull_silent_for_the_liveness_window_is_treated_as_having_left(
    services: Services,
    db: psycopg.Connection,
) -> None:
    _seed_fleet(db)
    before = run_day.history_cutoff(3)
    ledger = load_ledger(db, 3, clean_cooldown_days=7, before=before)

    decision = decide_plan(
        3,
        ["9300006", "273000041"],
        ["9300006", "9300003", "9300004", "9300005"],
        budget=2,
        ledger=ledger,
        identities=load_identities(db, before),
    )

    assert decision.reasons == (
        "hull 9300006 sent no AIS during the 3 days before day 3 and is treated as having "
        "left the fleet",
    )
    assert decision.hulls == ("9300003", "9300004")
    # The churn rule ranks it first, yet the stored plan skips it.
    assert run_day.plan_day(db, day=3, budget=2, clean_cooldown_days=7).ranked[0].imo == (
        "9300006"
    )


#: The plans tables as main shipped them before the validator added status
#: and detail, to check that sql/001_init.sql upgrades an existing database.
_PLANS_BEFORE_THE_VALIDATOR = """
CREATE TABLE plans (
    plan_id TEXT PRIMARY KEY,
    day INTEGER NOT NULL,
    method TEXT NOT NULL,
    budget INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE plan_items (
    plan_id TEXT NOT NULL REFERENCES plans (plan_id),
    rank INTEGER NOT NULL,
    imo TEXT NOT NULL,
    score DOUBLE PRECISION,
    reason TEXT,
    PRIMARY KEY (plan_id, imo)
);
INSERT INTO plans (plan_id, day, method, budget) VALUES ('p-0000-churn_rule', 0, 'churn_rule', 20);
"""


def test_the_schema_upgrades_an_existing_database_and_stays_idempotent(
    services: Services,
) -> None:
    schema = f"upgrade_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(services.postgres_dsn, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute(_PLANS_BEFORE_THE_VALIDATOR)
            for _ in range(2):
                conn.execute(SCHEMA_FILE.read_text())

            assert conn.execute("SELECT plan_id, status, detail FROM plans").fetchall() == [
                ("p-0000-churn_rule", "accepted", None)
            ]
            assert conn.execute(
                "SELECT count(*) FROM pg_constraint WHERE conname = 'plans_status_check' "
                "AND connamespace = %s::regnamespace",
                (schema,),
            ).fetchone() == (1,)
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(
                    "INSERT INTO plans (plan_id, day, method, budget, status) "
                    "VALUES ('p-0001-x', 1, 'x', 20, 'executed')"
                )
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


# -- Feature service and scorer ---------------------------------


def _same(left: object, right: object) -> bool:
    # json keeps NaN, which == does not.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def _store_from_redis(client: redis.Redis) -> StreamFeatureStore:
    store = StreamFeatureStore()
    for stream in STREAMS:
        for _entry_id, fields in client.xrange(stream):
            store.xadd(stream, fields)
    return store


def test_sql_and_in_process_features_plans_and_labels_agree(
    services: Services,
    db: psycopg.Connection,
    redis_client: redis.Redis,
) -> None:
    """The two backends of the feature service are one definition."""
    days = 6
    run_loop.run_loop(
        1001, LOOP_CONFIG, days, "churn_rule", services.redis_url, services.postgres_dsn
    )
    store = _store_from_redis(redis_client)
    for day in range(days + 1):
        assert _same(load_features(db, day), store.features(day)), day
        # And the aggregates the agent's tools read: fixes, last seen, event times.
        assert set(load_groups(db, day)) == set(store.groups(day)), day
        assert set(load_events(db, day)) == set(store.events(day)), day

    # The in-process system makes the same plans from the same records.
    system = StreamSystem(
        "churn_rule", 1001, LOOP_CONFIG.inspection_budget, LOOP_CONFIG.clean_cooldown_days
    )
    run = run_streams(1001, LOOP_CONFIG, days, system, system.decide)
    stored = db.execute(
        "SELECT p.day, i.imo FROM plans p JOIN plan_items i USING (plan_id) "
        "WHERE p.status IN ('accepted', 'fallback') ORDER BY p.day, i.imo"
    ).fetchall()
    assert stored == sorted((r.day, r.imo) for r in run.results)

    # And the training query returns the labels the in-process system has.
    assert _same(
        [(r.day, r.imo, r.label, r.features) for r in load_labelled_rows(db, 1001, days)],
        [(r.day, r.imo, r.label, r.features) for r in system.own_labels(days)],
    )


def test_training_needs_nothing_but_the_clean_tables(
    services: Services,
    db: psycopg.Connection,
    redis_client: redis.Redis,
) -> None:
    """Acceptance: the training query cannot reach anything but clean_* tables."""
    run_loop.run_loop(1001, LOOP_CONFIG, 6, "random", services.redis_url, services.postgres_dsn)
    role = f"feature_reader_{uuid.uuid4().hex[:8]}"
    db.execute(f"CREATE ROLE {role} NOLOGIN")
    try:
        db.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
        db.execute(f"GRANT SELECT ON clean_ais, clean_compliance, clean_results TO {role}")
        db.execute(f"SET ROLE {role}")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("SELECT count(*) FROM raw_messages")
        rows = load_labelled_rows(db, 1001, 6)
        assert rows and any(r.label for r in rows)
        train_scorer(rows, TrainingSplit(frozenset({1001}), 6))
    finally:
        db.execute("RESET ROLE")
        db.execute(f"DROP OWNED BY {role}")
        db.execute(f"DROP ROLE {role}")


def test_the_scorer_loop_can_retrain_from_the_database(
    services: Services,
    db: psycopg.Connection,
    redis_client: redis.Redis,
    loop_scorer: RiskScorer,
) -> None:
    run = run_loop.run_loop(
        1001,
        LOOP_CONFIG,
        LOOP_DAYS,
        "scorer",
        services.redis_url,
        services.postgres_dsn,
        scorer=loop_scorer,
        retrain_day=2,
    )
    assert not run.skipped_days
    reasons = db.execute("SELECT DISTINCT reason LIKE '%%risk score' FROM plan_items").fetchall()
    assert reasons == [(True,)]


def test_the_stub_agent_loop_plans_like_the_scorer_and_logs_its_tool_calls(
    services: Services,
    db: psycopg.Connection,
    redis_client: redis.Redis,
    loop_scorer: RiskScorer,
) -> None:
    """The stub agent plans through the MCP tools from PostgreSQL."""
    run = run_loop.run_loop(
        1001,
        LOOP_CONFIG,
        LOOP_DAYS,
        "stub_agent",
        services.redis_url,
        services.postgres_dsn,
        scorer=loop_scorer,
    )
    assert not run.skipped_days

    # The same plans as the scorer makes in process from the same records.
    system = StreamSystem(
        "scorer",
        1001,
        LOOP_CONFIG.inspection_budget,
        LOOP_CONFIG.clean_cooldown_days,
        scorer=loop_scorer,
    )
    scored = run_streams(1001, LOOP_CONFIG, LOOP_DAYS, system, system.decide)
    assert sorted((r.day, r.imo) for r in run.results) == sorted(
        (r.day, r.imo) for r in scored.results
    )

    # Every executed item carries the agent's reason.
    items = db.execute(
        "SELECT p.status, i.reason FROM plans p JOIN plan_items i USING (plan_id)"
    ).fetchall()
    assert len(items) == LOOP_DAYS * LOOP_CONFIG.inspection_budget
    assert {status for status, _ in items} == {"accepted"}
    assert all(reason.startswith("risk score ") for _, reason in items)

    calls = db.execute(
        "SELECT day, seq, tool, ok, error, plan_id, arguments, latency_ms, result "
        "FROM agent_tool_calls ORDER BY day, seq"
    ).fetchall()
    assert [(c[0], c[1], c[2], c[3], c[4]) for c in calls] == [
        (day, seq, tool, True, None)
        for day in range(LOOP_DAYS)
        for seq, tool in ((1, "get_shortlist"), (2, "submit_inspection_plan"))
    ]
    assert all(c[5] == f"p-{c[0]:04d}-stub_agent" and c[7] >= 0 for c in calls)
    submitted = [c[6]["items"] for c in calls if c[2] == "submit_inspection_plan"]
    assert all(len(items) == LOOP_CONFIG.inspection_budget for items in submitted)
    assert all(c[8]["accepted"] for c in calls if c[2] == "submit_inspection_plan")
    assert all(c[8]["day"] == c[0] for c in calls if c[2] == "get_shortlist")

    # Rerunning a stored day with an identical plan writes nothing new, even
    # though this run's agent makes a different sequence of calls.
    async def chatty(session: ClientSession, budget: int) -> None:
        await call_tool(session, "get_shortlist", {"m": 1})
        await stub_agent(session, budget)

    def snapshot() -> tuple[list[Any], list[Any]]:
        stored_items = db.execute(
            "SELECT plan_id, rank, imo, reason FROM plan_items ORDER BY plan_id, rank"
        ).fetchall()
        stored_calls = db.execute(
            "SELECT day, method, seq, tool FROM agent_tool_calls ORDER BY day, method, seq"
        ).fetchall()
        return stored_items, stored_calls

    before = snapshot()
    budget, cooldown = LOOP_CONFIG.inspection_budget, LOOP_CONFIG.clean_cooldown_days
    rerun = run_day.plan_agent_day(
        db, 0, budget, cooldown, loop_scorer, setup=AgentSetup(chatty)
    )
    assert rerun.plan_id == "p-0000-stub_agent"
    assert snapshot() == before

    # An error after a valid submission keeps the plan and lands in its detail.
    async def fails_after(session: ClientSession, budget: int) -> None:
        await stub_agent(session, budget)
        raise RuntimeError("lost the connection")

    failed = run_day.plan_agent_day(
        db, 1, budget, cooldown, loop_scorer, method="failing_agent", setup=AgentSetup(fails_after)
    )
    assert db.execute(
        "SELECT status, detail FROM plans WHERE plan_id = %s", (failed.plan_id,)
    ).fetchone() == (
        "accepted",
        {"agent_error": "the agent failed: RuntimeError: lost the connection"},
    )
    assert db.execute(
        "SELECT count(*) FROM agent_tool_calls WHERE method = 'failing_agent'"
    ).fetchone() == (2,)


def test_the_llm_agent_loop_records_its_model_and_falls_back_when_the_model_is_down(
    services: Services,
    db: psycopg.Connection,
    redis_client: redis.Redis,
    loop_scorer: RiskScorer,
) -> None:
    """The agent method from PostgreSQL, with a fake LLM that is down on day 1."""
    down = APIConnectionError(request=httpx.Request("POST", "http://127.0.0.1:9/v1"))
    # Day 0: shortlist, submit. Day 1: the server is down. Day 2 on: shortlist, submit.
    replies = [shortlist_then_top_k] * 2 + [down] + [shortlist_then_top_k] * 2 * LOOP_DAYS
    settings = LLMSettings(base_url="http://127.0.0.1:9/v1", model=FAKE_MODEL)
    plan_detail = {"model": FAKE_MODEL, "agent_prompt": AGENT_PROMPT_VERSION}
    setup = AgentSetup(make_llm_agent(settings, FakeAsyncLLM(replies)), plan_detail=plan_detail)  # type: ignore[arg-type]
    run = run_loop.run_loop(
        1001,
        LOOP_CONFIG,
        LOOP_DAYS,
        "agent",
        services.redis_url,
        services.postgres_dsn,
        scorer=loop_scorer,
        agent=setup,
    )
    assert not run.skipped_days
    plans = db.execute("SELECT day, plan_id, status, detail FROM plans ORDER BY plan_id").fetchall()
    by_day = {(day, status): (plan_id, detail) for day, plan_id, status, detail in plans}
    assert by_day[(0, "accepted")] == ("p-0000-agent", plan_detail)
    rejected = by_day[(1, "rejected")][1]
    assert rejected["proposed"] == [] and "APIConnectionError" in rejected["reasons"][0]
    assert rejected["model"] == FAKE_MODEL
    assert by_day[(1, "fallback")][0] == "p-0001-agent-fallback"
    # Whatever the model did, every day executed exactly K hulls.
    assert all(
        sum(r.day == day for r in run.results) == LOOP_CONFIG.inspection_budget
        for day in range(LOOP_DAYS)
    )


#: The latency check: one day of the default fleet at the configured AIS rate.
LATENCY_DAYS = 10


def test_scoring_one_day_of_the_full_fleet_from_postgres_is_fast(
    services: Services,
    db: psycopg.Connection,
    loop_scorer: RiskScorer,
) -> None:
    """Acceptance: features and scores for 1000+ hulls well inside the daily cycle."""
    config = SimulatorConfig()
    publisher = RecordingPublisher()
    run_streams(1001, config, LATENCY_DAYS, publisher, lambda day: None)
    store = StreamFeatureStore()
    for name, fields in publisher.entries:
        store.xadd(name, fields)
    columns = (
        "ts, mmsi, imo, name, flag, call_sign, lat, lon, sog, cog, heading, nav_status, "
        "draft, ship_type"
    )
    with db.cursor() as cursor:
        with cursor.copy(f"COPY clean_ais (message_id, {columns}) FROM STDIN") as copy:
            for index, message in enumerate(publisher.messages("ais")):
                copy.write_row(
                    [f"latency-{index}"] + [message[c.strip()] for c in columns.split(",")]
                )
        for message in publisher.messages("compliance"):
            cursor.execute(
                "INSERT INTO clean_compliance (message_id, event_id, event_type, imo, name, "
                "mmsi, event_time, publish_time, note) VALUES "
                "(%(event_id)s, %(event_id)s, %(event_type)s, %(imo)s, %(name)s, %(mmsi)s, "
                "%(event_time)s, %(publish_time)s, %(note)s)",
                message,
            )
    db.execute("ANALYZE clean_ais")

    timings = []
    for _ in range(3):
        start = time.perf_counter()
        features = load_features(db, LATENCY_DAYS)
        loop_scorer.rank(features)
        timings.append(time.perf_counter() - start)
    print(
        f"\nPostgreSQL feature build + scoring, day {LATENCY_DAYS}, {len(features)} hulls, "
        f"{config.messages_per_hull_per_day} AIS messages per hull-day: "
        f"{', '.join(f'{t * 1000:.0f} ms' for t in timings)}"
    )
    assert len(features) >= config.n_hulls
    assert _same(features, store.features(LATENCY_DAYS))
    # The daily cycle has minutes; this has to stay at seconds.
    assert min(timings) < 10


# -- Model store and interface ----------------------------------------------


def test_the_model_store_loads_the_current_version(
    services: Services, db: psycopg.Connection, loop_scorer: RiskScorer, tmp_path: Path
) -> None:
    with pytest.raises(LookupError, match="no scorer is registered"):
        open_scorer(db)
    path = tmp_path / "scorer.txt"
    loop_scorer.save(path)
    for _ in range(2):  # registering a version twice keeps one row
        open_scorer(db, path)
    assert db.execute("SELECT version, is_current FROM models").fetchall() == [
        (loop_scorer.info.version, True)
    ]
    assert open_scorer(db).info == loop_scorer.info


def test_the_api_serves_a_finished_run(
    services: Services,
    db: psycopg.Connection,
    redis_client: redis.Redis,
    loop_scorer: RiskScorer,
) -> None:
    run = run_loop.run_loop(
        1001,
        LOOP_CONFIG,
        LOOP_DAYS,
        "stub_agent",
        services.redis_url,
        services.postgres_dsn,
        scorer=loop_scorer,
        llm_down_from_day=LOOP_DAYS - 1,
    )
    client = TestClient(create_app(services.postgres_dsn))
    assert "Shifting Hulls" in client.get("/").text

    assert [p["plan_id"] for p in client.get("/plans", params={"day": 0}).json()] == [
        "p-0000-stub_agent"
    ]
    plan = client.get("/plans/p-0000-stub_agent").json()
    assert len(plan["items"]) == LOOP_CONFIG.inspection_budget
    assert all(item["reason"] and item["outcome"] for item in plan["items"])
    assert client.get("/plans/nope").status_code == 404

    hull = client.get(f"/hulls/{plan['items'][0]['imo']}").json()
    assert hull["identities"] and hull["day"] == LOOP_DAYS - 1
    assert client.get("/hulls/0000000").status_code == 404

    (metrics,) = client.get("/metrics").json()
    catches = [counts.catches for counts in run.day_counts]
    assert [d["catches"] for d in metrics["catches_by_day"]] == catches
    assert metrics["fallback_rate"] == pytest.approx(1 / LOOP_DAYS)
