"""Smoke test for the shared local LLM served by vLLM.

Operationalises Week 1's done-when criterion in the Milestone 2 plan
("Base services start and the LLM answers"): send one trivial chat
completion to the configured vLLM endpoint and report whether it answered.

vLLM exposes an OpenAI-compatible API, so this just needs the ``openai``
client pointed at it. ``VLLM_BASE_URL`` points at a local GPU server or at a
rented GPU pod's public endpoint; for development it can also point at LM
Studio, which serves the same API (see README.md).

Usage:
    python -I scripts/llm/check_vllm.py

Reads VLLM_BASE_URL, VLLM_MODEL and VLLM_API_KEY from the environment
(see .env.example). Exits non-zero if the endpoint cannot be reached, or if
it answers with no text or runs out of tokens before finishing
(``finish_reason == "length"``), or if the reply is anything other than the
one word asked for, or if the server says the reply came from a different
model than VLLM_MODEL (LM Studio answers any model name with whichever model
is loaded). VLLM_CHECK_MAX_TOKENS sets the token budget
(default 1024, enough for a thinking model to reason and then answer).

Some local "thinking" models (e.g. Qwen3.5 served through LM Studio) emit a
long reasoning trace before the actual answer by default - in one measured
case, 187 of 200 generated tokens were reasoning and the single-sentence
reply took 56 seconds. Set VLLM_REASONING_EFFORT=none to disable that for
servers that support the OpenAI reasoning_effort field (LM Studio does);
plain vLLM ignores the field if the model has no such mode.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any

from openai import APIConnectionError, APIStatusError, OpenAI

EXPECTED_WORD = "ready"
PROMPT = f"Reply with exactly one word: {EXPECTED_WORD}."
# Thinking models spend their budget on reasoning first: Qwen3 used about
# 190 tokens before a one-word reply, so 16 tokens always truncated.
DEFAULT_MAX_TOKENS = 1024

# Some servers return the reasoning inline as <think>...</think> before the
# reply instead of in a separate field.
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def reply_words(content: str) -> list[str]:
    """The reply's words, lower-cased, without thinking blocks or punctuation."""
    return re.findall(r"[a-z]+", _THINK_BLOCK.sub(" ", content).lower())


def check_answer(content: str | None, finish_reason: str | None) -> str | None:
    """Return why the reply does not count as an answer, or None if it does."""
    if finish_reason == "length":
        return f"the reply was cut off by the token budget (finish_reason={finish_reason!r})"
    if not content or not content.strip():
        return f"the reply had no text (finish_reason={finish_reason!r})"
    words = reply_words(content)
    if not words:
        return "the reply had no text outside its thinking block"
    if words != [EXPECTED_WORD]:
        return f"expected exactly the word {EXPECTED_WORD!r}, got {' '.join(words)!r}"
    return None


def parse_max_tokens(raw: str | None) -> int:
    """The token budget from VLLM_CHECK_MAX_TOKENS; ValueError if it is not a positive integer."""
    if raw is None or not raw.strip():
        return DEFAULT_MAX_TOKENS
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"VLLM_CHECK_MAX_TOKENS must be a whole number, got {raw!r}") from None
    if value < 1:
        raise ValueError(f"VLLM_CHECK_MAX_TOKENS must be at least 1, got {value}")
    return value


def main() -> int:
    base_url = os.environ.get("VLLM_BASE_URL")
    model = os.environ.get("VLLM_MODEL")
    api_key = os.environ.get("VLLM_API_KEY", "not-needed-unless-the-server-requires-one")
    reasoning_effort = os.environ.get("VLLM_REASONING_EFFORT")
    try:
        max_tokens = parse_max_tokens(os.environ.get("VLLM_CHECK_MAX_TOKENS"))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    if not base_url or not model:
        print(
            "VLLM_BASE_URL and VLLM_MODEL must both be set "
            "(copy .env.example to .env and fill them in, or export them)",
            file=sys.stderr,
        )
        return 2

    extra_body: dict[str, Any] = {}
    if reasoning_effort:
        extra_body["reasoning_effort"] = reasoning_effort

    client = OpenAI(base_url=base_url, api_key=api_key)
    print(f"Sending a test prompt to {model!r} at {base_url} ...")
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": PROMPT}],
            max_tokens=max_tokens,
            temperature=0,
            extra_body=extra_body or None,
        )
    except (APIConnectionError, APIStatusError) as exc:
        print(f"FAIL: the LLM did not answer: {exc}", file=sys.stderr)
        return 1

    # vLLM echoes the served model name; LM Studio silently substitutes the
    # loaded model for an unknown one, so a typo in VLLM_MODEL would pass.
    if response.model != model:
        print(
            f"FAIL: asked for model {model!r} but the server answered with "
            f"{response.model!r}; set VLLM_MODEL to the model the server serves",
            file=sys.stderr,
        )
        return 1

    choice = response.choices[0]
    answer = choice.message.content
    problem = check_answer(answer, choice.finish_reason)
    if problem is not None:
        print(f"FAIL: no usable answer: {problem}; got {answer!r}", file=sys.stderr)
        return 1
    print(f"PASS: {response.model!r} answered: {answer!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
