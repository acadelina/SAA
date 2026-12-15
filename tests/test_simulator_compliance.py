"""Tests for the compliance stream (stream B) and its two signal channels.

The checks follow ``docs/specs/simulation_rules.md`` Section 4.2: at s = 0
events are drawn per hull-day at the same rate for both groups and carry no
label information; s_couple adds events matching shadow identity changes
within one day; s_text turns shadow hulls' registry remarks into true hints.
These tests read the hidden labels on purpose, to check what the stream
reveals.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta

import pytest

from shifting_hulls.ingest import validate_message
from shifting_hulls.schemas import ComplianceEvent
from shifting_hulls.simulator_ais import EPOCH
from shifting_hulls.simulator_compliance import (
    MATCH_WINDOW,
    REMARK_PREFIX,
    REMARK_TEMPLATES,
    ComplianceStream,
    registry_remark,
)
from shifting_hulls.simulator_config import DEV_SEEDS, SimulatorConfig
from shifting_hulls.simulator_fleet import generate_fleet
from shifting_hulls.simulator_world import IdentityChange, SimulatedWorld

SMALL = SimulatorConfig(
    n_hulls=300,
    shadow_fraction=0.1,
    inspection_budget=10,
    messages_per_hull_per_day=2,
    compliance_event_rate=0.2,
)

_MMSI_IN_TEXT = re.compile(r"MMSI ([0-9]{9})")

Released = dict[int, list[ComplianceEvent]]


def _oracle_plan(world: SimulatedWorld, day: int) -> list[str]:
    eligible = [imo for imo in world.in_service_imos() if world.is_eligible(imo, day)]
    shadow = [imo for imo in eligible if world.hull(imo).is_shadow]
    clean = [imo for imo in eligible if not world.hull(imo).is_shadow]
    return (shadow + clean)[: world.config.inspection_budget]


def _run(
    config: SimulatorConfig, days: int, seed: int = 1001
) -> tuple[SimulatedWorld, ComplianceStream, Released, list[IdentityChange]]:
    """Run ``days`` days with the oracle picker, so replacements enter mid-run."""
    world = SimulatedWorld(seed, config)
    stream = ComplianceStream(seed, config)
    released: Released = {}
    changes: list[IdentityChange] = []
    for day in range(days):
        world.start_day(day)
        world.inspect(day, _oracle_plan(world, day), f"p-{day:04d}")
        world.generate_ais(day)
        changes.extend(world.identity_changes(day))
        stream.generate_day(day, world.fleet.hulls, world.identity_changes(day))
        released[day] = stream.release(day)
        world.end_day(day)
    return world, stream, released, changes


def _all(released: Released) -> list[ComplianceEvent]:
    return [event for batch in released.values() for event in batch]


def test_every_event_validates_as_a_compliance_stream_message() -> None:
    """Acceptance: every generated message validates against ComplianceEvent."""
    events = _all(_run(SMALL, 8)[2])
    assert events
    for event in events:
        payload = event.model_dump(mode="json")
        assert isinstance(validate_message("compliance", payload), ComplianceEvent)
        assert event.publish_time >= event.event_time
        assert event.imo is not None or event.mmsi is not None


def test_compliance_events_never_precede_the_hull() -> None:
    """Acceptance: no event about a hull happens or is published before it enters.

    Covers every kind of entrant: shadow replacements and the clean newcomers
    of matched turnover.
    """
    world, stream, released, _ = _run(SMALL, 10)
    late = [e for e in _all(released) if world.entry_day(stream.subject(e.event_id)) > 0]
    kinds = {world.hull(stream.subject(e.event_id)).is_shadow for e in late}
    assert kinds == {True, False}, "the run should include events about both kinds of newcomer"
    for day, batch in released.items():
        for event in batch:
            entry = world.entry_day(stream.subject(event.event_id))
            assert event.event_time >= EPOCH + timedelta(days=entry)
            assert day >= entry


def test_no_event_happens_after_a_hull_leaves() -> None:
    """A retired clean hull draws no event from its retirement day on, a caught
    hull none after its catch day (it is at sea until the end of that day).
    Events that happened earlier may still be published late."""
    world, stream, released, _ = _run(SMALL, 12)
    events = _all(released) + list(stream.queued)
    left = {"caught": 0, "retired": 0}
    for event in events:
        imo = stream.subject(event.event_id)
        gone = world.left_day(imo)
        if gone is None:
            continue
        caught = world.caught_day(imo) is not None
        left["caught" if caught else "retired"] += 1
        end = EPOCH + timedelta(days=gone + 1 if caught else gone)
        assert event.event_time < end
    assert left["caught"] and left["retired"], left


def test_an_event_is_released_on_the_day_it_is_published() -> None:
    _, stream, released, _ = _run(SMALL, 10)
    for day, batch in released.items():
        times = [event.publish_time for event in batch]
        assert times == sorted(times)
        for publish_time in times:
            assert EPOCH + timedelta(days=day) <= publish_time < EPOCH + timedelta(days=day + 1)
    # Events published after the last day have not reached the system yet.
    assert stream.queued
    assert all(event.publish_time >= EPOCH + timedelta(days=10) for event in stream.queued)


def test_at_zero_signal_an_event_does_not_depend_on_the_label() -> None:
    """Spec 4.2: at s = 0 a shadow and a clean hull draw identical events."""
    config = replace(SMALL, text_signal=0.0, coupling_signal=0.0, compliance_event_rate=0.5)
    hull = generate_fleet(1001, config).hulls[0]
    twins = (replace(hull, is_shadow=True), replace(hull, is_shadow=False))
    streams = (ComplianceStream(1001, config), ComplianceStream(1001, config))
    for day in range(30):
        change = IdentityChange(day, hull.imo, "273000001", hull.mmsi, EPOCH + timedelta(days=day))
        drawn = [
            [event.model_dump() for event in stream.generate_day(day, [twin], [change])]
            for stream, twin in zip(streams, twins, strict=True)
        ]
        assert drawn[0] == drawn[1]


def test_at_zero_signal_event_counts_do_not_differ_between_the_groups() -> None:
    """Spec 4.2's s = 0 check: label-blind event counts per hull-day match."""
    config = SimulatorConfig(text_signal=0.0, coupling_signal=0.0)
    events_by_group = {True: 0, False: 0}
    hull_days = {True: 0, False: 0}
    for seed in DEV_SEEDS:
        fleet = generate_fleet(seed, config)
        shadow = {hull.imo: hull.is_shadow for hull in fleet.hulls}
        stream = ComplianceStream(seed, config)
        for day in range(30):
            for event in stream.generate_day(day, fleet.hulls):
                events_by_group[shadow[stream.subject(event.event_id)]] += 1
            for is_shadow in shadow.values():
                hull_days[is_shadow] += 1
    shadow_rate = events_by_group[True] / hull_days[True]
    clean_rate = events_by_group[False] / hull_days[False]
    # 7,500 shadow hull-days: the rate's SE is about 0.0025, so 0.01 is 4 SE.
    assert abs(shadow_rate - clean_rate) < 0.01
    assert abs(clean_rate - config.compliance_event_rate) < 0.005


