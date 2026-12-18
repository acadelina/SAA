"""The random picker on the simulator reproduces the spec's baseline (Section 1.3).

``scripts/analysis/check_simulator_design.py`` computes the random baseline
from a bare model of the rules over 200 runs of 30 days: 1.12 catches per day
at a 7-day cooldown with shadow replacement only, and 1.09 with the matched
clean turnover that is now the default (spec 1.2 as changed on 13 Dec 2026,
proposed; 1.30 and 1.43 at a 30-day cooldown). Here the same picker runs on
the real simulator, through the validator, with eligibility taken from the
system's own ledger, on the development seeds (Section 6.1: evaluation seeds
are kept for reported results).

**Tolerance.** One 30-day run of the random picker has a mean with an SD of
about 0.18 catches per day (measured over these 50 runs: 0.153 with matched
turnover, 0.177 without, 0.191 and 0.211 at a 30-day cooldown; 0.193 over
the script's 200). The 50 runs here (5 seeds x 10 picker streams) give a
standard error of about 0.025, and the script's 200 runs about 0.013, so the
difference between the two has an SE near 0.028. The test allows 0.09,
a bit over 3 SE: a correct simulator fails it with a probability near 0.1%,
and a broken rule that moves the baseline by 0.1 or more (no cooldown gives
about 1.0, a 30-day cooldown 1.30, no replacement much less than 1) is
caught. Every run is seeded, so the result itself never changes between runs.

The tolerance cannot see a cooldown that is off by a day: 5 and 7 days differ
by less than 0.1. The exact boundary (eligible again on day d + 7) is
covered by the unit tests in ``test_simulator_world.py`` and
``test_plan_validator.py``, not by this comparison.
"""

from __future__ import annotations

import random
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from shifting_hulls.closed_loop import PlanMethod, random_method, run_closed_loop
from shifting_hulls.schemas import InspectionOutcome
from shifting_hulls.simrng import derive_rng
from shifting_hulls.simulator_config import DEV_SEEDS, SimulatorConfig

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "analysis"))

import check_simulator_design  # noqa: E402

PICKER_STREAMS = 10
TOLERANCE = 0.09


def _random_baseline(config: SimulatorConfig) -> float:
    """Mean of P over the development seeds and picker streams."""
    metrics: list[float] = []
    for seed in DEV_SEEDS:
        for stream in range(PICKER_STREAMS):
            rng = derive_rng(seed, "random-picker", stream)
            run = run_closed_loop(
                seed,
                config,
                30,
                random_method(rng, config.inspection_budget),
                method_name="random",
            )
            assert [c.active_shadow_count for c in run.day_counts] == [50] * 30
            metrics.append(run.primary_metric)
    return statistics.mean(metrics)


def _script_baseline(cooldown: int, turnover: bool) -> float:
    runs = 200
    return statistics.mean(
        statistics.mean(check_simulator_design.random_run(seed, cooldown, turnover))
        for seed in range(runs)
    )


@pytest.mark.parametrize(
    ("cooldown", "turnover", "spec_value"),
    [(7, "matched", 1.09), (7, "none", 1.12), (30, "matched", 1.30)],
)
def test_random_picker_reproduces_the_spec_baseline(
    cooldown: int, turnover: str, spec_value: float
) -> None:
    """Acceptance: the random baseline at a 7-day cooldown over 30 days.

    1.12 in the issue, for shadow replacement only; 1.09 with the matched
    clean turnover that is now the default.
    """
    # The spec's figures predate adaptation (E7), so the run turns it off.
    config = SimulatorConfig(
        clean_cooldown_days=cooldown, clean_turnover=turnover, adaptation_enabled=False
    )
    measured = _random_baseline(config)
    expected = _script_baseline(cooldown, turnover == "matched")

    assert expected == pytest.approx(spec_value, abs=0.02)
    assert measured == pytest.approx(expected, abs=TOLERANCE)


