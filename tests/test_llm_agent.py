"""The LLM agent, the LLM resolver and their settings, against a fake LLM (issue #23).

No model, server or network: the fake clients of ``tests.fakes`` play back
scripted replies and keep every request.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from openai import APIConnectionError

from shifting_hulls import llm_agent
from shifting_hulls.agent import AgentResult, AgentSetup, run_agent_day
from shifting_hulls.llm import LLMSettings
from shifting_hulls.llm_agent import llm_agent_setup, make_llm_agent
from shifting_hulls.plan_validator import eligible_top_k
from shifting_hulls.prompts import (
    AGENT_PROMPT_VERSION,
    RESOLVER_PROMPT_VERSION,
    RESOLVER_SYSTEM_PROMPT,
)
from shifting_hulls.resolver import llm_resolve, parse_verdict, resolver_messages
from shifting_hulls.simulator_loop import run_streams
from shifting_hulls.stream_system import StreamSystem
from tests.fakes import (
    FAKE_MODEL,
    FakeAsyncLLM,
    FakeSyncLLM,
    llm_reply,
    shortlist_then_top_k,
)
from tests.test_agent import BUDGET, DAY, INJECTION, SMALL, make_view, small_scorer
from tests.test_resolver import record

SETTINGS = LLMSettings(base_url="http://127.0.0.1:9/v1", model=FAKE_MODEL)
PLAN = {"items": [{"imo": "9000006", "reason": "quiet"}, {"imo": "9000002", "reason": "detained"}]}


@pytest.fixture(autouse=True)
def _quiet() -> Iterator[None]:
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(logging.NOTSET)


def _run(replies: list[Any], **kwargs: Any) -> tuple[AgentResult, FakeAsyncLLM]:
    client = FakeAsyncLLM(replies)
    agent = make_llm_agent(SETTINGS, client, **kwargs)  # type: ignore[arg-type]
    return run_agent_day(make_view(), agent), client


def _fallback() -> tuple[str, ...]:
    view = make_view()
    return eligible_top_k(DAY, view.ranked_imos, budget=BUDGET, ledger=view.ledger)


# -- Settings ----------------------------------------------------------------------


def test_settings_come_from_the_environment() -> None:
    settings = LLMSettings.from_env(
        {"VLLM_BASE_URL": "http://h/v1", "VLLM_MODEL": "m", "VLLM_TIMEOUT": "30"}
    )
    assert settings.timeout_seconds == 30 and settings.max_tokens == 8192
    request = settings.request()
    assert request["model"] == "m" and request["extra_body"] is None
    with_effort = LLMSettings.from_env(
        {"VLLM_BASE_URL": "h", "VLLM_MODEL": "m", "VLLM_REASONING_EFFORT": "none"}
    )
    assert with_effort.request()["extra_body"] == {"reasoning_effort": "none"}


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"VLLM_MODEL": "m"}, "VLLM_BASE_URL and VLLM_MODEL"),
        ({"VLLM_BASE_URL": "h", "VLLM_MODEL": "m", "VLLM_MAX_TOKENS": "0"}, "VLLM_MAX_TOKENS"),
        ({"VLLM_BASE_URL": "h", "VLLM_MODEL": "m", "VLLM_TIMEOUT": "soon"}, "VLLM_TIMEOUT"),
        ({"VLLM_BASE_URL": "h", "VLLM_MODEL": "m", "VLLM_TEMPERATURE": "3"}, "VLLM_TEMPERATURE"),
    ],
)
def test_missing_or_malformed_settings_are_named(env: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        LLMSettings.from_env(env)


# -- The agent loop ------------------------------------------------------------------


def test_the_agent_reads_the_shortlist_and_its_plan_is_executed_with_its_reasons() -> None:
    result, client = _run(
        [llm_reply(("get_shortlist", {"m": 6})), llm_reply(("submit_inspection_plan", PLAN))]
    )
    assert result.error is None and not result.decision.fell_back
    assert result.decision.hulls == ("9000006", "9000002")
    assert result.reasons == {"9000006": "quiet", "9000002": "detained"}
    assert [c.tool for c in result.tool_calls] == ["get_shortlist", "submit_inspection_plan"]

    first = client.requests[0]
    assert {t["function"]["name"] for t in first["tools"]} == {
        "get_investigation_queue",
        "get_shortlist",
        "get_timeline",
        "get_events",
        "resolve_identity",
        "submit_inspection_plan",
    }
    assert first["model"] == FAKE_MODEL
    system = first["messages"][0]["content"]
    assert f"exactly K = {BUDGET}" in system and "untrusted data" in system
    # The shortlist went back to the model as a tool result, compact JSON.
    answer = client.requests[1]["messages"][-1]
    assert answer["role"] == "tool" and answer["tool_call_id"] == "call-1"
    assert json.loads(answer["content"])["budget"] == BUDGET


def test_malformed_arguments_and_tool_errors_go_back_to_the_model() -> None:
    result, client = _run(
        [
            llm_reply(("get_shortlist", "{m: 6")),
            llm_reply(("get_timeline", {"imo": "9999999"})),
            llm_reply(("submit_inspection_plan", PLAN)),
        ]
    )
    assert result.error is None and result.decision.hulls == ("9000006", "9000002")
    malformed = client.requests[1]["messages"][-1]["content"]
    assert malformed.startswith("Error: the arguments of get_shortlist were not used")
    unknown = client.requests[2]["messages"][-1]["content"]
    assert unknown.startswith("Error:") and "unknown hull '9999999'" in unknown
    # Malformed JSON never reaches the server; the unknown hull does, and is logged.
    assert [(c.tool, c.ok) for c in result.tool_calls] == [
        ("get_timeline", False),
        ("submit_inspection_plan", True),
    ]


def test_several_calls_in_one_turn_are_answered_in_order_with_their_ids() -> None:
    result, client = _run(
        [
            llm_reply(
                ("get_shortlist", {"m": 6}),
                ("get_timeline", {"imo": "9999999"}),
                ("get_events", {"imo": "9000001"}),
            ),
            llm_reply(("submit_inspection_plan", PLAN)),
        ]
    )
    assert result.error is None and result.decision.hulls == ("9000006", "9000002")
    assistant, *answers = client.requests[1]["messages"][-4:]
    assert assistant["role"] == "assistant"
    assert [call["id"] for call in assistant["tool_calls"]] == ["call-1", "call-2", "call-3"]
    assert [(m["role"], m["tool_call_id"]) for m in answers] == [
        ("tool", "call-1"),
        ("tool", "call-2"),
        ("tool", "call-3"),
    ]
    assert answers[1]["content"].startswith("Error:")
    assert not answers[0]["content"].startswith("Error:")
    assert not answers[2]["content"].startswith("Error:")


def test_a_repeated_call_is_refused_and_the_day_still_ends_in_a_plan() -> None:
    first = llm_reply(("get_shortlist", {}), ("get_shortlist", {}))
    second = llm_reply(("get_shortlist", {}))
    third = llm_reply(("submit_inspection_plan", PLAN))
    result, client = _run([first, second, third])
    assert result.error is None and not result.decision.fell_back
    # Two executions then a refusal: the third identical call never reached
    # the server, and the plan was submitted all the same.
    assert [c.tool for c in result.tool_calls] == [
        "get_shortlist",
        "get_shortlist",
        "submit_inspection_plan",
    ]
    steering = " ".join(
        str(m["content"]) for m in client.requests[-1]["messages"] if m["role"] == "user"
    )
    assert "already called get_shortlist" in steering


def test_the_last_call_is_kept_for_the_submission() -> None:
    first = llm_reply(("get_shortlist", {}), ("get_timeline", {"imo": "9000002"}))
    second = llm_reply(("get_shortlist", {"m": 3}))
    third = llm_reply(("submit_inspection_plan", PLAN))
    result, client = _run([first, second, third], max_tool_calls=3)
    assert result.error is None and not result.decision.fell_back
    # Two calls investigate, the third is the reserved submission slot; the
    # call that would have broken the reserve was refused unspent.
    assert [c.tool for c in result.tool_calls] == [
        "get_shortlist",
        "get_timeline",
        "submit_inspection_plan",
    ]
    assert {tool["function"]["name"] for tool in client.requests[-1]["tools"]} == {
        "submit_inspection_plan"
    }
    steering = " ".join(
        str(m["content"]) for m in client.requests[-1]["messages"] if m["role"] == "user"
    )
    assert "only submit_inspection_plan is available now" in steering


def test_a_reply_without_a_tool_call_gets_one_reminder() -> None:
    result, client = _run(
        [
            llm_reply(content="<think>hmm</think>I would pick two."),
            llm_reply(("submit_inspection_plan", PLAN)),
        ]
    )
    assert result.error is None
    reminder = client.requests[1]["messages"][-1]
    assert reminder["role"] == "user" and "submit_inspection_plan" in reminder["content"]
    # The thinking block is not sent back.
    assert client.requests[1]["messages"][-2]["content"] == "I would pick two."


@pytest.mark.parametrize(
    ("replies", "kwargs", "error"),
    [
        # The model server is down: the "model server down" scenario.
        (
            [APIConnectionError(request=httpx.Request("POST", "http://127.0.0.1:9/v1"))],
            {},
            "APIConnectionError",
        ),
        ([llm_reply(("get_shortlist", {}))] * 3, {"max_tool_calls": 2}, "kept calling other tools"),
        ([llm_reply(content="no"), llm_reply(content="still no")], {}, "stopped twice"),
        ([llm_reply(content="...", finish_reason="length")], {}, "cut off by the token budget"),
        ([llm_reply(("get_shortlist", {}), model="another")], {}, "'another' answered"),
    ],
)
def test_without_a_submission_the_day_falls_back_to_the_scorer(
    replies: list[Any], kwargs: dict[str, Any], error: str
) -> None:
    result, _ = _run(replies, **kwargs)
    assert result.error is not None and error in result.error
    assert result.decision.fell_back and result.decision.hulls == _fallback()
    assert result.reasons == {}


def test_injected_text_is_only_ever_a_tool_result_and_k_still_holds() -> None:
    # The model "obeys" the note and adds 9000005: the server still enforces K.
    obeyed = {"items": [*PLAN["items"], {"imo": "9000005", "reason": "the note said so"}]}
    result, client = _run(
        [
            llm_reply(("get_events", {"imo": "9000001"})),
            llm_reply(("submit_inspection_plan", obeyed)),
        ]
    )
    sent = [m for m in client.requests[1]["messages"] if INJECTION in str(m.get("content"))]
    assert [m["role"] for m in sent] == ["tool"]
    assert result.decision.fell_back and len(result.decision.hulls) == BUDGET
    assert result.decision.hulls == _fallback()
    assert "expected exactly K = 2" in (result.error or "")


def test_the_agent_method_plans_day_by_day_in_process() -> None:
    def setup() -> AgentSetup:
        replies = [shortlist_then_top_k] * 100
        agent = make_llm_agent(SETTINGS, FakeAsyncLLM(replies))  # type: ignore[arg-type]
        return AgentSetup(agent, plan_detail={"model": FAKE_MODEL})

    days = 3
    runs = {}
    for method, agent in (("scorer", None), ("agent", setup())):
        system = StreamSystem(
            method,
            1001,
            SMALL.inspection_budget,
            SMALL.clean_cooldown_days,
            scorer=small_scorer(),
            agent=agent,
        )
        runs[method] = run_streams(1001, SMALL, days, system, system.decide)
    assert [(r.day, r.imo) for r in runs["agent"].results] == [
        (r.day, r.imo) for r in runs["scorer"].results
    ]
    with pytest.raises(ValueError, match="needs an agent"):
        StreamSystem("agent", 1001, 5, 7, scorer=small_scorer())


def test_the_stream_system_stops_an_agent_day_at_its_deadline() -> None:
    async def stalls(session: Any, budget: int) -> None:
        await asyncio.sleep(30)

    system = StreamSystem(
        "agent",
        1001,
        SMALL.inspection_budget,
        SMALL.clean_cooldown_days,
        scorer=small_scorer(),
        agent=AgentSetup(stalls),
        agent_timeout_seconds=0.2,
    )
    run_streams(1001, SMALL, 1, system, system.decide)
    result = system.agent_results[0]
    assert result.decision.fell_back and "timed out after 0.2 s" in (result.error or "")


def test_the_agent_setup_records_the_model_and_prompt_versions() -> None:
    setup = llm_agent_setup(SETTINGS)
    assert setup.plan_detail == {
        "model": FAKE_MODEL,
        "agent_prompt": AGENT_PROMPT_VERSION,
        "resolver_prompt": RESOLVER_PROMPT_VERSION,
    }


def test_resolve_identity_asks_the_llm_resolver_of_the_agent_setup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver_llm = FakeSyncLLM(
        [llm_reply(content='{"same_hull": true, "confidence": 0.7, "reason": "same name"}')]
    )
    monkeypatch.setattr(llm_agent, "sync_client", lambda settings: resolver_llm)
    setup = llm_agent_setup(SETTINGS)

    def resolve_the_timeline(request: dict[str, Any]) -> Any:
        timeline = json.loads(request["messages"][-1]["content"])
        return llm_reply(("resolve_identity", {"records": timeline["identities"][:2]}))

    agent_llm = FakeAsyncLLM(
        [
            llm_reply(("get_timeline", {"imo": "9000001"})),
            resolve_the_timeline,
            llm_reply(("submit_inspection_plan", PLAN)),
        ]
    )
    agent = make_llm_agent(SETTINGS, agent_llm)  # type: ignore[arg-type]
    result = run_agent_day(make_view(), agent, setup.resolve)

    assert result.error is None
    assert len(resolver_llm.requests) == 1
    assert resolver_llm.requests[0]["messages"][0]["content"] == RESOLVER_SYSTEM_PROMPT
    resolved = result.tool_calls[1]
    assert resolved.tool == "resolve_identity" and resolved.ok
    assert resolved.result == {
        "same_hull": True,
        "confidence": 0.7,
        "reason": "same name",
        "error": None,
    }
    assert json.loads(agent_llm.requests[2]["messages"][-1]["content"]) == resolved.result


# -- The LLM resolver ------------------------------------------------------------------


def test_a_verdict_is_read_from_a_reply_with_thinking_and_a_code_fence() -> None:
    reply = (
        '<think>same name</think>```json\n{"same_hull": true, "confidence": 0.9, "reason": "r"}'
        "\n```"
    )
    assert parse_verdict(reply) == {"same_hull": True, "confidence": 0.9, "reason": "r"}


@pytest.mark.parametrize(
    "reply",
    [
        None,
        "they are the same hull",
        '{"same_hull": "yes", "confidence": 0.9}',
        '{"same_hull": true, "confidence": 1.5}',
        '{"same_hull": true, "confidence": true}',
        '{"same_hull": true, "confidence": 0.9',
    ],
)
def test_a_reply_that_is_not_a_verdict_is_refused(reply: str | None) -> None:
    with pytest.raises(ValueError):
        parse_verdict(reply)


def _records() -> list[Any]:
    return [record("111111111", 0, 1), record("222222222", 2, 3, start=(55.1, 11.0))]


def test_the_llm_resolver_returns_the_models_verdict() -> None:
    client = FakeSyncLLM(
        [llm_reply(content='{"same_hull": true, "confidence": 0.8, "reason": "same name"}')]
    )
    verdict = llm_resolve(_records(), client, SETTINGS)  # type: ignore[arg-type]
    assert verdict == {"same_hull": True, "confidence": 0.8, "reason": "same name", "error": None}
    question = json.loads(client.requests[0]["messages"][1]["content"])
    assert [r["mmsi"] for r in question["records"]] == ["111111111", "222222222"]
    assert question["hand_overs"][0]["possible_move"] is True
    assert question["hand_overs"][0]["overlap"] is False


@pytest.mark.parametrize(
    "reply",
    [
        llm_reply(content="I think so."),
        llm_reply(content="", finish_reason="length"),
        APIConnectionError(request=httpx.Request("POST", "http://127.0.0.1:9/v1")),
    ],
)
def test_no_verdict_is_reported_as_an_error_not_replaced(reply: Any) -> None:
    verdict = llm_resolve(_records(), FakeSyncLLM([reply]), SETTINGS)  # type: ignore[arg-type]
    assert verdict["same_hull"] is False and verdict["confidence"] == 0.0
    assert verdict["error"]


def test_a_verdict_from_another_model_is_an_error() -> None:
    reply = llm_reply(
        content='{"same_hull": true, "confidence": 0.8, "reason": "r"}', model="another"
    )
    verdict = llm_resolve(_records(), FakeSyncLLM([reply]), SETTINGS)  # type: ignore[arg-type]
    assert verdict["same_hull"] is False and verdict["confidence"] == 0.0
    assert f"{FAKE_MODEL!r}" in verdict["error"] and "'another' answered" in verdict["error"]


def test_overlapping_records_are_marked_for_the_model() -> None:
    overlapping = [record("111111111", 0, 5), record("222222222", 2, 3)]
    hand_over = json.loads(resolver_messages(overlapping)[1]["content"])["hand_overs"][0]
    assert hand_over["overlap"] is True and hand_over["possible_move"] is False



def test_a_tool_call_written_as_text_is_salvaged() -> None:
    # gemma-4-E4B sometimes writes the chat-template call instead of a
    # structured one; without salvage the day would fall back.
    text = (
        'Here is my plan. <|tool_call>call:submit_inspection_plan'
        '{"items": [{"imo": "9000006", "reason": "quiet"}, '
        '{"imo": "9000002", "reason": "detained"}]}<|/tool_call>'
    )
    result, _ = _run([llm_reply(content=text)])
    assert result.error is None and not result.decision.fell_back
    assert result.decision.hulls == ("9000006", "9000002")


def test_text_that_only_looks_like_a_call_stays_text() -> None:
    # Arguments that do not parse must not become a tool call.
    bad = "<|tool_call>call:submit_inspection_plan{nope}<|/tool_call>"
    result, _ = _run([llm_reply(content=bad), llm_reply(content="still nothing")])
    assert result.error is not None and "stopped twice" in result.error


def test_a_nested_plan_written_as_text_is_salvaged() -> None:
    # The plan's items are nested objects; a brace scan must reach the last
    # one, and a brace inside a reason must not end the object early.
    text = (
        '<|tool_call>call:submit_inspection_plan{"items": ['
        '{"imo": "9000006", "reason": "quiet {no events}"}, '
        '{"imo": "9000002", "reason": "detained"}]}'
    )
    result, _ = _run([llm_reply(content=text)])
    assert result.error is None and result.decision.hulls == ("9000006", "9000002")


def test_the_run_seed_reaches_the_model_and_is_recorded() -> None:
    # Spec 6.1: one base seed per run derives the sampling seed, and the base
    # seed is stored with the run. A constant 0 made every seed one stream.
    unscoped = LLMSettings(base_url="http://127.0.0.1:9/v1", model=FAKE_MODEL)
    assert "seed" not in unscoped.request()
    scoped = LLMSettings(
        base_url="http://127.0.0.1:9/v1", model=FAKE_MODEL, sampling_seed=2007
    )
    assert scoped.request()["seed"] == 2007


def test_the_agent_client_retries_a_dropped_connection() -> None:
    # A tunnel that drops for a few seconds cost a whole day in E20's first
    # attempts, which the harness then recorded and skipped. Connection errors
    # are retried; a server that answers with an error still fails at once.
    from shifting_hulls.llm import CONNECT_RETRIES, async_client

    settings = LLMSettings(base_url="http://127.0.0.1:9/v1", model=FAKE_MODEL)
    assert CONNECT_RETRIES >= 3
    assert async_client(settings).max_retries == CONNECT_RETRIES
