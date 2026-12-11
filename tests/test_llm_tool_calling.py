"""Unit tests for scripts/llm/test_tool_calling.py, using scripted replies only.

No model, server or network is needed: the step checks are pure functions,
and run()/main() are driven with a fake OpenAI client that plays back
prepared replies and records what it was sent.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import APITimeoutError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "llm"))

import test_tool_calling as ttc  # noqa: E402

SHORTLIST = ttc.FAKE_SHORTLIST


def _call(name: str, arguments: Any, call_id: str = "call_1") -> SimpleNamespace:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    function = SimpleNamespace(name=name, arguments=raw)
    dump = {"id": call_id, "type": "function", "function": {"name": name, "arguments": raw}}
    return SimpleNamespace(id=call_id, function=function, model_dump=lambda: dump)


def _reply(
    tool_call: SimpleNamespace | None = None,
    content: str | None = None,
    finish_reason: str = "tool_calls",
    model: str = "stub",
) -> SimpleNamespace:
    message = SimpleNamespace(
        content=content, tool_calls=[tool_call] if tool_call is not None else None
    )
    choice = SimpleNamespace(message=message, finish_reason=finish_reason)
    return SimpleNamespace(model=model, choices=[choice])


def _plan(imos: list[str]) -> SimpleNamespace:
    hulls = [{"imo": imo, "reason": f"{imo} scores high."} for imo in imos]
    return _call("submit_inspection_plan", {"hulls": hulls}, call_id="call_2")


GOOD_STEP_1 = _reply(_call("get_shortlist", {"m": 5}))
GOOD_STEP_2 = _reply(_plan(["9300001", "9300002", "9300003"]))


class _FakeCompletions:
    """Plays back prepared replies in order and records every request."""

    def __init__(self, replies: list[Any]) -> None:
        self._replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _client(replies: list[Any]) -> tuple[SimpleNamespace, _FakeCompletions]:
    completions = _FakeCompletions(replies)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions)), completions


# --- step checks -------------------------------------------------------------


def test_a_shortlist_call_passes_step_1() -> None:
    call, m = ttc.check_shortlist_call(GOOD_STEP_1)
    assert call.function.name == "get_shortlist"
    assert m == 5


@pytest.mark.parametrize(
    "arguments",
    [
        {"m": "five"},
        {"m": "5"},
        {"m": -3},
        {"m": 0},
        {"m": 2.5},
        {"m": True},
        {"m": None},
        {},
        [5],
        "{not json",
    ],
)
def test_a_bad_m_fails_step_1(arguments: Any) -> None:
    reply = _reply(_call("get_shortlist", arguments))
    with pytest.raises(ttc.StepFailed, match="step 1"):
        ttc.check_shortlist_call(reply)


def test_prose_instead_of_a_tool_call_fails_step_1() -> None:
    with pytest.raises(ttc.StepFailed, match="did not call get_shortlist"):
        ttc.check_shortlist_call(_reply(content="Here are the hulls.", finish_reason="stop"))


def test_calling_the_wrong_tool_fails_step_1() -> None:
    with pytest.raises(ttc.StepFailed, match="did not call get_shortlist"):
        ttc.check_shortlist_call(GOOD_STEP_2)


def test_a_valid_plan_passes_step_2() -> None:
    hulls = ttc.check_plan_call(GOOD_STEP_2, SHORTLIST, 3)
    assert [h["imo"] for h in hulls] == ["9300001", "9300002", "9300003"]


def test_an_invented_imo_fails_step_2() -> None:
    reply = _reply(_plan(["9300001", "9300002", "9999999"]))
    with pytest.raises(ttc.StepFailed, match="outside the shortlist"):
        ttc.check_plan_call(reply, SHORTLIST, 3)


def test_the_wrong_number_of_hulls_fails_step_2() -> None:
    reply = _reply(_plan(["9300001", "9300002"]))
    with pytest.raises(ttc.StepFailed, match="asked for 3 hulls, got 2"):
        ttc.check_plan_call(reply, SHORTLIST, 3)


@pytest.mark.parametrize(
    "imos", [["9300001", "9300001", "9300001"], ["9300001", "9300002", "9300001"]]
)
def test_a_repeated_hull_fails_step_2(imos: list[str]) -> None:
    with pytest.raises(ttc.StepFailed, match="repeats a hull"):
        ttc.check_plan_call(_reply(_plan(imos)), SHORTLIST, 3)


def test_a_hull_without_a_reason_fails_step_2() -> None:
    hulls = [{"imo": "9300001", "reason": "x"}, {"imo": "9300002", "reason": "y"}]
    hulls.append({"imo": "9300003", "reason": ""})
    reply = _reply(_call("submit_inspection_plan", {"hulls": hulls}))
    with pytest.raises(ttc.StepFailed, match="no reason"):
        ttc.check_plan_call(reply, SHORTLIST, 3)


@pytest.mark.parametrize("arguments", ["{not json", "{}", '{"hulls": 3}'])
def test_malformed_plan_arguments_fail_step_2(arguments: str) -> None:
    reply = _reply(_call("submit_inspection_plan", arguments))
    with pytest.raises(ttc.StepFailed):
        ttc.check_plan_call(reply, SHORTLIST, 3)


# --- the whole exchange ------------------------------------------------------


def test_a_valid_exchange_passes(capsys: pytest.CaptureFixture[str]) -> None:
    client, completions = _client([GOOD_STEP_1, GOOD_STEP_2])
    assert ttc.run(client, "stub", {}) is True
    assert "PASS [stub, named]" in capsys.readouterr().out
    replayed = completions.requests[1]["messages"]
    assert replayed[2]["role"] == "assistant"
    assert replayed[2]["content"] == ""
    assert replayed[2]["tool_calls"][0]["id"] == "call_1"
    assert replayed[3] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": json.dumps(SHORTLIST),
    }


def test_an_invented_imo_fails_the_exchange(capsys: pytest.CaptureFixture[str]) -> None:
    bad_plan = _reply(_plan(["9300001", "9300002", "1234567"]))
    client, _ = _client([GOOD_STEP_1, bad_plan])
    assert ttc.run(client, "stub", {}) is False
    assert "outside the shortlist" in capsys.readouterr().out


# --- client timeout ----------------------------------------------------------


def _timeout_error() -> Exception:
    return APITimeoutError(request=httpx.Request("POST", "http://127.0.0.1:9/v1"))


def test_a_timeout_fails_with_a_message_naming_the_slow_side(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client, _ = _client([GOOD_STEP_1, _timeout_error()])
    assert ttc.run(client, "stub", {}) is False
    out = capsys.readouterr().out
    assert "step 2" in out and "server side is slow" in out


@pytest.mark.parametrize("raw", [None, "", "  "])
def test_an_unset_timeout_uses_the_default(raw: str | None) -> None:
    assert ttc.parse_timeout(raw) == ttc.DEFAULT_TIMEOUT_SECONDS


def test_a_timeout_can_be_configured() -> None:
    assert ttc.parse_timeout("7.5") == 7.5


@pytest.mark.parametrize("raw", ["soon", "0", "-1", "nan"])
def test_a_timeout_that_is_not_positive_is_rejected(raw: str) -> None:
    with pytest.raises(ValueError, match="VLLM_CHECK_TIMEOUT"):
        ttc.parse_timeout(raw)


def test_main_builds_the_client_with_the_timeout_and_no_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _client([GOOD_STEP_1, GOOD_STEP_2])
    seen: dict[str, Any] = {}

    def fake_openai(**kwargs: Any) -> SimpleNamespace:
        seen.update(kwargs)
        return client

    monkeypatch.setattr(ttc, "OpenAI", fake_openai)
    monkeypatch.setenv("VLLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VLLM_MODEL", "stub")
    monkeypatch.setenv("VLLM_CHECK_TIMEOUT", "12")
    monkeypatch.delenv("VLLM_REASONING_EFFORT", raising=False)
    assert ttc.main([]) == 0
    assert seen["timeout"] == 12.0 and seen["max_retries"] == 0


def test_a_bad_m_fails_the_exchange_before_step_2(capsys: pytest.CaptureFixture[str]) -> None:
    client, completions = _client([_reply(_call("get_shortlist", {"m": -3})), GOOD_STEP_2])
    assert ttc.run(client, "stub", {}) is False
    assert "m=-3" in capsys.readouterr().out
    assert len(completions.requests) == 1


def test_the_tool_returns_only_the_top_m_hulls() -> None:
    plan = _reply(_plan(["9300001", "9300002", "9300004"]))
    client, completions = _client([_reply(_call("get_shortlist", {"m": 3})), plan])
    # 9300004 is fourth-best overall but was not in the top 3 the tool returned.
    assert ttc.run(client, "stub", {}) is False
    tool_reply = completions.requests[1]["messages"][3]
    assert json.loads(tool_reply["content"]) == SHORTLIST[:3]


@pytest.mark.parametrize("mode", ["named", "unnamed"])
def test_a_shortlist_smaller_than_the_budget_fails_before_step_2(
    mode: str, capsys: pytest.CaptureFixture[str]
) -> None:
    client, completions = _client([_reply(_call("get_shortlist", {"m": 2})), GOOD_STEP_2])
    assert ttc.run(client, "stub", {}, mode=mode) is False
    assert "fewer than the budget of 3" in capsys.readouterr().out
    assert len(completions.requests) == 1


# --- token budget ------------------------------------------------------------


def test_a_reply_cut_off_by_the_token_budget_fails() -> None:
    # A thinking model that spends the whole budget reasoning returns no call.
    with pytest.raises(ttc.StepFailed, match="cut off by the token budget"):
        ttc.check_shortlist_call(_reply(finish_reason="length"))


def test_a_truncated_reply_fails_even_with_a_tool_call() -> None:
    reply = _reply(_plan(["9300001", "9300002", "9300003"]), finish_reason="length")
    with pytest.raises(ttc.StepFailed, match="step 2: the reply was cut off"):
        ttc.check_plan_call(reply, SHORTLIST, 3)


@pytest.mark.parametrize("content", [None, "", "  \n"])
def test_an_empty_reply_fails(content: str | None) -> None:
    with pytest.raises(ttc.StepFailed, match="neither text nor a tool call"):
        ttc.check_shortlist_call(_reply(content=content, finish_reason="stop"))


def test_main_sends_the_token_budget_on_both_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    client, completions = _client([GOOD_STEP_1, GOOD_STEP_2])
    monkeypatch.setattr(ttc, "OpenAI", lambda **_: client)
    monkeypatch.setenv("VLLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VLLM_MODEL", "stub")
    monkeypatch.setenv("VLLM_CHECK_MAX_TOKENS", "300")
    assert ttc.main([]) == 0
    assert [r["max_tokens"] for r in completions.requests] == [300, 300]


def test_main_uses_the_shared_default_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    client, completions = _client([GOOD_STEP_1, GOOD_STEP_2])
    monkeypatch.setattr(ttc, "OpenAI", lambda **_: client)
    monkeypatch.setenv("VLLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VLLM_MODEL", "stub")
    monkeypatch.delenv("VLLM_CHECK_MAX_TOKENS", raising=False)
    assert ttc.main([]) == 0
    assert completions.requests[0]["max_tokens"] == 1024


def test_main_rejects_a_bad_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("VLLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VLLM_MODEL", "stub")
    monkeypatch.setenv("VLLM_CHECK_MAX_TOKENS", "lots")
    assert ttc.main([]) == 2
    assert "VLLM_CHECK_MAX_TOKENS" in capsys.readouterr().err


# --- served model ------------------------------------------------------------


def test_the_requested_model_passes_the_model_check() -> None:
    ttc.check_served_model(_reply(model="qwen/qwen3-8b"), "qwen/qwen3-8b", 1)


def test_a_reply_from_another_model_fails(capsys: pytest.CaptureFixture[str]) -> None:
    # LM Studio answers an unknown model name with whatever model is loaded.
    other = _reply(_call("get_shortlist", {"m": 5}), model="qwen/qwen3-8b")
    client, completions = _client([other, GOOD_STEP_2])
    assert ttc.run(client, "stub", {}) is False
    out = capsys.readouterr().out
    assert "'stub'" in out and "'qwen/qwen3-8b'" in out
    assert len(completions.requests) == 1


# --- tool choice (unnamed mode) ----------------------------------------------


def _user_turns(request: dict[str, Any]) -> list[str]:
    return [m["content"] for m in request["messages"] if m["role"] in ("system", "user")]


def test_unnamed_mode_never_names_a_tool() -> None:
    client, completions = _client([GOOD_STEP_1, GOOD_STEP_2])
    assert ttc.run(client, "stub", {}, mode="unnamed") is True
    tool_names = [t["function"]["name"] for t in ttc.TOOLS]
    for request in completions.requests:
        for text in _user_turns(request):
            assert not any(name in text for name in tool_names), text


def test_unnamed_mode_lets_the_model_carry_on_after_the_shortlist() -> None:
    client, completions = _client([GOOD_STEP_1, GOOD_STEP_2])
    assert ttc.run(client, "stub", {}, mode="unnamed") is True
    # The second request ends with the tool result, not a new user turn.
    assert completions.requests[1]["messages"][-1]["role"] == "tool"


def test_named_mode_names_the_tools() -> None:
    client, completions = _client([GOOD_STEP_1, GOOD_STEP_2])
    assert ttc.run(client, "stub", {}, mode="named") is True
    assert "get_shortlist" in _user_turns(completions.requests[0])[-1]
    assert "submit_inspection_plan" in completions.requests[1]["messages"][-1]["content"]


def test_a_model_that_answers_in_prose_fails_unnamed_mode(
    capsys: pytest.CaptureFixture[str],
) -> None:
    prose = _reply(content="Probably three hulls are worth inspecting.", finish_reason="stop")
    client, _ = _client([prose])
    assert ttc.run(client, "stub", {}, mode="unnamed") is False
    assert "FAIL [stub, unnamed]: step 1 did not call get_shortlist" in capsys.readouterr().out


def test_an_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown mode"):
        ttc.opening_messages("guess")


def test_both_modes_run_and_any_failure_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prose = _reply(content="Three.", finish_reason="stop")
    client, completions = _client([GOOD_STEP_1, GOOD_STEP_2, prose])
    monkeypatch.setattr(ttc, "OpenAI", lambda **_: client)
    monkeypatch.setenv("VLLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("VLLM_MODEL", "stub")
    assert ttc.main(["--mode", "both"]) == 1
    out = capsys.readouterr().out
    assert "PASS [stub, named]" in out and "FAIL [stub, unnamed]" in out
    assert len(completions.requests) == 3
