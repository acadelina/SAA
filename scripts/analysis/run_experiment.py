"""Run methods x seeds x signal strengths in process, one JSON file per run.

Run with:
    python -I scripts/analysis/run_experiment.py --methods stub_agent,scorer \\
        --seeds 2001-2010 --strengths 0.5 --model models/scorer-dev.txt --out results/e14
    python -I scripts/analysis/run_experiment.py --methods agent,scorer --seeds 1005 \\
        --strengths 1 --train-seeds 1001-1004 --out results/e15

Every run goes through ``shifting_hulls.stream_system`` as in
``scripts/analysis/measure_scorer.py``: the simulator publishes the three
streams into a label-blind system that plans through the plan validator. A
strength ``s`` sets ``text_signal = coupling_signal = s`` (spec 4.3).

**Scorer.** The scorer, stub_agent and agent methods need one: ``--model``
loads a frozen scorer (``models/scorer-dev.txt``, trained on every
development seed, for the evaluation seeds), and ``--train-seeds`` trains one
in process on those development seeds' churn-rule and random-picker runs, as
``measure_scorer.py`` does, so that a method can run on a held-out
development seed. Either way the scorer refuses a seed it was trained on.

**Output.** One file per run, ``<out>/<method>_s<s>_seed<seed>.json``, with
the config, the seed, the method, the strength, the scorer version, the
agent's model and prompt versions and its LLM settings (model, temperature,
max tokens, reasoning effort, timeout; never the API key), and per day: the
catches, the executed
plan, the scorer's eligible top-K, and for agent methods whether the day fell
back, why, its wall-clock seconds and its tool calls. Plus every catch with
the caught hull's entry day, and every replacement (a shadow hull that
entered after day 0) with its entry day and caught day. Entry days, catches
and replacements are hidden truth, written for the evaluation only; the
running system never sees them. Read the files with
``scripts/analysis/analyze_experiment.py``.

**Resume.** A run whose file exists is skipped, so an interrupted experiment
resumes where it stopped. The first call that runs anything writes
``<out>/settings.json``: the base config, days, AIS messages per hull-day,
the scorer version, the agent's model and prompt versions, its LLM settings
and the agent timeout. A later call whose settings differ refuses to run, so
one directory never mixes runs made with different settings; a setting not
used so far (``null``, e.g. the agent's before any agent run) is filled in.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from shifting_hulls.agent import DEFAULT_TIMEOUT_SECONDS, AgentSetup
from shifting_hulls.experiment import run_system, train_dev_scorer
from shifting_hulls.llm import LLMSettings
from shifting_hulls.llm_agent import llm_agent_setup
from shifting_hulls.metrics import primary_metric
from shifting_hulls.schemas import InspectionOutcome
from shifting_hulls.scorer import RiskScorer
from shifting_hulls.simulator_config import (
    DEV_SEEDS,
    EVALUATION_SEEDS,
    SimulatorConfig,
    load_config,
)
from shifting_hulls.simulator_loop import StreamRun
from shifting_hulls.stream_system import AGENT_METHODS, METHODS, SCORER_METHODS, StreamSystem

#: The fingerprint of an output directory (``check_settings``).
SETTINGS_FILE = "settings.json"


def int_list(text: str) -> list[int]:
    """``"2001-2003,2005"`` as ``[2001, 2002, 2003, 2005]``."""
    values: list[int] = []
    for part in text.split(","):
        low, _, high = part.strip().partition("-")
        values.extend(range(int(low), int(high or low) + 1))
    return values


def result_path(out: Path, method: str, strength: float, seed: int) -> Path:
    return out / f"{method}_s{strength:.2f}_seed{seed}.json"


def _needs_running(out: Path, run: tuple[str, float, int]) -> bool:
    """Whether ``run`` has no usable result: absent, or an agent leg that fell back every day.

    A leg whose every day fell back is a result with no agent in it, and writing
    it left a rerun nothing to do (E20's first two attempts, both lost to a
    dropped tunnel). It is rerun instead of being treated as done.
    """
    path = result_path(out, *run)
    if not path.exists():
        return True
    method, _, _ = run
    if method not in AGENT_METHODS:
        return False
    try:
        record = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return True
    days = record.get("day_records") or []
    return bool(days) and all(day.get("fell_back") for day in days)


def llm_record(settings: LLMSettings) -> dict[str, Any]:
    """The LLM settings worth recording with a run; never the API key or the URL."""
    return {
        "model": settings.model,
        "temperature": settings.temperature,
        "max_tokens": settings.max_tokens,
        "reasoning_effort": settings.reasoning_effort,
        "timeout_seconds": settings.timeout_seconds,
        "seed": settings.sampling_seed,
    }


def check_settings(out: Path, settings: dict[str, Any]) -> None:
    """Write ``settings`` to ``<out>/settings.json``, or refuse if the stored ones differ.

    A value that is ``None`` on either side has not been used there (for
    example the agent before any agent run) and is not compared; the stored
    file is then completed with the values known now.
    """
    path = out / SETTINGS_FILE
    settings = json.loads(json.dumps(settings))  # tuples as the lists stored
    if path.exists():
        stored = json.loads(path.read_text())
        differ = [
            key
            for key, value in settings.items()
            if value is not None and stored.get(key) is not None and stored[key] != value
        ]
        if differ:
            raise SystemExit(
                f"{out} holds runs made with other settings ({', '.join(differ)} differ from "
                f"{path}); use another --out, or the settings stored there"
            )
        settings = {
            key: stored.get(key) if value is None else value for key, value in settings.items()
        }
    write_json(path, settings)


def run_record(
    system: StreamSystem,
    run: StreamRun,
    config: SimulatorConfig,
    strength: float,
    seconds: float,
    llm: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Everything the analysis needs from one run, as plain JSON values."""
    caught_day = {r.imo: r.day for r in run.results if r.outcome == InspectionOutcome.shadow}
    # One result per inspected hull, in plan order: the executed plan of each day.
    picks: dict[int, list[str]] = {}
    for result in run.results:
        picks.setdefault(result.day, []).append(result.imo)
    replacements = sorted(imo for imo in run.shadow_imos if run.entry_days.get(imo, 0) > 0)
    days = []
    for counts in run.day_counts:
        day = counts.day
        agent = system.agent_results.get(day)
        days.append(
            {
                "day": day,
                "catches": counts.catches,
                "picks": picks.get(day, []),
                "scorer_top_k": (
                    list(system.top_k_by_day[day]) if day in system.top_k_by_day else None
                ),
                "fell_back": agent.decision.fell_back if agent else None,
                "agent_error": agent.error if agent else None,
                "agent_seconds": round(system.agent_seconds[day], 3) if agent else None,
                "tool_calls": dict(Counter(c.tool for c in agent.tool_calls)) if agent else None,
            }
        )
    scorer = system.scorer if system.method in SCORER_METHODS else None
    return {
        "method": system.method,
        "seed": run.seed,
        "strength": strength,
        "days": run.days,
        "budget": config.inspection_budget,
        "scorer": (
            {
                "version": scorer.info.version,
                "train_seeds": list(scorer.info.train_seeds),
                "train_before_day": scorer.info.train_before_day,
            }
            if scorer is not None
            else None
        ),
        "agent": dict(system.agent.plan_detail) if system.agent is not None else None,
        "llm": llm if system.method == "agent" else None,
        "skipped_days": list(run.skipped_days),
        "seconds": round(seconds, 1),
        "seed_sets": {"development": list(DEV_SEEDS), "evaluation": list(EVALUATION_SEEDS)},
        "config": asdict(config),
        "day_records": days,
        "caught": [
            {"imo": imo, "day": day, "entry_day": run.entry_days[imo]}
            for imo, day in sorted(caught_day.items(), key=lambda item: (item[1], item[0]))
        ],
        "replacements": [
            {"imo": imo, "entry_day": run.entry_days[imo], "caught_day": caught_day.get(imo)}
            for imo in replacements
        ],
    }


