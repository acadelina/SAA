"""Unit tests for scripts/llm/check_vllm.py, using stubbed replies only.

No model, server or network is needed: the answer check is a pure
function, and main() is driven with a fake OpenAI client.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "llm"))

import check_vllm  # noqa: E402


def test_truncated_reply_with_no_content_fails() -> None:
    # What a thinking model returns when reasoning uses up the whole budget.
    assert check_vllm.check_answer(None, "length") is not None


def test_truncated_reply_with_partial_text_fails() -> None:
    assert check_vllm.check_answer("rea", "length") is not None


@pytest.mark.parametrize("content", [None, "", "   \n"])
def test_empty_reply_fails(content: str | None) -> None:
    assert check_vllm.check_answer(content, "stop") is not None


@pytest.mark.parametrize(
    "content",
    [
        "ready",
        "Ready.",
        "  READY!\n",
        "**Ready**",
        '"ready"',
        "<think>\nThe user wants one word.\n</think>\n\nReady.",
    ],
)
def test_the_expected_word_passes(content: str) -> None:
    assert check_vllm.check_answer(content, "stop") is None


@pytest.mark.parametrize(
    "content",
    [
        "I cannot help with that.",
        "I am ready",
        "Ready, set, go",
        "steady",
        "<think>ready</think>",
        "<think>ready</think> not yet",
    ],
)
def test_anything_but_the_expected_word_fails(content: str) -> None:
    assert check_vllm.check_answer(content, "stop") is not None


class _FakeCompletions:
    """Answers like a server; by default it reports the model it was asked for."""

    def __init__(
        self, content: str | None, finish_reason: str, served_model: str | None = None
    ) -> None:
        self._content = content
        self._finish_reason = finish_reason
        self._served_model = served_model
        self.kwargs: dict[str, Any] = {}

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.kwargs = kwargs
        message = SimpleNamespace(content=self._content)
        choice = SimpleNamespace(message=message, finish_reason=self._finish_reason)
        served = self._served_model or kwargs["model"]
        return SimpleNamespace(model=served, choices=[choice])


def _run_main(
    monkeypatch: pytest.MonkeyPatch,
    content: str | None,
    finish_reason: str,
    served_model: str | None = None,
) -> tuple[int, _FakeCompletions]:
    completions = _FakeCompletions(content, finish_reason, served_model)
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(check_vllm, "OpenAI", lambda **_: fake_client)
    monkeypatch.setenv("VLLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VLLM_MODEL", "stub")
    monkeypatch.delenv("VLLM_CHECK_MAX_TOKENS", raising=False)
    monkeypatch.delenv("VLLM_REASONING_EFFORT", raising=False)
    return check_vllm.main(), completions


def test_main_exits_non_zero_on_length_with_null_content(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = _run_main(monkeypatch, None, "length")
    assert code == 1
    assert "FAIL" in capsys.readouterr().err


def test_main_passes_on_a_finished_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, completions = _run_main(monkeypatch, "ready", "stop")
    assert code == 0
    out = capsys.readouterr().out
    assert "PASS" in out
    assert "'stub'" in out
    assert completions.kwargs["max_tokens"] == check_vllm.DEFAULT_MAX_TOKENS


def test_main_reads_the_token_budget_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    completions = _FakeCompletions("ready", "stop")
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(check_vllm, "OpenAI", lambda **_: fake_client)
    monkeypatch.setenv("VLLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VLLM_MODEL", "stub")
    monkeypatch.setenv("VLLM_CHECK_MAX_TOKENS", "32")
    assert check_vllm.main() == 0
    assert completions.kwargs["max_tokens"] == 32


def test_main_exits_non_zero_on_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    code, _ = _run_main(monkeypatch, "I cannot help with that.", "stop")
    assert code == 1


def test_main_exits_non_zero_when_another_model_answers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # LM Studio answers an unknown model name with whatever model is loaded.
    code, _ = _run_main(monkeypatch, "ready", "stop", served_model="qwen/qwen3-8b")
    assert code == 1
    err = capsys.readouterr().err
    assert "'stub'" in err and "'qwen/qwen3-8b'" in err


@pytest.mark.parametrize("raw", [None, "", "  "])
def test_an_unset_budget_uses_the_default(raw: str | None) -> None:
    assert check_vllm.parse_max_tokens(raw) == check_vllm.DEFAULT_MAX_TOKENS


@pytest.mark.parametrize("raw", ["abc", "1.5", "0", "-16"])
def test_a_budget_that_is_not_a_positive_integer_is_rejected(raw: str) -> None:
    with pytest.raises(ValueError, match="VLLM_CHECK_MAX_TOKENS"):
        check_vllm.parse_max_tokens(raw)


def test_main_exits_with_a_message_on_a_bad_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("VLLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VLLM_MODEL", "stub")
    monkeypatch.setenv("VLLM_CHECK_MAX_TOKENS", "lots")
    assert check_vllm.main() == 2
    assert "VLLM_CHECK_MAX_TOKENS must be a whole number" in capsys.readouterr().err
