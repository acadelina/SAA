"""Tests for the simulator's inspection rules (simulation_rules.md Section 1).

The pickers here read the hidden labels on purpose: they are test drivers
that stress the rules (an oracle that catches as many shadow hulls as it
can), not methods of the running system. Office-side eligibility, built only
from outcomes, is tested in ``test_plan_validator.py``.
"""

from __future__ import annotations

import logging
import random
import statistics
from datetime import datetime, timedelta

import pytest

from shifting_hulls.ingest import validate_message
from shifting_hulls.schemas import InspectionOutcome, InspectionResult
from shifting_hulls.simulator_ais import EPOCH
from shifting_hulls.simulator_config import DEV_SEEDS, EVALUATION_SEEDS, SimulatorConfig
from shifting_hulls.simulator_world import InspectionRefused, SimulatedWorld


def _eligible(world: SimulatedWorld, day: int) -> list[str]:
    return [imo for imo in world.in_service_imos() if world.is_eligible(imo, day)]


def oracle_plan(world: SimulatedWorld, day: int) -> list[str]:
    """Eligible shadow hulls first, then eligible clean hulls: the most catches."""
    eligible = _eligible(world, day)
    shadow = [imo for imo in eligible if world.hull(imo).is_shadow]
    clean = [imo for imo in eligible if not world.hull(imo).is_shadow]
    return (shadow + clean)[: world.config.inspection_budget]


def random_plan(world: SimulatedWorld, day: int, rng: random.Random) -> list[str]:
    return rng.sample(_eligible(world, day), world.config.inspection_budget)


def _run_day(world: SimulatedWorld, day: int, plan: list[str]) -> list[InspectionResult]:
    world.start_day(day)
    results = world.inspect(day, plan, f"p-{day:04d}-test")
    world.end_day(day)
    return results


@pytest.mark.parametrize("seed", DEV_SEEDS + EVALUATION_SEEDS)
def test_shadow_pool_is_exactly_s_at_the_start_of_every_day(seed: int) -> None:
    """Acceptance: S = 50 at the start of all 30 days, even at 20 catches a day."""
    world = SimulatedWorld(seed)
    config = world.config
    for day in range(30):
        world.start_day(day)
        counts = world.day_counts[-1]
        assert counts.active_shadow_count == config.n_shadow == 50, f"day {day}"
        assert counts.hulls_in_service == config.n_hulls, f"day {day}"
        world.inspect(day, oracle_plan(world, day), f"p-{day:04d}-oracle")
        world.end_day(day)
    # The oracle catches K = 20 every day, so the pool was emptied and refilled
    # many times over: 600 distinct catches against a pool of 50.
    assert [c.catches for c in world.day_counts] == [20] * 30


def test_a_caught_hull_never_sends_ais_again_and_is_never_inspected_again() -> None:
    """Acceptance: removal at the end of the catch day is permanent."""
    config = SimulatorConfig(
        n_hulls=200,
        shadow_fraction=0.1,
        inspection_budget=10,
        messages_per_hull_per_day=4,
        ais_off_prob=0.0,
    )
    world = SimulatedWorld(2001, config)
    caught: dict[str, int] = {}
    caught_mmsis: set[str] = set()
    inspected: list[InspectionResult] = []

    for day in range(12):
        world.start_day(day)
        results = world.inspect(day, oracle_plan(world, day), f"p-{day:04d}")
        inspected.extend(results)
        messages = world.generate_ais(day)
        for imo, catch_day in caught.items():
            assert catch_day < day
            assert all(m["imo"] != imo for m in messages), f"{imo} sent AIS on day {day}"
        assert not {m["mmsi"] for m in messages} & caught_mmsis
        for result in results:
            if result.outcome is InspectionOutcome.shadow:
                hull = world.hull(result.imo)
                identifiers = {hull.mmsi, hull.secondary_mmsi} - {None}
                # Still at sea on the catch day: it leaves at the end of it.
                assert any(m["mmsi"] in identifiers for m in messages)
                caught[result.imo] = day
                caught_mmsis.update(identifiers)
        world.end_day(day)

    assert len(caught) > 20, "the oracle should have caught many hulls"
    for result in inspected:
        if result.imo in caught:
            assert result.day == caught[result.imo], "a caught hull was inspected again"

    world.start_day(12)
    imo = next(iter(caught))
    plan = [imo, *[i for i in _eligible(world, 12) if i != imo][: config.inspection_budget - 1]]
    with pytest.raises(InspectionRefused, match=f"hull {imo} was caught on day"):
        world.inspect(12, plan, "p-0012")


