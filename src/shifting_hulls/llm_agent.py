"""The LLM decision agent: the shared local LLM plans a day through the MCP tools.

:func:`make_llm_agent` returns an agent for ``shifting_hulls.agent.run_agent_day``.
It lists the tool server's tools and hands them to the chat-completions API
in OpenAI tool format, then loops: the model replies, each tool call in the
reply is executed through the MCP session, the results go back to the model,
and so on until a ``submit_inspection_plan`` call has gone through. The server
validates that plan (K, eligibility, duplicates), so the loop never checks it.

The loop ends with an error, so that ``run_agent_day`` executes the scorer's
top-K instead (plan Section 3.3), when:

* the model server cannot be reached, fails or times out (``VLLM_TIMEOUT`` per
  request): the "model server down" scenario of plan Section 6;
* the agent has made ``max_tool_calls`` tool calls without a submission;
* the model replies twice in a row without a tool call (the first time it is
  reminded to submit), or a reply is cut off by the token budget;
* the server answers with another model than ``VLLM_MODEL``.

``run_agent_day`` adds a wall-clock deadline for the whole day. Tool-call
arguments that are not a JSON object, and tool errors (an unknown hull, an
invalid argument), go back to the model as the tool's result, so it can
correct itself. Tool results are sent as ``tool`` messages only: text in them
is data the model reads, never part of the system or user prompt, and nothing
in this module acts on it.

Each model turn is logged at INFO (latency, tokens, tool calls), so a run can
be followed from the terminal, and its text (thinking removed, first 300
characters) at DEBUG.

**What this module may know.** Only what the tools return.
"""

from __future__ import annotations

import json
import logging
import time
from functools import partial
from typing import Any

from mcp import ClientSession
from mcp.types import TextContent, Tool
from openai import AsyncOpenAI

from shifting_hulls.agent import Agent, AgentSetup
from shifting_hulls.llm import LLMSettings, async_client, strip_thinking, sync_client
from shifting_hulls.prompts import (
    AGENT_NUDGE,
    AGENT_PROMPT_VERSION,
    AGENT_SYSTEM_PROMPT,
    AGENT_TASK,
    RESOLVER_PROMPT_VERSION,
)
from shifting_hulls.resolver import llm_resolve

logger = logging.getLogger(__name__)

#: Tool calls an agent may make in one day: the shortlist, a closer look at a
#: few hulls, the submission, and room to correct a malformed call or two.
DEFAULT_MAX_TOOL_CALLS = 12

SUBMIT_TOOL = "submit_inspection_plan"


class AgentStopped(RuntimeError):
    """The agent ended its day without submitting a plan; the message says why."""


