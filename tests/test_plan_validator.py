"""Tests for the plan validator and its fallback (simulation_rules.md 1.3 and 1.5).

The validator only ever sees what the running system knows: its own
inspection outcomes and the identity links it observed in AIS. Where a test
needs a realistic hull, it takes one from the simulator and gives the
validator only the simulator's public output (AIS messages and outcomes).
"""

from __future__ import annotations

import logging
import random
from datetime import datetime

import pytest

from shifting_hulls.plan_validator import (
    DEFAULT_LIVENESS_DAYS,
    InspectionLedger,
    decide_plan,
    eligible_top_k,
    identity_map,
    validate_plan,
)
from shifting_hulls.schemas import InspectionOutcome
from shifting_hulls.simulator_ais import EPOCH
from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_world import SimulatedWorld

HULLS = [f"93000{i:02d}" for i in range(30)]
IDENTITIES = {imo: imo for imo in HULLS}


def _check(items: list[str], ledger: InspectionLedger | None = None, day: int = 10):
    return validate_plan(
        day,
        items,
        budget=5,
        ledger=ledger or InspectionLedger(),
        identities=IDENTITIES,
    )


def test_a_valid_plan_is_accepted() -> None:
    check = _check(HULLS[:5])
    assert check.valid
    assert check.hulls == tuple(HULLS[:5])


def test_a_plan_of_the_wrong_size_is_rejected() -> None:
    check = _check(HULLS[:4])
    assert check.reasons == ("plan has 4 items, expected exactly K = 5",)


def test_an_unknown_hull_is_rejected() -> None:
    check = _check([*HULLS[:4], "9999999"])
    assert check.reasons == ("9999999: unknown hull, no AIS record links it to a known hull",)


def test_a_caught_hull_is_rejected_as_having_left_the_fleet() -> None:
    ledger = InspectionLedger()
    ledger.record(3, HULLS[0], InspectionOutcome.shadow)
    check = _check(HULLS[:5], ledger)
    assert check.reasons == (f"hull {HULLS[0]} was caught on day 3 and has left the fleet",)


def test_a_hull_on_cooldown_is_rejected_until_day_d_plus_seven() -> None:
    ledger = InspectionLedger(clean_cooldown_days=7)
    ledger.record(3, HULLS[0], "clean")

    blocked = _check(HULLS[:5], ledger, day=9)
    assert blocked.reasons == (
        f"hull {HULLS[0]} was inspected clean on day 3 and is on cooldown until day 10",
    )
    assert _check(HULLS[:5], ledger, day=10).valid


def test_the_same_hull_twice_is_rejected() -> None:
    check = _check([HULLS[0], *HULLS[:4]])
    assert check.reasons == (f"hull {HULLS[0]} is listed twice",)


def test_every_problem_is_reported_not_just_the_first() -> None:
    ledger = InspectionLedger()
    ledger.record(1, HULLS[1], "shadow")
    check = _check([HULLS[0], HULLS[0], HULLS[1], "123"], ledger)
    assert len(check.reasons) == 4


def test_a_plan_listing_two_identities_of_one_hull_is_rejected() -> None:
    """Acceptance (1.5): one hull under two MMSIs is one item, so listing both is invalid.

    The hull and its two MMSIs come from the simulator, and the validator
    links them only through the AIS messages it would have ingested.
    """
    config = SimulatorConfig(n_hulls=200, inspection_budget=5)
    world = SimulatedWorld(1001, config)
    world.start_day(0)
    messages = world.generate_ais(0)
    identities = identity_map(
        (str(m["mmsi"]), str(m["imo"])) for m in messages if m["imo"] is not None
    )
    hull = next(h for h in world.fleet.hulls if h.secondary_mmsi is not None)
    assert hull.secondary_mmsi is not None
    assert identities[hull.mmsi] == identities[hull.secondary_mmsi] == hull.imo

    others = [imo for imo in world.in_service_imos() if imo != hull.imo][:3]
    plan = [hull.mmsi, *others, hull.secondary_mmsi]
    check = validate_plan(
        0, plan, budget=5, ledger=InspectionLedger(), identities=identities
    )

    assert not check.valid
    assert check.reasons == (
        f"{hull.mmsi} and {hull.secondary_mmsi} are two identities of the same hull "
        f"{hull.imo}; one hull is one plan item (simulation_rules.md 1.5)",
    )


