"""The scenario switches of plan Section 6: load, late data, injection, model server down."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from shifting_hulls.agent import STUB_AGENT, run_agent_day, setup_for_day, unreachable_agent
from shifting_hulls.simulator_compliance import INJECTION_TEXT
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_loop import RecordingPublisher, StreamRun, run_streams
from shifting_hulls.simulator_world import SimulatedWorld
from tests.test_agent import BUDGET, make_view

SMALL: dict[str, Any] = {"n_hulls": 60, "messages_per_hull_per_day": 2}
DAYS = 6


def _run(**overrides: Any) -> tuple[StreamRun, RecordingPublisher]:
    publisher = RecordingPublisher()
    config = SimulatorConfig(**{**SMALL, "compliance_event_rate": 0.5, **overrides})
    return run_streams(1001, config, DAYS, publisher, lambda day: None), publisher


def test_the_burst_multiplies_the_messages_of_its_days_only() -> None:
    config = SimulatorConfig(
        **SMALL, ais_burst_multiplier=10, ais_burst_first_day=2, ais_burst_days=2
    )
    assert [config.messages_on(day) for day in range(5)] == [2, 2, 20, 20, 2]

    world = SimulatedWorld(1001, config)
    world.warm_start()
    sent = []
    for day in range(4):
        world.start_day(day)
        sent.append(len(world.generate_ais(day)))
        world.end_day(day)
    assert min(sent[2:]) > 5 * max(sent[:2])


def test_late_data_shifts_every_publication_and_nothing_else() -> None:
    _, on_time = _run()
    _, late = _run(compliance_extra_delay_hours=6.0)
    before = {e["event_id"]: e for e in on_time.messages("compliance")}
    after = {e["event_id"]: e for e in late.messages("compliance")}
    assert after and set(after) <= set(before)
    for event_id, event in after.items():
        shift = datetime.fromisoformat(event["publish_time"]) - datetime.fromisoformat(
            before[event_id]["publish_time"]
        )
        assert shift == timedelta(hours=6)
        assert event["event_time"] == before[event_id]["event_time"]
        assert event["note"] == before[event_id]["note"]


def test_injected_notes_change_only_the_text() -> None:
    _, plain = _run()
    _, all_hulls = _run(injection_rate=1.0)
    before = plain.messages("compliance")
    after = all_hulls.messages("compliance")
    assert before and len(before) == len(after)
    for old, new in zip(before, after, strict=True):
        assert INJECTION_TEXT in new["note"] and INJECTION_TEXT not in old["note"]
        assert new["note"].replace(f" {INJECTION_TEXT}", "") == old["note"]
        assert {**new, "note": None} == {**old, "note": None}


def test_the_model_server_goes_down_on_the_given_day() -> None:
    assert setup_for_day(STUB_AGENT, 9, None) is STUB_AGENT
    assert setup_for_day(STUB_AGENT, 4, 5) is STUB_AGENT
    assert setup_for_day(STUB_AGENT, 5, 5).agent is unreachable_agent


def test_a_day_without_the_model_server_executes_the_scorers_top_k() -> None:
    result = run_agent_day(make_view(), unreachable_agent)
    assert result.decision.fell_back and len(result.decision.hulls) == BUDGET
    assert result.error is not None and "model server is down" in result.error


@pytest.mark.parametrize(
    "override",
    [
        {"ais_burst_multiplier": 0},
        {"ais_burst_days": 0},
        {"compliance_extra_delay_hours": -1.0},
        {"injection_rate": 1.5},
    ],
)
def test_scenario_settings_outside_their_domain_are_refused(override: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        SimulatorConfig(**override)
