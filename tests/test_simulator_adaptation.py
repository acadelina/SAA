"""Tests for hull adaptation, the drift (simulation_rules.md Section 3, D35).

The plans here read the hidden labels on purpose: they are test drivers that
decide exactly how many shadow hulls are caught each day, not methods of the
running system.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace

import pytest

from shifting_hulls.simulator_ais import draw_hull_day_gaps
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_fleet import generate_fleet
from shifting_hulls.simulator_noise import gap_day_probability
from shifting_hulls.simulator_world import SimulatedWorld

#: A small fleet: S = 20 shadow hulls, so the 80% cap is 16.
SMALL = SimulatorConfig(
    n_hulls=200,
    shadow_fraction=0.1,
    inspection_budget=10,
    messages_per_hull_per_day=4,
)


def plan(world: SimulatedWorld, day: int, catches: int) -> list[str]:
    """K eligible hulls of which exactly ``catches`` are shadow, in IMO order."""
    eligible = [imo for imo in world.in_service_imos() if world.is_eligible(imo, day)]
    shadow = [imo for imo in eligible if world.hull(imo).is_shadow][:catches]
    clean = [imo for imo in eligible if not world.hull(imo).is_shadow]
    return shadow + clean[: world.config.inspection_budget - len(shadow)]


def run_day(
    world: SimulatedWorld, day: int, catches: int, *, ais: bool = False
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """One day with ``catches`` catches; returns the entry history and the AIS."""
    history = world.start_day(day)
    world.inspect(day, plan(world, day, catches), f"p-{day:04d}-test")
    messages = world.generate_ais(day) if ais else []
    world.end_day(day)
    return history, messages


def run_day_catching(world: SimulatedWorld, day: int, targets: Sequence[str]) -> None:
    """One day whose plan is ``targets`` (all caught if shadow), filled with clean hulls."""
    world.start_day(day)
    eligible = [imo for imo in world.in_service_imos() if world.is_eligible(imo, day)]
    clean = [imo for imo in eligible if not world.hull(imo).is_shadow]
    fill = clean[: world.config.inspection_budget - len(targets)]
    world.inspect(day, [*targets, *fill], f"p-{day:04d}-test")
    world.end_day(day)


def adapted(world: SimulatedWorld) -> dict[str, int]:
    """Every hull of the run that has adapted, with the day it shows from."""
    hulls = (world.hull(imo) for imo in sorted(world.shadow_imos()))
    return {h.imo: h.adapted_from_day for h in hulls if h.adapted_from_day is not None}


def adapted_in_service(world: SimulatedWorld) -> list[str]:
    """The hulls in service, of either label, that have adapted."""
    return [
        imo for imo in world.in_service_imos() if world.hull(imo).adapted_from_day is not None
    ]


def test_no_hull_adapts_without_a_catch() -> None:
    world = SimulatedWorld(1001, replace(SMALL, adapt_prob=1.0))
    for day in range(5):
        run_day(world, day, catches=0)
    assert adapted(world) == {}
    assert [c.adapted_hulls for c in world.day_counts] == [0] * 5


def test_a_catch_on_day_d_shows_from_day_d_plus_2_and_only_on_uncaught_shadow_hulls() -> None:
    world = SimulatedWorld(1001, replace(SMALL, adapt_prob=0.5))
    run_day(world, 0, catches=0)
    caught = plan(world, 1, catches=1)[0]
    run_day(world, 1, catches=1)

    after_catch = adapted(world)
    assert after_catch, "with p = 0.5 some of the 19 candidates adapt"
    assert set(after_catch.values()) == {3}
    assert caught not in after_catch
    assert all(world.hull(imo).is_shadow for imo in adapted_in_service(world))

    run_day(world, 2, catches=0)
    run_day(world, 3, catches=0)
    counts = world.day_counts
    assert counts[2].adapted_hulls == 0
    assert counts[3].adapted_hulls == len(after_catch)


def test_adaptation_persists_for_the_rest_of_the_run() -> None:
    world = SimulatedWorld(1002, SMALL)
    seen: dict[str, int] = {}
    for day in range(15):
        run_day(world, day, catches=1)
        now = adapted(world)
        assert all(now[imo] == shows_from for imo, shows_from in seen.items())
        seen = now
    assert seen


def test_the_cap_holds_and_a_caught_adapted_hull_frees_its_place() -> None:
    config = replace(SMALL, adapt_prob=1.0)
    cap = math.floor(config.adapt_max_fraction * config.n_shadow)
    world = SimulatedWorld(1003, config)

    run_day(world, 0, catches=1)
    assert len(adapted_in_service(world)) == cap == 16

    # Catch one adapted hull on day 1: its place goes to a hull that had not
    # adapted, so the count is back at the cap and never above it.
    before = set(adapted_in_service(world))
    target = sorted(before)[0]
    run_day_catching(world, 1, [target])
    now = set(adapted_in_service(world))
    assert len(now) == cap
    assert target not in now
    assert len(now - before) == 1

    for day in range(2, 12):
        run_day(world, day, catches=3)
        assert len(adapted_in_service(world)) <= cap
        assert world.day_counts[-1].adapted_hulls <= cap


def test_the_cap_is_a_share_of_the_day_s_active_shadow_fleet() -> None:
    """With a 3-day replacement delay the active shadow fleet dips below S."""
    config = replace(SMALL, adapt_prob=1.0, replacement_delay_days=3)
    world = SimulatedWorld(1003, config)
    run_day(world, 0, catches=2)
    assert len(adapted_in_service(world)) == 16  # 80% of the 20 active on day 0

    # Day 1 starts with 18 active shadow hulls (the replacements enter on
    # day 3). Catching two adapted hulls leaves 14 adapted, which is already
    # 80% of 18, so none of the 2 hulls that have not adapted may adapt.
    run_day_catching(world, 1, sorted(adapted_in_service(world))[:2])
    assert world.day_counts[1].active_shadow_count == 18
    assert len(adapted_in_service(world)) == 14 == math.floor(0.8 * 18)


def test_a_hull_s_draw_does_not_depend_on_the_other_candidates() -> None:
    """Spec 3.3 clarification: each draw is keyed on the seed, the day and the hull."""
    config = replace(SMALL, adapt_prob=0.5, adapt_max_fraction=1.0)
    first, second = SimulatedWorld(1006, config), SimulatedWorld(1006, config)
    shadow = sorted(imo for imo in first.in_service_imos() if first.hull(imo).is_shadow)
    # The same day, but a different hull is caught, so the candidates differ.
    run_day_catching(first, 0, [shadow[0]])
    run_day_catching(second, 0, [shadow[1]])
    both = shadow[2:]
    decided = [first.hull(imo).adapted_from_day is not None for imo in both]
    assert decided == [second.hull(imo).adapted_from_day is not None for imo in both]
    assert any(decided) and not all(decided)


def test_the_adaptation_rate_over_many_candidates_is_about_p_adapt() -> None:
    config = SimulatorConfig(
        n_hulls=2000, shadow_fraction=0.5, inspection_budget=10, adapt_max_fraction=1.0
    )
    world = SimulatedWorld(1007, config)
    run_day(world, 0, catches=1)
    candidates = config.n_shadow - 1
    # 999 candidates: the standard error of the rate is about 0.013.
    assert len(adapted_in_service(world)) / candidates == pytest.approx(0.20, abs=0.04)


def test_a_newcomer_enters_adapted_only_within_the_cap() -> None:
    """The newcomers' room is what the cap leaves (spec 3.3 clarification)."""
    # adapt_prob = 0: only newcomers adapt, so the room is set by hand below.
    config = replace(SMALL, adapt_prob=0.0)
    world = SimulatedWorld(1008, config)
    run_day(world, 0, catches=5)
    # 14 of the 15 shadow hulls in service show adapted behaviour on day 1:
    # the share is 14/15 and the cap of 16 leaves room for 2 of the 5 newcomers.
    in_service = sorted(imo for imo in world.in_service_imos() if world.hull(imo).is_shadow)
    for imo in in_service[:14]:
        world.hull(imo).adapted_from_day = 1
    world.start_day(1)
    newcomers = [imo for imo in world.in_service_imos() if world.entry_day(imo) == 1]
    entered_adapted = [imo for imo in newcomers if world.hull(imo).adapted_from_day == 1]
    assert sum(world.hull(imo).is_shadow for imo in newcomers) == 5
    assert len(entered_adapted) == 2
    assert len(adapted_in_service(world)) == 16 == world.day_counts[1].adapted_hulls


