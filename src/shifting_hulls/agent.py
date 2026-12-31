"""Run a decision agent for one day, as an MCP client of the tool server.

An agent is an async callable ``agent(session, budget)`` that works only
through the tools of ``shifting_hulls.mcp_server`` on an MCP
``Client``. :func:`run_agent_day` builds the day's server, connects the
agent to it in memory, runs it under a wall-clock deadline
(:data:`DEFAULT_TIMEOUT_SECONDS`), and returns an :class:`AgentResult`. If the
agent submitted no valid plan (it submitted nothing, raised, ran out of time,
or submitted an invalid plan), the decision is the plan validator's fallback,
the scorer's eligible top-K, and ``error`` says why (plan Section 3.3: a plan
is always delivered). A valid submission stands even if the agent fails
afterwards; ``error`` still reports the failure. The deadline can only stop an
agent that awaits, so an agent calls its model with an async client, and the
server runs the resolver in a worker thread.

:func:`stub_agent` is the plan's Week 4 stub: it reads the shortlist and
submits the scorer's top K eligible hulls, on exactly the path the real
agent's plan takes. Its plans therefore equal the scorer's. The LLM agent is
``shifting_hulls.llm_agent``. An :class:`AgentSetup` is what an agent method
needs to run: the agent, the resolver behind its ``resolve_identity`` tool,
and what to record with each day's plan (the model and prompt versions).

**What this module may know.** Only what the tools return.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from mcp.client import Client
from mcp.types import TextContent

from shifting_hulls.agent_tools import DEFAULT_SHORTLIST, DayView, ToolCall
from shifting_hulls.mcp_server import DaySession, Resolve, build_server
from shifting_hulls.plan_validator import PlanDecision
from shifting_hulls.resolver import track_match

logger = logging.getLogger(__name__)

#: A decision agent: works through the tools on ``session`` to plan ``budget`` hulls.
Agent = Callable[[Client, int], Awaitable[None]]

#: The wall-clock seconds one agent day may take before it is stopped and falls
#: back. At the 25 to 55 s per model turn measured with qwen3-8b in the
#: smoke run (``docs/evidence_log.md``), 600 s holds about 11 to 24 single-call
#: turns. Async model requests and resolver requests still running at the
#: deadline are cancelled or abandoned, so the day ends on time.
DEFAULT_TIMEOUT_SECONDS = 600.0


class ToolCallError(RuntimeError):
    """A tool call came back as an error result."""


@dataclass(frozen=True)
class AgentSetup:
    """An agent method: the agent, its resolver, and what to record about them."""

    agent: Agent
    resolve: Resolve = track_match
    #: Stored with each day's plan (``plans.detail``): model id and prompt versions.
    plan_detail: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentResult:
    """One day of an agent: the executed decision, its reasons, the tool log, any error."""

    decision: PlanDecision
    #: The agent's reason for each hull of an accepted plan, by IMO; empty on a fallback.
    reasons: dict[str, str]
    tool_calls: tuple[ToolCall, ...]
    error: str | None = None


async def call_tool(
    session: Client, tool: str, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Call ``tool`` and return its JSON result; raise :class:`ToolCallError` on an error."""
    result = await session.call_tool(tool, arguments or {})
    text = "".join(block.text for block in result.content if isinstance(block, TextContent))
    if result.is_error:
        raise ToolCallError(f"{tool}: {text}")
    if result.structured_content is None:
        raise ToolCallError(f"{tool}: returned no JSON result")
    return result.structured_content


async def _drive(
    session: DaySession, agent: Agent, budget: int, timeout_seconds: float
) -> str | None:
    """Run ``agent`` against ``session``'s server; return why it failed, or ``None``."""
    async with Client(session.server) as client:
        try:
            async with asyncio.timeout(timeout_seconds):
                await agent(client, budget)
        except TimeoutError:
            logger.error("day %d: the agent timed out", session.view.day)
            return f"the agent failed: timed out after {timeout_seconds:g} s"
        except Exception as exc:
            logger.exception("day %d: the agent failed", session.view.day)
            return f"the agent failed: {type(exc).__name__}: {exc}"
    return None


def run_agent_day(
    view: DayView,
    agent: Agent,
    resolve: Resolve = track_match,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> AgentResult:
    """Let ``agent`` plan ``view``'s day through the MCP tools; always returns a decision.

    The agent is stopped after ``timeout_seconds`` of wall-clock time.
    """
    session = build_server(view, resolve)
    error = asyncio.run(_drive(session, agent, view.budget, timeout_seconds))
    decision = session.decision
    if decision is None:
        error = error or "the agent did not submit a plan"
        decision = view.fallback(error)
    elif decision.fell_back:
        error = error or "the submitted plan was invalid: " + "; ".join(decision.reasons)
    if error is not None:
        logger.warning("day %d: %s; the executed plan is %s", view.day, error, decision.hulls)
    return AgentResult(
        decision=decision,
        reasons=dict(session.reasons),
        tool_calls=tuple(session.calls),
        error=error,
    )


async def stub_agent(session: Client, budget: int) -> None:
    """Submit the scorer's top ``budget`` eligible hulls, each with its score as the reason."""
    m = DEFAULT_SHORTLIST
    while True:
        shortlist = await call_tool(session, "get_shortlist", {"m": m})
        eligible = [hull for hull in shortlist["hulls"] if hull["eligible"]]
        if len(eligible) >= budget or len(shortlist["hulls"]) >= shortlist["hulls_known"]:
            break
        m *= 2
    items = [
        {"imo": hull["imo"], "reason": f"risk score {hull['score']:.4f} (rank {hull['rank']})"}
        for hull in eligible[:budget]
    ]
    await call_tool(session, "submit_inspection_plan", {"items": items})


async def unreachable_agent(session: Client, budget: int) -> None:
    """The "model server down" scenario: every day fails before any tool call."""
    raise ConnectionError("the model server is down")


def setup_for_day(setup: AgentSetup, day: int, down_from_day: int | None) -> AgentSetup:
    """``setup``, or an agent whose model server is down from ``down_from_day`` on."""
    if down_from_day is None or day < down_from_day:
        return setup
    return replace(setup, agent=unreachable_agent)


#: The ``stub_agent`` method: the stub with the track-matching resolver.
STUB_AGENT = AgentSetup(stub_agent)