def test_a_clean_hull_is_not_inspected_twice_within_seven_days() -> None:
    """Acceptance: across a 30-day random run, two clean inspections are >= 7 days apart."""
    world = SimulatedWorld(1001)
    rng = random.Random(7)
    last_clean: dict[str, int] = {}
    gaps: list[int] = []
    for day in range(30):
        for result in _run_day(world, day, random_plan(world, day, rng)):
            if result.outcome is InspectionOutcome.clean:
                if result.imo in last_clean:
                    gaps.append(day - last_clean[result.imo])
                last_clean[result.imo] = day
    assert all(gap >= 7 for gap in gaps)


def test_the_cooldown_ends_on_day_d_plus_seven() -> None:
    config = SimulatorConfig(n_hulls=100, inspection_budget=1)
    world = SimulatedWorld(1001, config)
    clean = next(imo for imo in world.in_service_imos() if not world.hull(imo).is_shadow)

    _run_day(world, 0, [clean])
    for day in range(1, 7):
        world.start_day(day)
        with pytest.raises(InspectionRefused, match=f"hull {clean} is on cooldown until day 7"):
            world.inspect(day, [clean], "p")
        world.end_day(day)
    [result] = _run_day(world, 7, [clean])
    assert result.outcome is InspectionOutcome.clean


def test_clean_hulls_are_never_removed() -> None:
    config = SimulatorConfig(n_hulls=100, inspection_budget=10, clean_cooldown_days=0)
    world = SimulatedWorld(1001, config)
    clean = [imo for imo in world.in_service_imos() if not world.hull(imo).is_shadow][:10]
    for day in range(3):
        _run_day(world, day, clean)
    assert set(clean) <= set(world.in_service_imos())


def test_replacement_enters_before_the_next_decision_with_a_warm_start() -> None:
    world = SimulatedWorld(1002)
    plan = oracle_plan(world, 0)
    _run_day(world, 0, plan)
    caught = set(plan)
    assert not caught & set(world.in_service_imos()), "caught hulls leave at the end of day 0"

    history = world.start_day(1)
    new = [imo for imo in world.in_service_imos() if world.entry_day(imo) == 1]
    shadow_new = [imo for imo in new if world.hull(imo).is_shadow]
    assert len(shadow_new) == 20
    assert len(new) == 20 * 20, "19 clean newcomers per catch (matched turnover)"
    assert not set(new) & caught, "a replacement is a new hull with a new IMO"
    start_of_day_1 = EPOCH + timedelta(days=1)
    assert history, "replacements carry a warm-start history"
    assert all(datetime.fromisoformat(str(m["ts"])) < start_of_day_1 for m in history)
    assert {m["imo"] for m in history if m["imo"]} <= set(new)


@pytest.mark.parametrize(
    ("turnover", "fleet"),
    # With matched turnover, 20 catches also retire 380 clean hulls, and
    # both kinds of newcomer arrive two days later.
    [("none", [1000, 980, 980, 980]), ("matched", [1000, 600, 600, 600])],
)
def test_a_longer_replacement_delay_lets_the_pool_dip_without_a_top_up(
    turnover: str, fleet: list[int]
) -> None:
    """Section 1.4: delay 2, 20 catches on days 0 and 1, the pool reads 30 on day 1."""
    config = SimulatorConfig(replacement_delay_days=2, clean_turnover=turnover)
    world = SimulatedWorld(1001, config)
    for day in range(4):
        world.start_day(day)
        world.inspect(day, oracle_plan(world, day), "p")
        world.end_day(day)
    pool = [c.active_shadow_count for c in world.day_counts]
    in_service = [c.hulls_in_service for c in world.day_counts]
    assert pool == [50, 30, 30, 30]
    assert in_service == fleet