def test_a_loop_run_keeps_every_rule_from_the_outcomes_alone() -> None:
    config = SimulatorConfig()
    run = run_closed_loop(
        1001, config, 30, random_method(derive_rng(1001, "random-picker", 0), 20)
    )
    assert len(run.results) == 30 * config.inspection_budget
    caught: set[str] = set()
    last_clean: dict[str, int] = {}
    for result in run.results:
        assert result.imo not in caught
        if result.outcome is InspectionOutcome.shadow:
            caught.add(result.imo)
        else:
            if result.imo in last_clean:
                assert result.day - last_clean[result.imo] >= config.clean_cooldown_days
            last_clean[result.imo] = result.day
    assert sum(run.catches) == len(caught)


def test_an_invalid_plan_from_the_method_is_an_error() -> None:
    def repeats(day: int, eligible: list[str]) -> list[str]:
        return [eligible[0]] * 20

    with pytest.raises(ValueError, match="listed twice"):
        run_closed_loop(1001, SimulatorConfig(), 1, repeats, method_name="broken")


def test_a_plan_naming_a_caught_hull_is_rejected_as_caught() -> None:
    caught: list[str] = []

    def method(day: int, eligible: list[str]) -> list[str]:
        if day == 0:
            return eligible[:20]
        return [caught[0], *eligible[:19]]

    config = SimulatorConfig()
    first = run_closed_loop(1001, config, 1, method)
    caught.extend(r.imo for r in first.results if r.outcome is InspectionOutcome.shadow)
    assert caught, "the first 20 eligible hulls of seed 1001 include a shadow hull"
    with pytest.raises(ValueError, match="was caught on day 0 and has left the fleet"):
        run_closed_loop(1001, config, 2, method)


def newcomer_method(rng: random.Random, budget: int) -> PlanMethod:
    """Label-blind: hulls not in service the day before first, the rest at random.

    The reviewer's probe for the newcomer leak. Before matched clean turnover
    every hull entering mid-run was a shadow replacement, and this picker
    scored P = 8.1 to 9.9 on the development seeds.
    """
    seen: set[str] = set()

    def propose(day: int, eligible: Sequence[str]) -> Sequence[str]:
        new = [imo for imo in eligible if day > 0 and imo not in seen]
        seen.update(eligible)
        rest = sorted(set(eligible) - set(new))
        fill = rng.sample(rest, budget - min(budget, len(new)))
        return (new[:budget] + fill)[:budget]

    return propose


def test_being_new_in_the_fleet_carries_no_label_signal() -> None:
    """MUST (newcomer leak): picking newcomers first does no better than random."""
    config = SimulatorConfig()
    metrics = [
        run_closed_loop(
            seed, config, 30, newcomer_method(random.Random(seed), 20), method_name="new"
        ).primary_metric
        for seed in DEV_SEEDS
    ]
    assert statistics.mean(metrics) <= _script_baseline(7, turnover=True) + TOLERANCE
    assert max(metrics) < 1.5, metrics


def test_without_turnover_the_newcomer_picker_finds_the_shadow_hulls() -> None:
    """The probe above can see the leak: with ``clean_turnover: none`` it is back."""
    config = SimulatorConfig(clean_turnover="none")
    run = run_closed_loop(
        1001, config, 30, newcomer_method(random.Random(1001), 20), method_name="new"
    )
    assert run.primary_metric > 5


def test_a_retired_clean_hull_is_inspected_clean_until_its_silence_shows() -> None:
    """D12: within the liveness window the slot is used; after it, the plan is invalid."""
    gone: list[str] = []
    day_zero: list[str] = []

    def method(day: int, eligible: Sequence[str]) -> Sequence[str]:
        if day == 0:
            day_zero.extend(eligible)
            return eligible[:20]
        if day == 1:
            gone.extend(imo for imo in day_zero[20:] if imo not in eligible)
            return [gone[0], *eligible[:19]]
        if day == 3:
            return [gone[1], *eligible[:19]]
        return eligible[:20]

    run = run_closed_loop(1001, SimulatorConfig(), 3, method)
    [result] = [r for r in run.results if r.imo == gone[0]]
    assert result.day == 1 and result.outcome is InspectionOutcome.clean
    assert [c.inspected_retired for c in run.day_counts] == [0, 1, 0]
    assert len(gone) >= 19

    gone.clear()
    day_zero.clear()
    with pytest.raises(
        ValueError, match="sent no AIS during the 3 days before day 3 and is treated as having"
    ):
        run_closed_loop(1001, SimulatorConfig(), 4, method)