def write_json(path: Path, record: dict[str, Any]) -> None:
    """Write ``record`` whole or not at all, so a killed run leaves no partial file."""
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(record, indent=1) + "\n")
    partial.replace(path)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--methods", required=True, help=f"comma list of {', '.join(METHODS)}")
    parser.add_argument("--seeds", required=True, type=int_list, help="e.g. 2001-2010 or 1005")
    parser.add_argument("--strengths", default="0.5", help="comma list of s, e.g. 0,0.25,0.5,1")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument(
        "--messages", type=int, default=2, help="AIS messages per hull-day (default 2, fast)"
    )
    parser.add_argument("--config", default=None, help="path to a simulator YAML config")
    scorer_source = parser.add_mutually_exclusive_group()
    scorer_source.add_argument("--model", default=None, help="a frozen scorer file")
    scorer_source.add_argument(
        "--train-seeds", type=int_list, default=None, help="train a scorer on these dev seeds"
    )
    parser.add_argument("--agent-timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument(
        "--llm-down-from-day",
        type=int,
        default=None,
        help="scenario: the model server is down from this day on, 1 or later (agent methods)",
    )
    parser.add_argument("--out", required=True, help="directory for the result files")
    parser.add_argument("-v", "--verbose", action="store_true", help="log each day and turn")
    args = parser.parse_args(argv)

    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.verbose:
        logging.getLogger("shifting_hulls").setLevel(logging.INFO)
    methods = [m.strip() for m in args.methods.split(",")]
    unknown = [m for m in methods if m not in METHODS]
    if unknown:
        parser.error(f"unknown methods {unknown}; choose from {', '.join(METHODS)}")
    if args.llm_down_from_day is not None and args.llm_down_from_day < 1:
        parser.error("--llm-down-from-day must be 1 or later")
    strengths = [float(s) for s in args.strengths.split(",")]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    runs = [(m, s, seed) for s in strengths for seed in args.seeds for m in methods]
    pending = [run for run in runs if _needs_running(out, run)]
    print(f"{len(pending)} of {len(runs)} runs to do, results in {out}", flush=True)
    if not pending:
        return

    base = replace(load_config(args.config), messages_per_hull_per_day=args.messages)
    scorer: RiskScorer | None = None
    if any(m in SCORER_METHODS for m, _, _ in pending):
        if args.model:
            scorer = RiskScorer.load(args.model)
        elif args.train_seeds:
            start = time.perf_counter()
            scorer = train_dev_scorer(args.train_seeds, base, args.days)
            print(f"trained in {time.perf_counter() - start:.0f} s", end=", ")
        else:
            parser.error("the scorer, stub_agent and agent methods need --model or --train-seeds")
        print(
            f"scorer {scorer.info.version}, trained on seeds {list(scorer.info.train_seeds)}",
            flush=True,
        )
    agent: AgentSetup | None = None
    llm: dict[str, Any] | None = None
    llm_settings: LLMSettings | None = None
    if any(m == "agent" for m, _, _ in pending):
        llm_settings = LLMSettings.from_env()
        agent = llm_agent_setup(llm_settings)
        llm = llm_record(llm_settings)
        print(f"agent: {dict(agent.plan_detail)}, {llm}", flush=True)
    check_settings(
        out,
        {
            "config": asdict(base),
            "days": args.days,
            "messages": args.messages,
            "scorer_version": scorer.info.version if scorer is not None else None,
            "agent": dict(agent.plan_detail) if agent is not None else None,
            "llm": llm,
            "agent_timeout": (
                args.agent_timeout if any(m in AGENT_METHODS for m, _, _ in pending) else None
            ),
            # Not None, which check_settings would not compare.
            "llm_down_from_day": (
                "never" if args.llm_down_from_day is None else args.llm_down_from_day
            ),
        },
    )

    for method, strength, seed in pending:
        config = replace(base, text_signal=strength, coupling_signal=strength)
        # The run's base seed reaches the model, so its sampling differs per
        # seed instead of every seed sharing one stream (spec 6.1).
        run_llm = llm
        run_agent = agent
        if method == "agent" and llm_settings is not None:
            settings = replace(llm_settings, sampling_seed=seed)
            run_llm = llm_record(settings)
            run_agent = llm_agent_setup(settings)
        start = time.perf_counter()
        system, run = run_system(
            seed,
            config,
            args.days,
            method,
            scorer=scorer if method in SCORER_METHODS else None,
            agent=run_agent if method == "agent" else None,
            agent_timeout_seconds=args.agent_timeout,
            llm_down_from_day=args.llm_down_from_day,
        )
        seconds = time.perf_counter() - start
        record = run_record(system, run, config, strength, seconds, run_llm)
        write_json(result_path(out, method, strength, seed), record)
        p = primary_metric([c.catches for c in run.day_counts], config.inspection_budget)
        print(f"{method} s={strength:.2f} seed {seed}: P {p:.3f}, {seconds:.0f} s", flush=True)


if __name__ == "__main__":
    main()