def test_the_same_seed_gives_the_same_adaptation() -> None:
    first, second = SimulatedWorld(1004, SMALL), SimulatedWorld(1004, SMALL)
    for day in range(10):
        run_day(first, day, catches=2)
        run_day(second, day, catches=2)
    assert adapted(first) == adapted(second)
    assert adapted(first)


def test_an_adapted_hull_has_twice_the_gappy_days_from_its_first_adapted_day() -> None:
    config = SimulatorConfig(n_hulls=20)
    hull = generate_fleet(1001, config).hulls[0]
    days = range(4000)
    off = [bool(draw_hull_day_gaps(1001, day, hull, config)) for day in days]
    hull.adapted_from_day = 2000
    on = [bool(draw_hull_day_gaps(1001, day, hull, config)) for day in days]

    assert on[:2000] == off[:2000]
    # A gappy day stays gappy; some gapless days turn gappy (D25).
    assert all(gappy_on or not gappy_off for gappy_on, gappy_off in zip(on, off, strict=True))
    p_gap = gap_day_probability(config.ais_gap_mean_per_hull_day, config.ais_gap_count_dispersion)
    assert sum(off) / len(off) == pytest.approx(p_gap, abs=0.03)
    doubled = min(1.0, config.adapt_gap_multiplier * p_gap)
    assert sum(on[2000:]) / 2000 == pytest.approx(doubled, abs=0.03)