def test_a_day_that_empties_the_pool_catches_the_pool_size() -> None:
    """Section 1.4: c_d equals the pool size, not K, when the pool is smaller than K."""
    world = SimulatedWorld(1001, SimulatorConfig(n_hulls=100, shadow_fraction=0.05))
    results = _run_day(world, 0, oracle_plan(world, 0))
    assert len(results) == 20
    assert world.day_counts[0].catches == 5
    assert world.day_counts[0].active_shadow_count == 5


def test_inspect_refuses_a_wrong_size_or_a_repeated_hull_and_changes_nothing() -> None:
    world = SimulatedWorld(1001)
    world.start_day(0)
    plan = oracle_plan(world, 0)

    with pytest.raises(InspectionRefused, match="plan has 19 hulls, expected exactly K = 20"):
        world.inspect(0, plan[:19], "p")
    with pytest.raises(InspectionRefused, match=f"hull {plan[0]} is listed twice"):
        world.inspect(0, [plan[0], *plan[:19]], "p")
    with pytest.raises(InspectionRefused, match="hull 9999999 is not in service"):
        world.inspect(0, ["9999999", *plan[1:]], "p")

    assert world.day_counts[0].catches == 0
    assert len(world.inspect(0, plan, "p")) == 20


def test_days_must_run_in_order() -> None:
    world = SimulatedWorld(1001, SimulatorConfig(n_hulls=50))
    with pytest.raises(RuntimeError):
        world.start_day(1)
    world.start_day(0)
    with pytest.raises(RuntimeError):
        world.start_day(1)
    world.inspect(0, oracle_plan(world, 0), "p")
    with pytest.raises(RuntimeError, match="already been inspected"):
        world.inspect(0, oracle_plan(world, 0), "p")
    world.end_day(0)
    with pytest.raises(RuntimeError):
        world.generate_ais(0)


def test_a_run_is_deterministic_for_a_seed_and_a_plan_sequence() -> None:
    def run() -> list[tuple[str, str, str]]:
        world = SimulatedWorld(2003)
        rng = random.Random(1)
        out = []
        for day in range(5):
            results = _run_day(world, day, random_plan(world, day, rng))
            out.extend((r.imo, r.mmsi, r.outcome.value) for r in results)
        return out

    assert run() == run()


def test_results_are_valid_inspection_result_stream_messages() -> None:
    """The hand-off to the results stream: each outcome serialises to a valid message."""
    world = SimulatedWorld(1001)
    results = _run_day(world, 0, oracle_plan(world, 0))
    for result in results:
        payload = result.model_dump(mode="json")
        assert validate_message("results", payload) == result
        assert result.reported_at == EPOCH + timedelta(days=1)
        assert result.mmsi == world.hull(result.imo).mmsi


def test_newcomers_are_shadow_at_the_fleet_base_rate() -> None:
    """Matched turnover: 19 clean newcomers per shadow replacement, so S / N = 5%."""
    shadow = clean = 0
    for seed in DEV_SEEDS:
        world = SimulatedWorld(seed)
        rng = random.Random(seed)
        for day in range(30):
            _run_day(world, day, random_plan(world, day, rng))
        for imo in world.in_service_imos():
            if world.entry_day(imo) > 0:
                shadow += world.hull(imo).is_shadow
                clean += not world.hull(imo).is_shadow
        assert all(c.clean_retired == 19 * c.catches for c in world.day_counts)
    assert shadow > 100
    assert shadow / (shadow + clean) == pytest.approx(0.05, abs=0.005)


