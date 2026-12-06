"""Smoke test for the shared local LLM served by vLLM.

Operationalises Week 1's done-when criterion in the Milestone 2 plan
("Base services start and the LLM answers"): send one trivial chat
completion to the configured vLLM endpoint and report whether it answered.

vLLM exposes an OpenAI-compatible API, so this just needs the ``openai``
client pointed at it. The project has no local GPU (see the implementation
plan's risk table), so in practice ``VLLM_BASE_URL`` points at a rented GPU
pod's public endpoint rather than localhost.

Usage:
    python -I scripts/llm/check_vllm.py

Reads VLLM_BASE_URL, VLLM_MODEL and VLLM_API_KEY from the environment
(see .env.example). Exits non-zero if the endpoint cannot be reached or
does not return a completion.

Some local "thinking" models (e.g. Qwen3.5 served through LM Studio) emit a
long reasoning trace before the actual answer by default - in one measured
case, 187 of 200 generated tokens were reasoning and the single-sentence
reply took 56 seconds. Set VLLM_REASONING_EFFORT=none to disable that for
servers that support the OpenAI reasoning_effort field (LM Studio does);
plain vLLM ignores the field if the model has no such mode.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from openai import APIConnectionError, APIStatusError, OpenAI

PROMPT = "Reply with exactly one word: ready."


def main() -> int:
    base_url = os.environ.get("VLLM_BASE_URL")
    model = os.environ.get("VLLM_MODEL")
    api_key = os.environ.get("VLLM_API_KEY", "not-needed-unless-the-server-requires-one")
    reasoning_effort = os.environ.get("VLLM_REASONING_EFFORT")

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
            max_tokens=16,
            temperature=0,
            extra_body=extra_body or None,
        )
    except (APIConnectionError, APIStatusError) as exc:
        print(f"FAIL: the LLM did not answer: {exc}", file=sys.stderr)
        return 1

    answer = response.choices[0].message.content
    print(f"PASS: the LLM answered: {answer!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
