"""Tool-calling smoke test for candidate LLMs (plan Section 3.2, Week 2 check).

The plan's agent tools are ``get_shortlist``, ``get_timeline``, ``get_events``,
``resolve_identity`` and ``submit_inspection_plan``. This exercises two of
them end to end - a simple read call and a structured, budget-constrained
write call - against a real OpenAI-compatible endpoint, and checks whether
the model's tool call is well-formed rather than just reading the model's
prose and guessing.

This is **not** a test of the real candidate models (Qwen3-14B / Ministral 3
14B per plan Section 4). It runs against whatever is configured in
VLLM_BASE_URL/VLLM_MODEL - during development, that is the free local
stand-ins (see README "Local LLM"), which are far smaller. Treat a pass here
as "the harness works and tool-calling is at least possible at this size,"
not as the model choice itself. Rerun this unchanged once a real candidate
is reachable.

Two modes. ``--mode named`` (the default) names the tool to call in each user
turn, so it tests tool *calling*. ``--mode unnamed`` only asks "How many hulls
are worth inspecting today?" and then lets the model carry on after the
shortlist without another user turn, so the model has to choose both tools
itself: that tests tool *choice*, is closer to the real agent, and is harder
for small models. ``--mode both`` runs one after the other.

Usage:
    VLLM_MODEL=qwen2.5-3b-instruct python -I scripts/llm/test_tool_calling.py
    VLLM_MODEL=qwen/qwen3-8b python -I scripts/llm/test_tool_calling.py --mode both
    VLLM_MODEL=qwen_qwen3.5-4b VLLM_REASONING_EFFORT=none \
        python -I scripts/llm/test_tool_calling.py --mode unnamed

Each request gives up after VLLM_CHECK_TIMEOUT seconds (default 60) with no
retry, so a stalled server fails the check quickly instead of hanging for the
SDK's default of ten minutes. Each reply is also capped at
VLLM_CHECK_MAX_TOKENS tokens (default 1024, shared with check_vllm.py: enough
for a thinking model to reason first), and a reply cut off by that cap
(``finish_reason == "length"``) or with neither text nor a tool call fails.
As in check_vllm.py, the check fails if the server says the reply came from a
model other than VLLM_MODEL: LM Studio answers any model name with whichever
model is loaded, so a typo would otherwise test the wrong model.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI

# ``python -I`` leaves this script's own folder off sys.path; put it back so
# the token budget is read the same way as in check_vllm.py.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_vllm import DEFAULT_MAX_TOKENS, parse_max_tokens  # noqa: E402

BUDGET = 3
MODES = {
    "named": "each user turn names the tool to call (tool calling)",
    "unnamed": "the question names no tool; the model must choose (tool choice)",
}
# Seconds the client waits for each request before giving up.
DEFAULT_TIMEOUT_SECONDS = 60.0

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_shortlist",
            "description": "Return the top-m hulls by risk score, highest risk first.",
            "parameters": {
                "type": "object",
                "properties": {
                    "m": {"type": "integer", "description": "How many hulls to return."}
                },
                "required": ["m"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_inspection_plan",
            "description": (
                "Submit today's inspection plan: exactly k hulls, each with one reason."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "hulls": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "imo": {"type": "string"},
                                "reason": {"type": "string"},
                            },
                            "required": ["imo", "reason"],
                        },
                    }
                },
                "required": ["hulls"],
            },
        },
    },
]

FAKE_SHORTLIST = [
    {"imo": "9300001", "score": 0.91},
    {"imo": "9300002", "score": 0.85},
    {"imo": "9300003", "score": 0.72},
    {"imo": "9300004", "score": 0.55},
    {"imo": "9300005", "score": 0.31},
]


class StepFailed(Exception):
    """A step of the exchange did not produce what the check needs."""


def parse_timeout(raw: str | None) -> float:
    """The per-request timeout from VLLM_CHECK_TIMEOUT; ValueError unless it is positive."""
    if raw is None or not raw.strip():
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"VLLM_CHECK_TIMEOUT must be a number of seconds, got {raw!r}") from None
    if not value > 0:
        raise ValueError(f"VLLM_CHECK_TIMEOUT must be more than 0 seconds, got {raw!r}")
    return value


def check_served_model(response: Any, requested: str, step: int) -> None:
    """Raise StepFailed if the server reports a different model than the one asked for."""
    if response.model != requested:
        raise StepFailed(
            f"step {step}: asked for model {requested!r} but the server answered with "
            f"{response.model!r}; set VLLM_MODEL to the model the server serves"
        )


def ask(client: Any, step: int, **request: Any) -> Any:
    """Send one chat request and check who answered.

    A timeout, an API error or a reply from another model raises StepFailed
    naming the step.
    """
    try:
        response = client.chat.completions.create(**request)
    except APITimeoutError:
        raise StepFailed(
            f"step {step}: the server did not answer before the client timeout "
            "(VLLM_CHECK_TIMEOUT); the server side is slow or stalled - the model may "
            "still be loading or generating - not this script"
        ) from None
    except APIConnectionError as exc:
        raise StepFailed(f"step {step}: could not reach the server: {exc}") from None
    except APIStatusError as exc:
        raise StepFailed(f"step {step}: the server returned an error: {exc}") from None
    check_served_model(response, request["model"], step)
    return response


def first_tool_call(response: Any) -> Any | None:
    """The first tool call of the reply, or None if the model answered in prose."""
    message = response.choices[0].message
    calls = message.tool_calls or []
    return calls[0] if calls else None


def check_finished(response: Any, step: int) -> None:
    """Raise StepFailed if the reply was cut off by the token cap or is empty."""
    choice = response.choices[0]
    if choice.finish_reason == "length":
        raise StepFailed(
            f"step {step}: the reply was cut off by the token budget "
            "(finish_reason='length'); raise VLLM_CHECK_MAX_TOKENS if the model "
            "is a thinking model"
        )
    content = choice.message.content
    if not choice.message.tool_calls and not (content and content.strip()):
        raise StepFailed(
            f"step {step}: the reply had neither text nor a tool call "
            f"(finish_reason={choice.finish_reason!r})"
        )


def check_shortlist_call(response: Any) -> tuple[Any, int]:
    """Step 1: the reply must call get_shortlist with a whole number m > 0.

    Returns the call and m, or raises StepFailed saying what was wrong.
    """
    check_finished(response, 1)
    call = first_tool_call(response)
    if call is None or call.function.name != "get_shortlist":
        raise StepFailed(f"step 1 did not call get_shortlist (got {call})")
    try:
        args = json.loads(call.function.arguments)
    except (json.JSONDecodeError, TypeError) as exc:
        raise StepFailed(f"step 1 arguments were not valid JSON: {exc}") from None
    m = args.get("m") if isinstance(args, dict) else None
    # bool is a subclass of int in Python, but {"m": true} is not a count.
    if not isinstance(m, int) or isinstance(m, bool) or m < 1:
        raise StepFailed(
            f"step 1 called get_shortlist with m={m!r}; m must be a whole number above 0 "
            f"(arguments: {call.function.arguments})"
        )
    return call, m


def check_shortlist_covers_budget(shortlist: list[dict[str, Any]], budget: int) -> None:
    """Step 1: the shortlist the model asked for must hold at least ``budget`` hulls.

    A smaller one leaves no valid plan (the plan needs ``budget`` distinct hulls
    from it), so fail here rather than push the model into repeating a hull.
    """
    if len(shortlist) < budget:
        raise StepFailed(
            f"step 1 asked for a shortlist of {len(shortlist)} hulls, fewer than the "
            f"budget of {budget}, so no plan of {budget} distinct hulls is possible"
        )


def check_plan_call(
    response: Any, shortlist: list[dict[str, Any]], budget: int
) -> list[dict[str, Any]]:
    """Step 2: the reply must submit exactly ``budget`` distinct, reasoned hulls from ``shortlist``.

    Returns the submitted hulls, or raises StepFailed saying what was wrong.
    """
    check_finished(response, 2)
    call = first_tool_call(response)
    if call is None or call.function.name != "submit_inspection_plan":
        raise StepFailed(f"step 2 did not call submit_inspection_plan (got {call})")

    try:
        args = json.loads(call.function.arguments)
        hulls = args["hulls"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise StepFailed(f"step 2 arguments were not well-formed: {exc}") from None

    known_imos = {h["imo"] for h in shortlist}
    if not isinstance(hulls, list) or len(hulls) != budget:
        count = len(hulls) if isinstance(hulls, list) else type(hulls).__name__
        raise StepFailed(f"asked for {budget} hulls, got {count}")
    if not all(isinstance(h, dict) and h.get("imo") in known_imos for h in hulls):
        raise StepFailed(f"plan references hulls outside the shortlist: {hulls}")
    if len({h["imo"] for h in hulls}) != budget:
        raise StepFailed(f"plan repeats a hull; asked for {budget} distinct hulls: {hulls}")
    if not all(h.get("reason") for h in hulls):
        raise StepFailed(f"at least one hull has no reason: {hulls}")
    return hulls


def opening_messages(mode: str) -> list[dict[str, Any]]:
    """The system and first user turn for a mode (see MODES)."""
    if mode == "named":
        return [
            {
                "role": "system",
                "content": (
                    f"You are a port-state-control inspection planner. Today's budget "
                    f"is K={BUDGET} hulls."
                ),
            },
            {
                "role": "user",
                "content": "Call get_shortlist to see the top 5 candidate hulls before deciding.",
            },
        ]
    if mode == "unnamed":
        return [
            {
                "role": "system",
                "content": (
                    f"You are a port-state-control inspection planner. Today's budget "
                    f"is K={BUDGET} hulls, and a plan uses the whole budget. Work "
                    "through the tools you are given: a plan counts only once it has "
                    "been submitted."
                ),
            },
            {"role": "user", "content": "How many hulls are worth inspecting today?"},
        ]
    raise ValueError(f"unknown mode {mode!r}; expected one of {', '.join(MODES)}")


def follow_up_message(mode: str) -> dict[str, Any] | None:
    """The user turn sent after the shortlist, or None to let the model carry on alone."""
    if mode == "named":
        return {
            "role": "user",
            "content": (
                f"Submit your inspection plan for exactly {BUDGET} hulls from that "
                "shortlist, each with a one-sentence reason, using submit_inspection_plan."
            ),
        }
    return None


def run(
    client: Any,
    model: str,
    extra_body: dict[str, Any],
    max_tokens: int = DEFAULT_MAX_TOKENS,
    mode: str = "named",
) -> bool:
    messages = opening_messages(mode)
    print(f"Mode {mode!r}: {MODES[mode]}")
    try:
        response = ask(
            client,
            1,
            model=model,
            messages=messages,
            tools=TOOLS,
            temperature=0,
            max_tokens=max_tokens,
            extra_body=extra_body,
        )
        call, m = check_shortlist_call(response)
        # The fake tool honours m, as the real one will: the plan must come from
        # the hulls actually returned.
        shortlist = FAKE_SHORTLIST[:m]
        check_shortlist_covers_budget(shortlist, BUDGET)
        print(f"  step 1 OK: called get_shortlist with {call.function.arguments}")

        # "" rather than None: valid either way per the OpenAI schema, but some
        # OpenAI-compatible servers reject a null assistant content.
        messages.append({"role": "assistant", "content": "", "tool_calls": [call.model_dump()]})
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call.id,
                "content": json.dumps(shortlist),
            }
        )
        follow_up = follow_up_message(mode)
        if follow_up is not None:
            messages.append(follow_up)
        response = ask(
            client,
            2,
            model=model,
            messages=messages,
            tools=TOOLS,
            temperature=0,
            max_tokens=max_tokens,
            extra_body=extra_body,
        )
        hulls = check_plan_call(response, shortlist, BUDGET)
    except StepFailed as exc:
        print(f"FAIL [{model}, {mode}]: {exc}")
        return False

    print(f"  step 2 OK: submitted {len(hulls)} hulls, each from the shortlist, each reasoned")
    print(f"PASS [{model}, {mode}]")
    return True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--mode",
        choices=[*MODES, "both"],
        default="named",
        help="named: each user turn names the tool to call (tests tool calling). "
        "unnamed: the user only asks the question and the model must choose the "
        "tools itself (tests tool choice; harder). both: run named then unnamed. "
        "Default: named.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    modes = list(MODES) if args.mode == "both" else [args.mode]
    base_url = os.environ.get("VLLM_BASE_URL")
    model = os.environ.get("VLLM_MODEL")
    api_key = os.environ.get("VLLM_API_KEY", "not-needed-unless-the-server-requires-one")
    reasoning_effort = os.environ.get("VLLM_REASONING_EFFORT")
    try:
        timeout = parse_timeout(os.environ.get("VLLM_CHECK_TIMEOUT"))
        max_tokens = parse_max_tokens(os.environ.get("VLLM_CHECK_MAX_TOKENS"))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if not base_url or not model:
        print("VLLM_BASE_URL and VLLM_MODEL must both be set", file=sys.stderr)
        return 2

    extra_body: dict[str, Any] = {}
    if reasoning_effort:
        extra_body["reasoning_effort"] = reasoning_effort

    # No retries: a retried timeout would triple the wait before the check fails.
    client = OpenAI(base_url=base_url, api_key=api_key, timeout=timeout, max_retries=0)
    # Run every requested mode, even after a failure, so one run reports both.
    results = [run(client, model, extra_body, max_tokens, mode) for mode in modes]
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
