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
import re
import time
from dataclasses import dataclass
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

#: Tool calls held back from investigation so the day can always end in a plan
#: rather than in the scorer's fallback. Measured on seed 1005 day 0, a day can
#: otherwise spend its whole budget exploring and submit nothing.
COMMIT_RESERVE = 1

#: Identical calls before the result carries a warning, and before the call is
#: refused. The hash is of the tool name and its arguments (Hermes' rule).
STUCK_WARN = 2
STUCK_REFUSE = 3

#: Refused calls in the commit phase before the day ends with the fallback.
COMMIT_REFUSALS = 2

#: What the model is told when the investigation phase ends.
COMMIT_NUDGE = (
    "Your investigation budget is spent: only submit_inspection_plan is available "
    "now. Submit exactly {budget} eligible hulls, one reason each. Weigh what you "
    "found, not only the shortlist order.\n{findings}"
)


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


#: A tool call the model wrote as chat-template text instead of a structured
#: call: ``<|tool_call>call:get_timeline{"imo": "123"}<|/tool_call>``. The local
#: models emit this when their parser misses the boundary, and without salvage
#: the loop sees a text-only reply, reminds the model, and the day falls back.
_TEXT_TOOL_CALL = re.compile(
    r"<\|?tool_call\|?>\s*(?:call:)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?=\{)",
)


def _json_object_at(text: str, start: int) -> str | None:
    """The balanced JSON object starting at ``text[start]``, or ``None``.

    Braces inside strings do not count, so a reason such as ``"{repair}"``
    cannot end the object early. Nested objects (a plan holds one per hull)
    are the reason this is a scan rather than a regular expression.
    """
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def salvage_tool_call(content: str | None) -> tuple[str, str] | None:
    """A tool call written as text in ``content``, as ``(name, arguments json)``.

    Only the first call in a reply is salvaged, and only when its arguments
    parse as a JSON object; anything else stays text.
    """
    if not content:
        return None
    match = _TEXT_TOOL_CALL.search(content)
    if match is None:
        return None
    arguments = _json_object_at(content, match.end())
    if arguments is None:
        return None
    try:
        parsed = json.loads(arguments)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    return match.group("name"), json.dumps(parsed)


@dataclass(frozen=True)
class _SalvagedFunction:
    name: str
    arguments: str


@dataclass(frozen=True)
class _SalvagedCall:
    """A tool call rebuilt from text, shaped like the SDK's tool-call objects."""

    id: str
    function: _SalvagedFunction
    type: str = "function"

    @classmethod
    def build(cls, call_id: str, name: str, arguments: str) -> _SalvagedCall:
        return cls(id=call_id, function=_SalvagedFunction(name=name, arguments=arguments))


def _call_key(name: str, raw_arguments: str) -> str:
    """A stable identity for a tool call, so a repeat can be recognised.

    The arguments are hashed as sent, with whitespace between tokens removed,
    so ``{"m": 5}`` and ``{"m":5}`` count as the same call.
    """
    try:
        parsed = json.loads(raw_arguments or "{}")
        canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
    except json.JSONDecodeError:
        canonical = (raw_arguments or "").replace(" ", "")
    return f"{name}:{canonical}"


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
        if name == SUBMIT_TOOL:
            # The first line of a schema error is noise to a small model; the
            # shape it has to produce is what it needs.
            text = (
                "Error: the submission was not accepted. Send exactly one JSON object: "
                '{"items": [{"imo": "<IMO>", "reason": "<one short sentence>"}, ...]}. '
                f"Original error: {text.splitlines()[0]}"
            )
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
    submit_only = [tool for tool in tools if tool["function"]["name"] == SUBMIT_TOOL]
    if not submit_only:
        raise AgentStopped(f"the server offers no {SUBMIT_TOOL} tool")
    system = AGENT_SYSTEM_PROMPT.format(
        budget=budget,
        shortlist=2 * budget,
        max_tool_calls=max_tool_calls,
        explore_calls=max(1, max_tool_calls - COMMIT_RESERVE),
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": AGENT_TASK.format(budget=budget)},
    ]
    calls = 0
    reminded = False
    turn = 0
    committing = False
    refused = 0
    #: Times each (tool, arguments) pair has been called today.
    seen: dict[str, int] = {}
    while True:
        if not committing and calls >= max_tool_calls - COMMIT_RESERVE:
            committing = True
            logger.info("tool-call budget spent at %d calls: committing", calls)
            messages.append(
                {"role": "user", "content": COMMIT_NUDGE.format(budget=budget, findings="")}
            )
        turn += 1
        start = time.perf_counter()
        response = await client.chat.completions.create(
            messages=messages,  # type: ignore[arg-type]
            tools=submit_only if committing else tools,  # type: ignore[arg-type]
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
        tool_calls: list[Any] = [
            call for call in choice.message.tool_calls or [] if call.type == "function"
        ]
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
            salvaged = salvage_tool_call(content)
            if salvaged is not None:
                name, arguments = salvaged
                logger.info("salvaged a %s call written as text", name)
                tool_calls = [_SalvagedCall.build(f"salvaged-{turn}", name, arguments)]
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
        notes: list[str] = []
        for call in tool_calls:
            if not committing and calls >= max_tool_calls - COMMIT_RESERVE:
                # The reserve applies inside a turn too: a model that batches
                # its investigations must not spend the submission's call.
                committing = True
                notes.append(COMMIT_NUDGE.format(budget=budget, findings=""))
            name = call.function.name
            key = _call_key(name, call.function.arguments)
            if committing and name != SUBMIT_TOOL:
                # The commit phase offers one tool; anything else is refused
                # without spending the last call (OpenCode's "tools disabled"
                # message rather than an error). A model that keeps asking for
                # refused tools ends the day rather than looping.
                refused += 1
                if refused >= COMMIT_REFUSALS:
                    raise AgentStopped(
                        "the investigation budget was spent and the model kept calling "
                        f"other tools instead of {SUBMIT_TOOL}"
                    )
                text = f"Error: only {SUBMIT_TOOL} is available now. Submit the plan."
                messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
                continue
            if name != SUBMIT_TOOL and seen.get(key, 0) >= STUCK_REFUSE - 1:
                text = (
                    f"Error: you already called {name} with these arguments "
                    f"{seen[key]} times; the answer has not changed. "
                    "Look at a different hull, or submit the plan."
                )
                messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
                continue
            if calls == max_tool_calls:
                raise AgentStopped(
                    f"the cap of {max_tool_calls} tool calls was reached without a submitted plan"
                )
            calls += 1
            seen[key] = seen.get(key, 0) + 1
            text, ok = await execute_tool_call(session, name, call.function.arguments)
            if ok and seen[key] >= STUCK_WARN and name != SUBMIT_TOOL:
                notes.append(
                    f"You have already called {name} with these exact arguments "
                    f"{seen[key]} times; the answer will not change. "
                    "Look at a different hull, or submit the plan."
                )
            messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
            if ok and name == SUBMIT_TOOL:
                logger.info("plan submitted after %d model turns and %d tool calls", turn, calls)
                return
        # Tool results stay pure JSON so a client can parse them. The budget is
        # steering, so it rides in its own message, as Pi's steer queue does.
        if notes:
            messages.append({"role": "user", "content": "\n\n".join(notes)})
        if calls >= max(1, max_tool_calls - COMMIT_RESERVE - 2):
            left = max_tool_calls - COMMIT_RESERVE - calls
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"[budget: {calls} of {max_tool_calls} tool calls used; "
                        f"{max(left, 0)} left before only {SUBMIT_TOOL} remains]"
                    ),
                }
            )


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
