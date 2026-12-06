"""Unit tests for the response shaping in scripts/llm/serve_local.py.

Needs neither torch, transformers nor fastapi: the module imports them only
inside create_app(), and these tests use a fake tokenizer.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "llm"))

import serve_local  # noqa: E402


class _FakeTokenizer:
    """One token per word, plus three for the chat template's markers."""

    def apply_chat_template(
        self,
        messages: list[dict[str, Any]],
        add_generation_prompt: bool,
        tokenize: bool,
        return_dict: bool,
    ) -> list[int]:
        assert add_generation_prompt and tokenize and not return_dict
        words = sum(len(m["content"].split()) for m in messages)
        return list(range(words + 3))

    def encode(self, text: str, add_special_tokens: bool) -> list[int]:
        assert not add_special_tokens
        return list(range(len(text.split())))


def test_importing_the_module_loads_no_model_libraries() -> None:
    assert "transformers" not in sys.modules
    assert "torch" not in sys.modules


def test_count_tokens_uses_the_chat_template_and_the_reply() -> None:
    messages = [{"role": "user", "content": "Reply with exactly one word: ready."}]
    assert serve_local.count_tokens(_FakeTokenizer(), messages, "ready") == (9, 1)


def test_response_reports_real_usage() -> None:
    body = serve_local.completion_response("m", "ready", 9, 1, max_new_tokens=64)
    assert body["usage"] == {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10}
    assert body["model"] == "m"
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "ready"}


def test_response_finishes_with_stop_inside_the_budget() -> None:
    body = serve_local.completion_response("m", "ready", 9, 1, max_new_tokens=64)
    assert body["choices"][0]["finish_reason"] == "stop"


def test_response_finishes_with_length_when_the_budget_is_used_up() -> None:
    body = serve_local.completion_response("m", "a b c d", 9, 4, max_new_tokens=4)
    assert body["choices"][0]["finish_reason"] == "length"