def test_without_turnover_every_newcomer_is_shadow() -> None:
    world = SimulatedWorld(1001, SimulatorConfig(clean_turnover="none"))
    rng = random.Random(1)
    for day in range(10):
        _run_day(world, day, random_plan(world, day, rng))
    newcomers = [imo for imo in world.in_service_imos() if world.entry_day(imo) > 0]
    assert newcomers and all(world.hull(imo).is_shadow for imo in newcomers)
    assert {c.clean_retired for c in world.day_counts} == {0}


def test_a_retired_clean_hull_never_sends_ais_again_and_is_inspected_clean_if_named() -> None:
    config = SimulatorConfig(
        n_hulls=200,
        shadow_fraction=0.1,
        inspection_budget=10,
        messages_per_hull_per_day=4,
        ais_off_prob=0.0,
    )
    world = SimulatedWorld(2002, config)
    retired: dict[str, set[str]] = {}
    for day in range(10):
        world.start_day(day)
        before = set(world.in_service_imos())
        world.inspect(day, oracle_plan(world, day), "p")
        gone = before - set(world.in_service_imos())
        for imo in gone:
            hull = world.hull(imo)
            assert not hull.is_shadow
            assert world.left_day(imo) == day
            retired[imo] = {hull.mmsi, hull.secondary_mmsi} - {None}
        messages = world.generate_ais(day)
        sent = {m["mmsi"] for m in messages} | {m["imo"] for m in messages}
        for imo, mmsis in retired.items():
            assert imo not in sent and not mmsis & sent, f"{imo} sent AIS on day {day}"
        world.end_day(day)
    assert len(retired) > 50

    world.start_day(10)
    imo = next(iter(retired))
    plan = [imo, *[i for i in _eligible(world, 10) if i != imo][: config.inspection_budget - 1]]
    results = world.inspect(10, plan, "p")
    # The system could not know it left: the slot is used, the outcome is clean.
    assert results[0].imo == imo and results[0].outcome is InspectionOutcome.clean
    assert world.day_counts[-1].inspected_retired == 1
    assert imo not in world.in_service_imos()
    assert imo not in {str(m["imo"]) for m in world.generate_ais(10)}
    world.end_day(10)
    world.start_day(11)
    others = _eligible(world, 11)[: config.inspection_budget - 1]
    with pytest.raises(InspectionRefused, match=f"hull {imo} is on cooldown until day 17"):
        world.inspect(11, [imo, *others], "p")


def test_two_methods_with_the_same_catch_counts_retire_the_same_clean_hulls() -> None:
    first, second = SimulatedWorld(1004), SimulatedWorld(1004)
    for world in (first, second):
        world.start_day(0)
    shadow = [i for i in first.in_service_imos() if first.hull(i).is_shadow]
    clean = [i for i in first.in_service_imos() if not first.hull(i).is_shadow]
    first.inspect(0, [shadow[0], *clean[:19]], "a")
    second.inspect(0, [shadow[1], *clean[19:38]], "b")
    # Caught hulls stay in service until the end of the day, so the only
    # difference would be the retired clean hulls.
    assert first.in_service_imos() == second.in_service_imos()
    assert first.day_counts[0].clean_retired == 19


def test_inspect_must_come_before_the_days_ais() -> None:
    world = SimulatedWorld(1001, SimulatorConfig(n_hulls=50))
    world.start_day(0)
    world.generate_ais(0)
    with pytest.raises(RuntimeError, match="before generate_ais"):
        world.inspect(0, oracle_plan(world, 0), "p")