def openai_tools(tools: list[Tool]) -> list[dict[str, Any]]:
    """MCP tool definitions in the chat-completions ``tools`` format."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description or "",
                "parameters": tool.inputSchema,
            },
        }
        for tool in tools
    ]


def _malformed(name: str, raw_arguments: str, problem: str) -> tuple[str, bool]:
    logger.warning("tool call %s: malformed arguments %r", name, raw_arguments[:200])
    return (
        f"Error: the arguments of {name} were not used because {problem}. "
        "Call the tool again with its arguments as one JSON object.",
        False,
    )


async def execute_tool_call(
    session: ClientSession, name: str, raw_arguments: str
) -> tuple[str, bool]:
    """Run one tool call from the model; return the text for the model and whether it worked.

    Arguments that are not a JSON object never reach the server: the model
    gets the parse error back. A tool error comes back as ``Error: ...``.
    """
    try:
        arguments = json.loads(raw_arguments or "{}")
    except json.JSONDecodeError as exc:
        return _malformed(name, raw_arguments, f"they are not valid JSON ({exc})")
    if not isinstance(arguments, dict):
        return _malformed(name, raw_arguments, "they are not a JSON object")
    result = await session.call_tool(name, arguments)
    text = "".join(block.text for block in result.content if isinstance(block, TextContent))
    if result.isError:
        logger.info("tool call %s failed: %s", name, text)
        return f"Error: {text}", False
    if result.structuredContent is not None:
        # Compact JSON: a shortlist is long, and the model's context is not.
        text = json.dumps(result.structuredContent, separators=(",", ":"))
    return text, True


async def _plan(
    session: ClientSession,
    budget: int,
    client: AsyncOpenAI,
    settings: LLMSettings,
    max_tool_calls: int,
) -> None:
    """The agent loop for one day; returns once a plan has been submitted."""
    tools = openai_tools((await session.list_tools()).tools)
    system = AGENT_SYSTEM_PROMPT.format(
        budget=budget, shortlist=2 * budget, max_tool_calls=max_tool_calls
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": AGENT_TASK.format(budget=budget)},
    ]
    calls = 0
    reminded = False
    turn = 0
    while True:
        turn += 1
        start = time.perf_counter()
        response = await client.chat.completions.create(
            messages=messages,  # type: ignore[arg-type]
            tools=tools,  # type: ignore[arg-type]
            **settings.request(),
        )
        seconds = time.perf_counter() - start
        if response.model != settings.model:
            raise AgentStopped(
                f"asked for model {settings.model!r} but {response.model!r} answered; "
                "set VLLM_MODEL to the model the server serves"
            )
        choice = response.choices[0]
        # Only function tools are offered, so only function calls can come back.
        tool_calls = [c for c in choice.message.tool_calls or [] if c.type == "function"]
        usage = response.usage
        logger.info(
            "model turn %d: %.1f s, %s prompt and %s completion tokens, finish %s, tool calls %s",
            turn,
            seconds,
            usage.prompt_tokens if usage else "?",
            usage.completion_tokens if usage else "?",
            choice.finish_reason,
            [call.function.name for call in tool_calls] or "none",
        )
        if choice.finish_reason == "length":
            raise AgentStopped(
                f"model turn {turn} was cut off by the token budget of {settings.max_tokens} "
                "(VLLM_MAX_TOKENS)"
            )
        content = strip_thinking(choice.message.content)
        logger.debug("model turn %d text: %r", turn, content[:300])
        if not tool_calls:
            if reminded:
                raise AgentStopped(
                    f"the model stopped twice without calling a tool (turn {turn}): "
                    f"{content[:200]!r}"
                )
            reminded = True
            messages.append({"role": "assistant", "content": content})
            messages.append({"role": "user", "content": AGENT_NUDGE.format(budget=budget)})
            continue
        reminded = False
        messages.append(
            {
                "role": "assistant",
                "content": content,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.function.name,
                            "arguments": call.function.arguments,
                        },
                    }
                    for call in tool_calls
                ],
            }
        )
        for call in tool_calls:
            if calls == max_tool_calls:
                raise AgentStopped(
                    f"the cap of {max_tool_calls} tool calls was reached without a submitted plan"
                )
            calls += 1
            text, ok = await execute_tool_call(session, call.function.name, call.function.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
            if ok and call.function.name == SUBMIT_TOOL:
                logger.info("plan submitted after %d model turns and %d tool calls", turn, calls)
                return


def make_llm_agent(
    settings: LLMSettings,
    client: AsyncOpenAI | None = None,
    *,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
) -> Agent:
    """The LLM agent on ``settings``' server.

    Without ``client`` it opens a fresh client for each day and closes it
    after: each day runs in its own event loop (``run_agent_day``), and an
    async HTTP client must not outlive its loop.
    """
    if max_tool_calls < 1:
        raise ValueError(f"max_tool_calls must be at least 1, got {max_tool_calls}")

    async def agent(session: ClientSession, budget: int) -> None:
        if client is not None:
            await _plan(session, budget, client, settings, max_tool_calls)
            return
        async with async_client(settings) as own:
            await _plan(session, budget, own, settings, max_tool_calls)

    return agent


def llm_agent_setup(settings: LLMSettings) -> AgentSetup:
    """The ``agent`` method: the LLM agent, the LLM resolver, the model and prompt versions."""
    return AgentSetup(
        agent=make_llm_agent(settings),
        resolve=partial(llm_resolve, client=sync_client(settings), settings=settings),
        plan_detail={
            "model": settings.model,
            "agent_prompt": AGENT_PROMPT_VERSION,
            "resolver_prompt": RESOLVER_PROMPT_VERSION,
        },
    )
