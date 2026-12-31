"""The interface: a read-only REST API over PostgreSQL, and the dashboard page.

Run with ``uvicorn --factory shifting_hulls.api:create_app`` after a run of
``scripts/pipeline/run_loop.py`` has filled the database (``DATABASE_URL``).
The API shows what the running system stored: plans with the reason for each
hull, a hull's identities and events, and the metrics of each method. It never
sees the simulator's hidden labels; a catch is a stored inspection outcome.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from psycopg.rows import DictRow, dict_row

from shifting_hulls.agent_tools import ToolArgumentError, events_for, load_day_view, timeline
from shifting_hulls.simulator_config import SimulatorConfig

DASHBOARD = Path(__file__).with_name("dashboard.html")

#: A plan the simulator inspected; the others were rejected or could not be filled.
EXECUTED = ("accepted", "fallback")

_PLANS = "SELECT plan_id, day, method, budget, status, detail FROM plans "


def _connection(request: Request) -> Iterator[psycopg.Connection[DictRow]]:
    with psycopg.connect(
        request.app.state.database_url, autocommit=True, row_factory=dict_row
    ) as conn:
        yield conn


Conn = Annotated[psycopg.Connection[DictRow], Depends(_connection)]


def create_app(database_url: str | None = None) -> FastAPI:
    """The application over ``database_url`` (default: ``DATABASE_URL``)."""
    dsn = database_url or os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError("DATABASE_URL is not set (copy .env.example to .env)")
    app = FastAPI(title="Shifting Hulls", description="Daily inspection plans and their reasons.")

    app.state.database_url = dsn

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        return FileResponse(DASHBOARD, media_type="text/html")

    @app.get("/plans")
    def plans(conn: Conn, day: Annotated[int | None, Query(ge=0)] = None) -> list[dict[str, Any]]:
        """The stored plans, of one ``day`` or of the whole run."""
        if day is None:
            return conn.execute(_PLANS + "ORDER BY day, plan_id").fetchall()
        return conn.execute(_PLANS + "WHERE day = %s ORDER BY plan_id", (day,)).fetchall()

    @app.get("/plans/{plan_id}")
    def plan(conn: Conn, plan_id: str) -> dict[str, Any]:
        """One plan with its ranked hulls, their reasons and inspection outcomes."""
        row = conn.execute(_PLANS + "WHERE plan_id = %s", (plan_id,)).fetchone()
        if row is None:
            raise HTTPException(404, f"no plan {plan_id}")
        items = conn.execute(
            "SELECT i.rank, i.imo, i.score, i.reason, r.outcome FROM plan_items i "
            "LEFT JOIN clean_results r ON r.plan_id = i.plan_id AND r.imo = i.imo "
            "WHERE i.plan_id = %s ORDER BY i.rank",
            (plan_id,),
        ).fetchall()
        return {**row, "items": items}

    @app.get("/hulls/{imo}")
    def hull(imo: str, day: Annotated[int | None, Query(ge=0)] = None) -> dict[str, Any]:
        """A hull's AIS identities and compliance events, as known at the start of ``day``.

        ``imo`` may also be an MMSI linked to the hull. ``day`` defaults to the
        last planned day.
        """
        with psycopg.connect(dsn, autocommit=True) as conn:
            if day is None:
                row = conn.execute("SELECT coalesce(max(day), 0) FROM plans").fetchone()
                day = int(row[0]) if row is not None else 0
            view = load_day_view(
                conn,
                day,
                1,
                lambda features: [],
                clean_cooldown_days=SimulatorConfig().clean_cooldown_days,
            )
        try:
            return {"day": day, **timeline(view, imo), **events_for(view, imo)}
        except ToolArgumentError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/metrics")
    def metrics(conn: Conn) -> list[dict[str, Any]]:
        """Per method: catches per 20 inspections, fallback rate, tool time, catches by day.

        A day with too few eligible hulls for a plan counts as a day without catches.
        """
        days = conn.execute(
            "SELECT p.method, p.day, p.budget, bool_or(p.status = 'fallback') AS fell_back, "
            "bool_or(p.status = 'short') AS short, "
            "count(r.imo) FILTER (WHERE r.outcome = 'shadow') AS catches "
            "FROM plans p LEFT JOIN clean_results r ON r.plan_id = p.plan_id "
            "WHERE p.status = ANY(%s) GROUP BY p.method, p.day, p.budget ORDER BY p.method, p.day",
            ([*EXECUTED, "short"],),
        ).fetchall()
        tool_time = conn.execute(
            "SELECT method, avg(ms) AS ms FROM (SELECT method, day, sum(latency_ms) AS ms "
            "FROM agent_tool_calls GROUP BY method, day) AS daily GROUP BY method"
        ).fetchall()
        tool_ms = {row["method"]: row["ms"] for row in tool_time}
        by_method: dict[str, list[DictRow]] = {}
        for row in days:
            by_method.setdefault(row["method"], []).append(row)
        return [
            {
                "method": method,
                "days": len(rows),
                "catches_per_20": 20
                * sum(row["catches"] for row in rows)
                / sum(row["budget"] for row in rows),
                "fallback_rate": sum(row["fell_back"] for row in rows)
                / max(1, sum(not row["short"] for row in rows)),
                "tool_ms_per_day": tool_ms.get(method),
                "catches_by_day": [{"day": row["day"], "catches": row["catches"]} for row in rows],
            }
            for method, rows in by_method.items()
        ]

    return app