def test_adaptation_off_changes_nothing_but_the_adapted_hulls() -> None:
    """Off: no hull adapts. On: the hulls that never adapt send the same AIS.

    The catches are the same in both runs (the plans read the hidden labels,
    which adaptation does not change), so the newcomers are the same hulls
    too (D15). Adaptation draws come from their own streams, so every other
    hull's history and AIS must be identical, message for message.
    """
    on = SimulatedWorld(1005, SMALL)
    off = SimulatedWorld(1005, replace(SMALL, adaptation_enabled=False))
    on_messages = on.warm_start()
    off_messages = off.warm_start()
    mmsis: dict[str, set[str]] = {}
    for day in range(12):
        for world, messages in ((on, on_messages), (off, off_messages)):
            history, ais = run_day(world, day, catches=2, ais=True)
            messages.extend(history + ais)
        for change in off.identity_changes(day):
            mmsis.setdefault(change.imo, set()).update((change.old_mmsi, change.new_mmsi))

    assert adapted(off) == {}
    assert adapted(on)
    # Every identifier an adapted hull ever had, from the unthinned run.
    touched: set[str] = set()
    for imo in adapted(on):
        hull = off.hull(imo)
        touched |= {hull.mmsi, *hull.prior_mmsis, *mmsis.get(imo, ())}
        if hull.secondary_mmsi is not None:
            touched.add(hull.secondary_mmsi)
    assert [m for m in on_messages if m["mmsi"] not in touched] == [
        m for m in off_messages if m["mmsi"] not in touched
    ]


def test_an_adapted_newcomer_shows_a_thinned_history_and_keeps_its_current_identity() -> None:
    """Spec 3, clarification of Dec 2026: history is hidden where it is published."""
    # Every shadow hull adapts after the first catch and there is no cap, so
    # from day 1 the adapted share is 1 and every shadow newcomer enters adapted.
    config = replace(SMALL, adapt_prob=1.0, adapt_delay_days=1, adapt_max_fraction=1.0)
    on = SimulatedWorld(1001, config)
    off = SimulatedWorld(1001, replace(config, adaptation_enabled=False))
    entry_history: list[dict[str, object]] = []
    for day in range(15):
        history, _ = run_day(on, day, catches=3)
        entry_history.extend(history)
        run_day(off, day, catches=3)

    newcomers = [
        imo
        for imo, shows_from in adapted(on).items()
        if on.entry_day(imo) > 0 and shows_from == on.entry_day(imo)
    ]
    assert len(newcomers) >= 10
    published = {str(m["mmsi"]) for m in entry_history}
    kept = total = 0
    for imo in newcomers:
        thinned, full = on.hull(imo), off.hull(imo)
        assert thinned.mmsi == full.mmsi
        assert thinned.mmsi in published
        # The kept identities are a subsequence of the full history, in order.
        kept_ids = set(thinned.prior_mmsis)
        assert list(thinned.prior_mmsis) == [m for m in full.prior_mmsis if m in kept_ids]
        assert kept_ids <= published
        assert not (set(full.prior_mmsis) - kept_ids) & published
        kept += len(thinned.prior_mmsis)
        total += len(full.prior_mmsis)
    assert 0.15 < kept / total < 0.45
