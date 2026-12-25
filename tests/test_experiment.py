"""Tests for the experiment harness: the runner's files and the analyzer's numbers.

The runner (``scripts/analysis/run_experiment.py``) runs on a tiny fleet for a
few days with a scorer trained in process, and the analyzer
(``scripts/analysis/analyze_experiment.py``) reads what it wrote. The
analyzer's numbers are checked on a small, hand-written result set.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "analysis"))

import analyze_experiment  # noqa: E402
import run_experiment  # noqa: E402

from shifting_hulls.experiment import run_system  # noqa: E402
from shifting_hulls.schemas import InspectionOutcome  # noqa: E402
from shifting_hulls.simulator_config import SimulatorConfig  # noqa: E402

TINY = {"n_hulls": 200, "shadow_fraction": 0.1, "inspection_budget": 5}
DAYS = 6


def test_the_llm_record_keeps_the_run_seed() -> None:
    from dataclasses import replace

    from shifting_hulls.llm import LLMSettings

    settings = LLMSettings(base_url="http://h/v1", model="m")
    assert run_experiment.llm_record(settings)["seed"] is None
    assert run_experiment.llm_record(replace(settings, sampling_seed=2007))["seed"] == 2007


def test_int_list_reads_ranges_and_single_seeds() -> None:
    assert run_experiment.int_list("2001-2003,2005") == [2001, 2002, 2003, 2005]
    assert run_experiment.int_list("1005") == [1005]


def test_a_run_records_the_entry_day_of_every_hull_that_entered() -> None:
    config = SimulatorConfig(**TINY, messages_per_hull_per_day=2)
    _, run = run_system(1001, config, DAYS, "churn_rule")
    assert sum(1 for day in run.entry_days.values() if day == 0) == config.n_hulls
    assert all(0 <= day < DAYS for day in run.entry_days.values())
    # A caught shadow hull is replaced the next day (replacement_delay_days = 1),
    # so the shadow hulls entering on day d + 1 are as many as the catches of
    # day d; a replacement due after the last day has not entered.
    caught = Counter(r.day for r in run.results if r.outcome == InspectionOutcome.shadow)
    assert sum(caught.values()) > 0
    entered = Counter(day for imo, day in run.entry_days.items() if imo in run.shadow_imos and day)
    assert entered == Counter({day + 1: n for day, n in caught.items() if day + 1 < DAYS})


def test_the_runner_writes_files_the_analyzer_reads(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "tiny.yaml"
    config.write_text(yaml.safe_dump(TINY))
    out = tmp_path / "results"
    argv = [
        "--methods", "random,scorer,stub_agent",
        "--seeds", "1003-1004",
        "--strengths", "0.5",
        "--days", str(DAYS),
        "--config", str(config),
        "--train-seeds", "1001,1002",
        "--out", str(out),
    ]  # fmt: skip
    run_experiment.main(argv)
    files = sorted(path.name for path in out.glob("*.json"))
    assert files == sorted(
        [
            "settings.json",
            *(
                f"{method}_s0.50_seed{seed}.json"
                for method in ("random", "scorer", "stub_agent")
                for seed in (1003, 1004)
            ),
        ]
    )

    record = json.loads((out / "stub_agent_s0.50_seed1003.json").read_text())
    assert record["scorer"]["train_seeds"] == [1001, 1002]
    assert record["config"]["text_signal"] == record["config"]["coupling_signal"] == 0.5
    assert len(record["day_records"]) == DAYS
    assert record["llm"] is None  # only the LLM agent records its settings
    for day in record["day_records"]:
        if day["day"] not in record["skipped_days"]:
            assert day["picks"] == day["scorer_top_k"]
        assert day["fell_back"] is False and day["tool_calls"]["submit_inspection_plan"] == 1
    assert all(c["entry_day"] >= 0 for c in record["caught"])
    assert all(r["entry_day"] > 0 for r in record["replacements"])
    random_record = json.loads((out / "random_s0.50_seed1003.json").read_text())
    assert random_record["scorer"] is None
    assert all(d["scorer_top_k"] is None for d in random_record["day_records"])

    # A second call finds every file and runs nothing.
    capsys.readouterr()
    run_experiment.main(argv)
    assert capsys.readouterr().out.startswith("0 of 6 runs to do")

    # The directory's settings are stored; a run with other settings is refused.
    settings = json.loads((out / "settings.json").read_text())
    assert settings["days"] == DAYS and settings["messages"] == 2
    assert settings["scorer_version"] == record["scorer"]["version"]
    assert settings["agent"] is None and settings["llm"] is None  # no LLM agent ran
    assert settings["agent_timeout"] == run_experiment.DEFAULT_TIMEOUT_SECONDS
    # Another seed with the same settings runs into the same directory ...
    run_experiment.main([*argv, "--methods", "random", "--seeds", "1005"])
    assert (out / "random_s0.50_seed1005.json").exists()
    # ... with other settings it is refused.
    with pytest.raises(SystemExit, match=r"other settings \(config, messages differ"):
        run_experiment.main([*argv, "--methods", "random", "--seeds", "1006", "--messages", "3"])
    assert not (out / "random_s0.50_seed1006.json").exists()

    # The stub agent submits the scorer's top-K, so G is exactly 0 on each seed.
    gains = [
        analyze_experiment.paired_gain(
            analyze_experiment.load_runs(out), "stub_agent", "scorer", 0.5, early
        )
        for early in (False, True)
    ]
    for gain in gains:
        assert gain is not None
        assert gain.differences == {1003: 0.0, 1004: 0.0}
    analyze_experiment.main([str(out), "--treatment", "stub_agent", "--comparator", "scorer"])
    printed = capsys.readouterr().out
    assert "| stub_agent | 0.50 | 2 |" in printed
    assert "Pass rule" not in printed


def record(
    method: str,
    seed: int,
    catches: list[int],
    *,
    picks: list[list[str]] | None = None,
    top_k: list[list[str]] | None = None,
    fell_back: list[bool] | None = None,
    skipped: Sequence[int] = (),
    caught: Sequence[tuple[str, int]] = (),
    replacements: Sequence[tuple[int, int | None]] = (),
    n_hulls: int = 100,
) -> dict[str, Any]:
    """A hand-written result file (K = 2, s = 1) with only what the analyzer reads."""
    return {
        "method": method,
        "seed": seed,
        "strength": 1.0,
        "days": len(catches),
        "budget": 2,
        "config": {"n_hulls": n_hulls, "text_signal": 1.0, "coupling_signal": 1.0},
        "scorer": None if method == "random" else {"version": "v1"},
        "skipped_days": list(skipped),
        "day_records": [
            {
                "day": day,
                "catches": c,
                "picks": picks[day] if picks else [],
                "scorer_top_k": top_k[day] if top_k else None,
                "fell_back": fell_back[day] if fell_back else None,
                "agent_seconds": 10.0 + day if fell_back else None,
                "tool_calls": {"get_shortlist": 1, "submit_inspection_plan": 1}
                if fell_back
                else None,
            }
            for day, c in enumerate(catches)
        ],
        "caught": [{"imo": imo, "day": 0, "entry_day": entry} for imo, entry in caught],
        "replacements": [
            {"imo": f"r{i}", "entry_day": entry, "caught_day": day}
            for i, (entry, day) in enumerate(replacements)
        ],
    }


def test_the_run_metrics_from_a_hand_written_record() -> None:
    # 12 days, K = 2: 6 catches in all, 4 of them in the first 10 days.
    catches = [1, 0, 1, 0, 1, 0, 0, 0, 1, 0, 2, 0]
    picks = [["a", "b"]] * 12
    top_k = [["a", "c"]] * 12
    run = analyze_experiment.summarize_run(
        record(
            "agent",
            2001,
            catches,
            picks=picks,
            top_k=top_k,
            fell_back=[True] * 3 + [False] * 9,
            caught=[("x", 0), ("y", 3), ("z", 5), ("w", 0)],
            replacements=[(1, 2), (2, None), (3, 5)],
        )
    )
    assert run.p == pytest.approx(20 / 2 * 6 / 12)
    assert run.p_early == pytest.approx(20 / 2 * 4 / 10)
    assert run.precision == pytest.approx(6 / 24)
    assert run.wasted == 18
    assert run.outside_share == pytest.approx(0.5)
    assert run.new_hull_yield == pytest.approx(0.5)
    assert run.replacements == ((1, 2), (2, None), (3, 5))
    assert run.fell_back.count(True) == 3
    assert run.tool_calls == (2,) * 12

    row = analyze_experiment.method_row([run])
    assert row[3] == "5.000"  # one seed: no SD
    assert row[9] == "2 of 3"  # caught after 1 and 2 days; one censored
    assert row[10] == "2"  # Kaplan-Meier: S(1) = 2/3, S(2) = 1/3
    assert row[11] == "0.000"  # none caught on its entry day
    assert row[12] == "0.250"  # 3 of 12 agent days fell back
    assert row[13] == "15.5"  # median of 10 to 21 s


def test_a_skipped_day_is_not_a_fallback() -> None:
    # Day 1 had fewer than K eligible hulls: the validator's short fallback
    # is recorded, but the day had no plan, so it is not in the rate.
    run = analyze_experiment.summarize_run(
        record("agent", 2001, [1, 0, 1, 1], fell_back=[False, True, True, False], skipped=[1])
    )
    assert run.fell_back == (False, True, False)
    assert run.valid_days == (0, 3)
    assert analyze_experiment.method_row([run])[12] == "0.333"
    assert analyze_experiment.method_row([run])[11] == "-"  # no replacement


def test_the_valid_plans_only_gain_pairs_the_same_days() -> None:
    # The agent fell back on days 2 and 3; over its own plans (days 0 and 1)
    # it catches 2 + 2 against the scorer's 1 + 0.
    agent = record("agent", 2001, [2, 2, 0, 0], fell_back=[False, False, True, True])
    scorer = record("scorer", 2001, [1, 0, 2, 2])
    runs = [analyze_experiment.summarize_run(r) for r in (agent, scorer)]
    itt = analyze_experiment.paired_gain(runs, "agent", "scorer", 1.0, early=False)
    valid = analyze_experiment.paired_gain(runs, "agent", "scorer", 1.0, False, valid_only=True)
    assert itt is not None and valid is not None
    assert itt.differences == {2001: pytest.approx(10 * 4 / 4 - 10 * 5 / 4)}
    assert valid.differences == {2001: pytest.approx(10 * 4 / 2 - 10 * 1 / 2)}
    assert valid.valid == (2, 4)
    printed = "\n".join(analyze_experiment.report(runs, "agent", "scorer"))
    assert "| valid plans only (2 of 4 agent days) | 1 | +15.000 |" in printed
    # A treatment that is not an agent has no valid-plans-only gain.
    assert analyze_experiment.paired_gain(runs, "scorer", "agent", 1.0, False, True) is None


def test_runs_that_differ_beyond_the_strength_are_not_paired() -> None:
    agent = record("agent", 2001, [1, 1], fell_back=[False, False])
    for other in (
        record("scorer", 2001, [1, 1, 1]),  # other days
        record("scorer", 2001, [1, 1], n_hulls=200),  # other config
        {**record("scorer", 2001, [1, 1]), "budget": 3},
        {**record("scorer", 2001, [1, 1]), "scorer": {"version": "v2"}},
    ):
        runs = [analyze_experiment.summarize_run(r) for r in (agent, other)]
        with pytest.raises(ValueError, match="cannot pair agent and scorer on seed 2001"):
            analyze_experiment.paired_gain(runs, "agent", "scorer", 1.0, early=False)
    # A method without a scorer pairs with one that has a scorer.
    runs = [analyze_experiment.summarize_run(r) for r in (agent, record("random", 2001, [0, 1]))]
    assert analyze_experiment.paired_gain(runs, "agent", "random", 1.0, early=False) is not None


def ten_seed_runs(fallback_days: int = 0) -> list[analyze_experiment.RunSummary]:
    """Agent and scorer on the 10 evaluation seeds; G per seed 1, 2, 3, 1, 2, 3, 1, 2, 3, 2."""
    runs = []
    for i, d in enumerate([1, 2, 3, 1, 2, 3, 1, 2, 3, 2]):
        seed = 2001 + i
        base = [1] * 10  # K = 2: P = 10 for the scorer
        runs.append(analyze_experiment.summarize_run(record("scorer", seed, base)))
        # Each extra catch over 10 days adds 20 / 2 / 10 = 1 to P.
        agent = [1 + (day < d) for day in range(10)]
        fell_back = [day >= 10 - fallback_days for day in range(10)]
        runs.append(
            analyze_experiment.summarize_run(record("agent", seed, agent, fell_back=fell_back))
        )
    return runs


def test_the_paired_gain_and_the_pass_rule_on_ten_seeds() -> None:
    differences = [1, 2, 3, 1, 2, 3, 1, 2, 3, 2]
    runs = ten_seed_runs(fallback_days=1)  # a fallback rate of 0.1 is allowed
    gain = analyze_experiment.paired_gain(runs, "agent", "scorer", 1.0, early=False)
    assert gain is not None and gain.interval is not None
    assert list(gain.differences.values()) == pytest.approx(differences)
    assert gain.interval.mean == pytest.approx(2.0)
    # sd = sqrt(6 / 9), half width t(0.975, 9) * sd / sqrt(10).
    half = 2.262 * (6 / 9) ** 0.5 / 10**0.5
    assert gain.interval.low == pytest.approx(2.0 - half)
    printed = "\n".join(analyze_experiment.report(runs, "agent", "scorer"))
    assert "Fallback rate at s = 1.00: 0.100" in printed
    assert "Pass rule (plan Section 6)" in printed and "PASS, above 0" in printed
    assert "Smallest effect of interest (+1): excluded below" in printed
    assert "days 1-10 (code days 0-9)" in printed
    assert "valid plans only (90 of 100 agent days)" in printed
    # Another treatment or comparator, fewer than the 10 evaluation seeds, or
    # another strength prints no verdict.
    assert "Pass rule" not in "\n".join(analyze_experiment.report(runs, "scorer", "agent"))
    random = [
        analyze_experiment.summarize_run(record("random", 2001 + i, [0] * 10)) for i in range(10)
    ]
    agent_runs = [run for run in runs if run.method == "agent"]
    assert "Pass rule" not in "\n".join(
        analyze_experiment.report(agent_runs + random, "agent", "random")
    )
    nine = [run for run in runs if run.seed != 2010]
    assert "Pass rule" not in "\n".join(analyze_experiment.report(nine, "agent", "scorer"))
    half = [dataclasses.replace(run, strength=0.5) for run in runs]
    assert "Pass rule" not in "\n".join(analyze_experiment.report(half, "agent", "scorer"))


def test_a_fallback_rate_above_ten_percent_is_an_agent_failure() -> None:
    printed = "\n".join(
        analyze_experiment.report(ten_seed_runs(fallback_days=2), "agent", "scorer")
    )
    assert "agent failure (fallback rate above 10%, plan Section 6): fallback rate 0.200" in printed
    assert "PASS" not in printed and "FAIL" not in printed


def test_a_leg_that_fell_back_every_day_is_run_again(tmp_path: Path) -> None:
    # E20's first two attempts were lost to a dropped tunnel: every agent day
    # fell back, the result was written, and a rerun then found nothing to do.
    out = tmp_path
    path = run_experiment.result_path(out, "agent", 1.0, 1005)
    path.write_text(json.dumps({"day_records": [{"fell_back": True}, {"fell_back": True}]}))
    assert run_experiment._needs_running(out, ("agent", 1.0, 1005))

    path.write_text(json.dumps({"day_records": [{"fell_back": True}, {"fell_back": False}]}))
    assert not run_experiment._needs_running(out, ("agent", 1.0, 1005))

    # A deterministic method has no agent to fall back and is never rerun.
    scorer_path = run_experiment.result_path(out, "scorer", 1.0, 1005)
    scorer_path.write_text(json.dumps({"day_records": [{"fell_back": None}]}))
    assert not run_experiment._needs_running(out, ("scorer", 1.0, 1005))