def test_an_mmsi_and_the_imo_of_one_hull_are_also_one_item() -> None:
    identities = identity_map([("273000001", HULLS[0])])
    identities.update(IDENTITIES)
    check = validate_plan(
        0,
        [HULLS[0], *HULLS[1:4], "273000001"],
        budget=5,
        ledger=InspectionLedger(),
        identities=identities,
    )
    assert check.reasons == (
        f"{HULLS[0]} and 273000001 are two identities of the same hull {HULLS[0]}; "
        "one hull is one plan item (simulation_rules.md 1.5)",
    )


def test_identity_map_leaves_out_an_mmsi_linked_to_two_hulls() -> None:
    identities = identity_map(
        [("273000001", HULLS[0]), ("273000001", HULLS[1]), ("273000002", HULLS[1])]
    )
    assert identities == {HULLS[0]: HULLS[0], HULLS[1]: HULLS[1], "273000002": HULLS[1]}


def test_fallback_is_the_top_k_of_eligible_hulls_only() -> None:
    ledger = InspectionLedger()
    ledger.record(9, HULLS[0], "clean")
    ledger.record(2, HULLS[2], "shadow")
    plan = eligible_top_k(10, [HULLS[0], HULLS[1], HULLS[1], *HULLS[2:]], budget=3, ledger=ledger)
    assert plan == (HULLS[1], HULLS[3], HULLS[4])


def test_an_invalid_plan_falls_back_and_both_are_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ledger = InspectionLedger()
    ledger.record(4, HULLS[0], "shadow")
    proposed = HULLS[:5]

    with caplog.at_level(logging.WARNING, logger="shifting_hulls.plan_validator"):
        decision = decide_plan(
            10, proposed, HULLS, budget=5, ledger=ledger, identities=IDENTITIES
        )

    assert decision.fell_back
    assert decision.proposed == tuple(proposed)
    assert decision.hulls == tuple(HULLS[1:6])
    assert decision.reasons == (f"hull {HULLS[0]} was caught on day 4 and has left the fleet",)
    [record] = caplog.records
    assert "invalid plan" in record.getMessage()
    assert HULLS[0] in record.getMessage() and HULLS[5] in record.getMessage()


def test_a_valid_plan_is_used_as_proposed() -> None:
    decision = decide_plan(
        0, HULLS[5:10], HULLS, budget=5, ledger=InspectionLedger(), identities=IDENTITIES
    )
    assert not decision.fell_back
    assert decision.hulls == tuple(HULLS[5:10])


def test_a_hull_silent_in_ais_for_a_day_is_treated_as_having_left_the_fleet() -> None:
    """A retired clean hull is never inspected, so only AIS silence tells it left."""
    ledger = InspectionLedger(liveness_days=1)
    ledger.record_sightings(8, HULLS[:5])
    ledger.record_sightings(9, HULLS[1:5])

    check = _check(HULLS[:5], ledger, day=10)
    assert check.reasons == (
        f"hull {HULLS[0]} sent no AIS during the day before day 10 and is treated "
        "as having left the fleet",
    )
    assert _check(HULLS[1:6], ledger, day=10).reasons == (
        f"hull {HULLS[5]} sent no AIS during the day before day 10 and is treated "
        "as having left the fleet",
    )
    assert InspectionLedger().is_eligible(HULLS[0], 10)
    assert InspectionLedger(liveness_days=3).blocked_reason(HULLS[0], 10) == (
        "sent no AIS during the 3 days before day 10 and is treated as having left the fleet"
    )


def test_liveness_days_must_be_positive() -> None:
    with pytest.raises(ValueError, match="liveness_days"):
        InspectionLedger(liveness_days=0)


