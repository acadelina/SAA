"""Settings and clients for the shared local LLM (plan Section 4).

The decision agent and the identity resolver talk to one OpenAI-compatible
server: vLLM in the plan, LM Studio during development (see README "Local
LLM"). :class:`LLMSettings` reads where it is from the environment:

* ``VLLM_BASE_URL`` and ``VLLM_MODEL`` (required);
* ``VLLM_API_KEY`` (a placeholder unless the server was started with a key);
* ``VLLM_REASONING_EFFORT`` (sent as the OpenAI ``reasoning_effort`` field
  when set; leave it unset for ``qwen/qwen3-8b``, which needs its reasoning
  to choose tools on its own);
* ``VLLM_MAX_TOKENS``, the most tokens one reply may use (default 8192:
  qwen3-8b reasoned for up to about 3,600 tokens before submitting a plan of
  20 hulls with reasons);
* ``VLLM_TIMEOUT``, seconds one request may take before it fails (default
  120, no retry);
* ``VLLM_TEMPERATURE`` (default 0.6, Qwen3's recommended value with
  reasoning on: at 0, qwen3-8b sometimes repeats itself in its reasoning
  until the token budget runs out). Every request also sends ``seed`` 0, so a
  server that honours it answers the same request the same way.

The parsing helpers are shared with ``scripts/llm/check_vllm.py`` and
``scripts/llm/test_tool_calling.py``, whose own token budget and timeout are
``VLLM_CHECK_MAX_TOKENS`` and ``VLLM_CHECK_TIMEOUT``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI, OpenAI

DEFAULT_API_KEY = "not-needed-unless-the-server-requires-one"
DEFAULT_MAX_TOKENS = 8192
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_TEMPERATURE = 0.6

# Some servers return a thinking model's reasoning inline, as
# <think>...</think> before the reply, instead of in a separate field.
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def strip_thinking(content: str | None) -> str:
    """``content`` without its ``<think>`` blocks, stripped; ``""`` for no content."""
    return _THINK_BLOCK.sub(" ", content or "").strip()


def parse_positive_int(name: str, raw: str | None, default: int) -> int:
    """The whole number in the variable ``name``; ``default`` if it is unset or blank."""
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be a whole number, got {raw!r}") from None
    if value < 1:
        raise ValueError(f"{name} must be at least 1, got {value}")
    return value


def parse_positive_seconds(name: str, raw: str | None, default: float) -> float:
    """The number of seconds in the variable ``name``; ``default`` if it is unset or blank."""
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds, got {raw!r}") from None
    if not value > 0:
        raise ValueError(f"{name} must be more than 0 seconds, got {raw!r}")
    return value


def parse_temperature(raw: str | None) -> float:
    """The sampling temperature in ``VLLM_TEMPERATURE``, from 0 to 2."""
    if raw is None or not raw.strip():
        return DEFAULT_TEMPERATURE
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"VLLM_TEMPERATURE must be a number, got {raw!r}") from None
    if not 0 <= value <= 2:
        raise ValueError(f"VLLM_TEMPERATURE must be from 0 to 2, got {raw!r}")
    return value


@dataclass(frozen=True)
class LLMSettings:
    """Where the shared LLM is served and how each request is made."""

    base_url: str
    model: str
    api_key: str = DEFAULT_API_KEY
    reasoning_effort: str | None = None
    max_tokens: int = DEFAULT_MAX_TOKENS
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    temperature: float = DEFAULT_TEMPERATURE
    #: The run's base seed, sent as the sampling seed of every request so the
    #: model's own sampling varies with the run (spec 6.1). ``None`` sends none.
    sampling_seed: int | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> LLMSettings:
        """Read the settings; ``ValueError`` names a missing or malformed variable."""
        base_url = env.get("VLLM_BASE_URL", "").strip()
        model = env.get("VLLM_MODEL", "").strip()
        if not base_url or not model:
            raise ValueError(
                "VLLM_BASE_URL and VLLM_MODEL must both be set "
                "(copy .env.example to .env and fill them in, or export them)"
            )
        return cls(
            base_url=base_url,
            model=model,
            api_key=env.get("VLLM_API_KEY") or DEFAULT_API_KEY,
            reasoning_effort=env.get("VLLM_REASONING_EFFORT") or None,
            max_tokens=parse_positive_int(
                "VLLM_MAX_TOKENS", env.get("VLLM_MAX_TOKENS"), DEFAULT_MAX_TOKENS
            ),
            timeout_seconds=parse_positive_seconds(
                "VLLM_TIMEOUT", env.get("VLLM_TIMEOUT"), DEFAULT_TIMEOUT_SECONDS
            ),
            temperature=parse_temperature(env.get("VLLM_TEMPERATURE")),
        )

    def request(self) -> dict[str, Any]:
        """The arguments every chat request of the system sends, besides its messages."""
        extra_body = {"reasoning_effort": self.reasoning_effort} if self.reasoning_effort else None
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "extra_body": extra_body,
        }
        if self.sampling_seed is not None:
            request["seed"] = self.sampling_seed
        return request


#: How many times a request that never reached the model is retried. Only
#: connection failures are retried, never a refusal from a server that
#: answered: a retry of those would hide a real problem behind a plausible
#: answer, and a dropped tunnel is exactly the case this covers.
CONNECT_RETRIES = 5


def async_client(settings: LLMSettings) -> AsyncOpenAI:
    """An async client for the agent: one request at a time, connection retries.

    A tunnel that drops for a few seconds used to cost the whole day, which the
    harness recorded as a fallback and a rerun then skipped (E20's first two
    attempts). The OpenAI client retries only connection errors and 408/409/429
    by default; five retries with its exponential backoff covers a tunnel
    restart, and a server that answers with an error still fails at once.
    """
    return AsyncOpenAI(
        base_url=settings.base_url,
        api_key=settings.api_key,
        timeout=settings.timeout_seconds,
        max_retries=CONNECT_RETRIES,
    )


def sync_client(settings: LLMSettings) -> OpenAI:
    """A client for the resolver, which runs inside a synchronous tool: no retry."""
    return OpenAI(
        base_url=settings.base_url,
        api_key=settings.api_key,
        timeout=settings.timeout_seconds,
        max_retries=0,
    )