def test_identity_changes_are_the_hand_overs_ais_shows() -> None:
    """Day-0 and replacement hand-overs and in-run churn are all recorded once."""
    config = SimulatorConfig(
        n_hulls=200,
        shadow_fraction=0.1,
        inspection_budget=10,
        messages_per_hull_per_day=2,
        shadow_mmsi_churn_per_year=40.0,
        clean_mmsi_churn_per_year=20.0,
    )
    world = SimulatedWorld(1001, config)
    day0 = {hull.imo: hull for hull in world.fleet.hulls}
    kinds = {"day0": 0, "entry": 0, "churn": 0}

    for day in range(4):
        world.start_day(day)
        mmsi_before = {imo: world.hull(imo).mmsi for imo in world.in_service_imos()}
        world.inspect(day, oracle_plan(world, day), f"p-{day:04d}")
        world.generate_ais(day)
        for change in world.identity_changes(day):
            assert change.day == day
            assert change.at == EPOCH + timedelta(days=day)
            assert change.old_mmsi != change.new_mmsi
            hull = world.hull(change.imo)
            if change.old_mmsi == mmsi_before.get(change.imo):
                kinds["churn"] += 1
                assert hull.mmsi == change.new_mmsi
                assert change.kind == "churn"
            elif day == 0 and change.imo in day0:
                kinds["day0"] += 1
                assert change.old_mmsi == hull.prior_mmsis[-1]
                assert change.kind == "warm_start"
            else:
                kinds["entry"] += 1
                assert world.entry_day(change.imo) == day
                assert change.old_mmsi == hull.prior_mmsis[-1]
                assert change.kind == "entry"
        world.end_day(day)

    assert kinds["day0"] == sum(1 for hull in day0.values() if hull.prior_mmsis)
    assert kinds["entry"] > 0
    assert kinds["churn"] > 0


def test_end_day_logs_the_daily_counts(caplog: pytest.LogCaptureFixture) -> None:
    """Spec 1.3 and 1.4: the day's diagnostic counts are logged, all of them."""
    world = SimulatedWorld(1001)
    with caplog.at_level(logging.INFO, logger="shifting_hulls.simulator_world"):
        _run_day(world, 0, oracle_plan(world, 0))
    counts = world.day_counts[0]
    [record] = [r for r in caplog.records if r.getMessage().startswith("day 0:")]
    assert record.getMessage() == (
        f"day 0: eligible_hulls={counts.eligible_hulls} "
        f"eligible_shadow_hulls={counts.eligible_shadow_hulls} active_shadow_count=50 "
        f"catches=20 clean_retired={counts.clean_retired} inspected_retired=0 "
        "adapted_hulls=0"
    )

def _publish_order(message: dict[str, object]) -> tuple[str, str]:
    return str(message["ts"]), str(message["mmsi"])


def test_batch_order_does_not_reveal_which_newcomers_are_shadow() -> None:
    """Batches are published as-is, so their order must not follow the label."""
    world = SimulatedWorld(1003)
    rng = random.Random(5)
    shadow_positions: list[float] = []
    first_newcomer_shadow = days_with_newcomers = 0
    for day in range(10):
        history = world.start_day(day)
        assert history == sorted(history, key=_publish_order)
        newcomers = [h for h in world.fleet.hulls if day > 0 and world.entry_day(h.imo) == day]
        if newcomers:
            days_with_newcomers += 1
            first_newcomer_shadow += newcomers[0].is_shadow
            shadow_mmsis = {
                mmsi
                for hull in newcomers
                if hull.is_shadow
                for mmsi in (hull.mmsi, hull.secondary_mmsi, *hull.prior_mmsis)
            }
            shadow_positions.extend(
                i / len(history) for i, m in enumerate(history) if m["mmsi"] in shadow_mmsis
            )
        world.inspect(day, random_plan(world, day, rng), f"p-{day:04d}")
        messages = world.generate_ais(day)
        assert messages == sorted(messages, key=_publish_order)
        world.end_day(day)
    # Scheduled shadow first, the first newcomer was always shadow; now it
    # is shadow about as often as the base rate.
    assert days_with_newcomers >= 5
    assert first_newcomer_shadow <= days_with_newcomers // 2
    assert 0.3 < statistics.mean(shadow_positions) < 0.7