@pytest.mark.parametrize("liveness_days", [1, DEFAULT_LIVENESS_DAYS])
def test_the_ledger_from_outcomes_and_ais_matches_the_simulator_up_to_known_lags(
    liveness_days: int,
) -> None:
    """Section 1.1 with matched turnover: retired hulls are found from AIS alone.

    The ledger sees only what the system would ingest: the warm start, each
    day's AIS and newcomers' history, and the outcomes. It agrees with the
    hidden state on every hull it knows, every day, except for two lags that
    the system cannot avoid:

    * a newcomer whose few pre-entry messages all lacked an IMO is not yet
      linked to its current MMSI on its entry day (both windows);
    * a retired clean hull still looks live for ``liveness_days - 1`` days
      after it left, so with the default 3-day window for up to 2 days
      (D12; the simulator then inspects it as ``clean``);
    * with the measured AIS gap model on, a live hull can send nothing for a
      whole day, so under a one-day window it looks retired for that day. The
      default 3-day window rides over such a day, so this lag only appears
      with ``liveness_days == 1``. An adapted shadow hull is the exception:
      its probability of a gappy day is doubled (simulation_rules.md 3.1),
      so it can, rarely, stay silent through the whole 3-day window (D12)
      and look retired for that day under the default window too.
    """
    config = SimulatorConfig(n_hulls=200, shadow_fraction=0.1, inspection_budget=10)
    world = SimulatedWorld(1002, config)
    ledger = InspectionLedger(
        clean_cooldown_days=config.clean_cooldown_days, liveness_days=liveness_days
    )
    links: list[tuple[str, str]] = []

    def ingest(messages: list[dict[str, object]]) -> None:
        links.extend((str(m["mmsi"]), str(m["imo"])) for m in messages if m["imo"] is not None)
        identities = identity_map(links)
        for message in messages:
            hull = message["imo"] or identities.get(str(message["mmsi"]))
            ts = datetime.fromisoformat(str(message["ts"]))
            ledger.record_sightings((ts - EPOCH).days, [str(hull)] if hull else [])

    ingest(world.warm_start())
    rng = random.Random(2)
    retired = unlinked = lagging_retirees = silent_days = adapted_silent_days = 0
    for day in range(15):
        ingest(world.start_day(day))
        known = {imo for _, imo in links}
        for imo in known:
            if ledger.is_eligible(imo, day) == world.is_eligible(imo, day):
                continue
            left = world.left_day(imo)
            if ledger.is_eligible(imo, day):
                assert world.caught_day(imo) is None and left is not None, (imo, day)
                assert 0 < day - left < liveness_days, (imo, day, left)
                lagging_retirees += 1
            else:
                assert "sent no AIS" in str(ledger.blocked_reason(imo, day))
                if world.entry_day(imo) == day:
                    unlinked += 1
                else:
                    assert world.left_day(imo) is None, (imo, day)
                    if liveness_days == 1:
                        silent_days += 1
                    else:
                        assert world.hull(imo).adapted_on(day), (imo, day)
                        adapted_silent_days += 1
        eligible = sorted(i for i in known if ledger.is_eligible(i, day))
        ledger.record_results(world.inspect(day, rng.sample(eligible, 10), f"p-{day:04d}"))
        ingest(world.generate_ais(day))
        world.end_day(day)
        retired += world.day_counts[-1].clean_retired
    assert retired > 50
    assert unlinked < 0.05 * (config.n_hulls + retired)
    if liveness_days == 1:
        assert lagging_retirees == 0
        assert silent_days < 0.05 * 15 * config.n_hulls
    else:
        assert lagging_retirees > 0
        # Silent through 3 days needs three gappy days in a row that cover
        # every report: rare even at the doubled gap probability.
        assert adapted_silent_days < 0.01 * 15 * config.n_hulls


def test_the_ledger_built_from_outcomes_agrees_with_the_simulator_every_day() -> None:
    """Section 1.1: the system's own view of eligibility matches the hidden one."""
    world = SimulatedWorld(1003)
    ledger = InspectionLedger(clean_cooldown_days=world.config.clean_cooldown_days)
    rng = random.Random(3)
    for day in range(30):
        world.start_day(day)
        for imo in world.in_service_imos():
            assert ledger.is_eligible(imo, day) == world.is_eligible(imo, day)
        eligible = [i for i in world.in_service_imos() if ledger.is_eligible(i, day)]
        plan = rng.sample(eligible, world.config.inspection_budget)
        ledger.record_results(world.inspect(day, plan, f"p-{day:04d}"))
        world.end_day(day)