def _matches(event: ComplianceEvent, change: IdentityChange) -> bool:
    """Spec 2.2: same IMO or MMSI, published within 1 day of the change."""
    same_hull = event.imo == change.imo or event.mmsi == change.new_mmsi
    return same_hull and change.at <= event.publish_time < change.at + MATCH_WINDOW


def test_at_full_coupling_every_shadow_identity_change_has_a_matching_event() -> None:
    config = replace(SMALL, coupling_signal=1.0, compliance_event_rate=0.0)
    world, stream, released, changes = _run(config, 6)
    events = _all(released)
    shadow_changes = [c for c in changes if world.hull(c.imo).is_shadow]
    in_run = [c for c in shadow_changes if c.kind != "warm_start"]
    assert in_run and len(in_run) < len(shadow_changes)
    for change in shadow_changes:
        # The day-0 end of the warm-start history is not coupled (D19).
        matched = any(_matches(event, change) for event in events)
        assert matched == (change.kind != "warm_start"), change
    # With the base rate at zero, every event is a coupled one, about a shadow hull.
    assert all(world.hull(stream.subject(event.event_id)).is_shadow for event in events)


def test_a_higher_strength_adds_coupled_events_and_thins_only_after_changes() -> None:
    """Within a seed the draws are shared: s moves thresholds, nothing else (D23)."""
    weak_world, weak_stream, weak_released, _ = _run(replace(SMALL, coupling_signal=0.25), 8)
    world, stream, released, changes = _run(replace(SMALL, coupling_signal=0.5), 8)
    weak = {e.event_id: e for e in _all(weak_released)}
    strong = {e.event_id: e for e in _all(released)}
    in_run = [c for c in changes if c.kind != "warm_start" and world.hull(c.imo).is_shadow]
    added = [strong[i] for i in strong.keys() - weak.keys()]
    dropped = [weak[i] for i in weak.keys() - strong.keys()]
    assert added and dropped
    for event in added:
        assert any(_matches(event, change) for change in in_run), event
    window = stream.thinning_days
    for event in dropped:
        imo = weak_stream.subject(event.event_id)
        day = (event.event_time - EPOCH) // timedelta(days=1)
        assert any(c.imo == imo and c.day <= day < c.day + window for c in in_run), event


@pytest.mark.parametrize("strength", [0.25, 0.5, 1.0])
def test_thinning_takes_off_exactly_the_expected_coupled_event(strength: float) -> None:
    """Spec 4.2: the rate is per hull-day, so a change's s expected coupled
    events are taken off the base events of the W days from the change."""
    config = replace(SMALL, coupling_signal=strength, compliance_event_rate=0.05)
    hull = next(h for h in generate_fleet(1001, config).hulls if h.is_shadow)
    stream = ComplianceStream(1001, config)
    change = IdentityChange(3, hull.imo, "273000001", hull.mmsi, EPOCH + timedelta(days=3))
    for day in range(60):
        stream.generate_day(day, [hull], [change] if day == 3 else [])
    window = stream.thinning_days
    assert window == 20
    rates = [stream.base_rate(hull.imo, day) for day in range(60)]
    assert set(rates[:3] + rates[3 + window :]) == {0.05}
    assert sum(rates[3 : 3 + window]) + strength == pytest.approx(window * 0.05)


def _named_mmsis(remark: str) -> set[str]:
    return set(_MMSI_IN_TEXT.findall(remark))


def test_at_full_text_signal_every_shadow_hull_carries_a_true_hint() -> None:
    config = SimulatorConfig(text_signal=1.0)
    for hull in generate_fleet(1001, config).hulls:
        remark = registry_remark(hull, 1001, config)
        if not hull.is_shadow:
            if remark is not None:
                assert not _named_mmsis(remark) & set(hull.prior_mmsis)
            continue
        assert remark is not None
        if hull.prior_mmsis:
            assert _named_mmsis(remark)
            assert _named_mmsis(remark) <= set(hull.prior_mmsis)
        else:
            assert remark == REMARK_TEMPLATES[2]


@pytest.mark.parametrize("seed", DEV_SEEDS)
def test_at_zero_text_signal_no_remark_names_a_real_identity(seed: int) -> None:
    config = SimulatorConfig(text_signal=0.0)
    with_remark = {True: 0, False: 0}
    for hull in generate_fleet(seed, config).hulls:
        remark = registry_remark(hull, seed, config)
        if remark is None:
            continue
        with_remark[hull.is_shadow] += 1
        own = {hull.mmsi, *hull.prior_mmsis, hull.secondary_mmsi}
        assert not _named_mmsis(remark) & own
        named = _named_mmsis(remark)
        forms = {template.format(mmsi=mmsi) for template in REMARK_TEMPLATES for mmsi in named}
        assert remark in forms | {REMARK_TEMPLATES[2]}
    # About 5% of 950 clean hulls carry a generic remark.
    assert 20 <= with_remark[False] <= 80


def test_a_hull_carries_its_remark_on_every_event() -> None:
    config = replace(SMALL, text_signal=1.0, compliance_event_rate=0.5)
    fleet = generate_fleet(1001, config)
    stream = ComplianceStream(1001, config)
    hulls = {hull.imo: hull for hull in fleet.hulls}
    events = [event for day in range(5) for event in stream.generate_day(day, fleet.hulls)]
    assert events
    for event in events:
        remark = stream.remark(hulls[stream.subject(event.event_id)])
        assert event.note is not None
        if remark is None:
            assert REMARK_PREFIX not in event.note
        else:
            assert event.note.endswith(REMARK_PREFIX + remark)


def test_the_stream_is_deterministic_for_a_seed() -> None:
    first = [event.model_dump() for event in _all(_run(SMALL, 5)[2])]
    second = [event.model_dump() for event in _all(_run(SMALL, 5)[2])]
    assert first == second


def test_event_ids_do_not_reveal_a_coupled_event() -> None:
    for event in _all(_run(replace(SMALL, coupling_signal=1.0), 4)[2]):
        assert re.fullmatch(r"ce-[0-9a-f]{24}", event.event_id)


def test_publish_delays_respect_the_configured_cap() -> None:
    config = replace(SMALL, compliance_delay_mean_hours=48.0, compliance_delay_max_hours=30.0)
    events = ComplianceStream(1001, config).generate_day(0, generate_fleet(1001, config).hulls)
    assert events
    assert max(event.publish_time - event.event_time for event in events) <= timedelta(hours=30)
