"""Measure the risk scorer against the churn rule and the random picker (E10).

Run with:
    python -I scripts/analysis/measure_scorer.py
    python -I scripts/analysis/measure_scorer.py --messages 20 --save models/scorer-dev.txt

Everything runs in process (``shifting_hulls.stream_system``): the simulator
publishes the three streams into a label-blind system that keeps its
features from them and plans through the plan validator, as
``scripts/pipeline/run_loop.py`` does through Redis and PostgreSQL.

1. **Labels.** On every development seed the churn rule and the random
   picker each run for ``--days`` days. Their inspection outcomes, joined
   with the features each plan was made from, are the selective labels.
2. **Leave one seed out, split by time.** For each development seed ``s``,
   a scorer is trained on the other four seeds' labels of days before
   ``--split-day`` (``TrainingSplit``, asserted in code) and then:
   runs on seed ``s`` for the whole run (P, catches per 20 inspections);
   is scored on the population AUC, the mean over days ``--split-day`` to the
   end of the per-day AUC over every hull the system held eligible on that
   day of seed ``s``'s random-picker run, against the hidden truth
   (evaluation only); and on the selective AUC, over seed ``s``'s own
   inspected hulls of the same days (both methods' runs). The churn rule
   (distinct MMSIs) is scored on the same populations.
3. **Variants**, same protocol: the retraining branch (retrained on day
   ``--split-day`` on its own outcomes), the scorer without the ship type
   (an ablation), the scorer with the text hints and compliance features the
   spec reserves for the agent (``features.TEXT_FEATURES`` and
   ``COMPLIANCE_FEATURES``, a sensitivity row, not a method), and listing
   events as extra positive labels (AUC only).
4. **The frozen scorer** for the evaluation seeds is trained on every
   development seed's labels and, with ``--save``, written to disk.
5. **Latency**: on seed 1001 at the configured AIS rate (20 messages per
   hull-day unless ``--latency-messages``), the time to build one day's
   features for every known hull and score them.
"""

from __future__ import annotations

import argparse
import logging
import math
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from shifting_hulls import metrics as run_metrics
from shifting_hulls.features import FEATURE_NAMES, MODEL_FEATURES
from shifting_hulls.scorer import (
    LabelledRow,
    RiskScorer,
    TrainingSplit,
    auc,
    check_rows,
    listing_rows,
    train_frozen_scorer,
    train_scorer,
)
from shifting_hulls.simulator_config import DEV_SEEDS, SimulatorConfig, load_config
from shifting_hulls.simulator_loop import StreamRun, run_streams
from shifting_hulls.stream_system import StreamSystem, rank_by_churn_features

#: The scorer's features without the AIS ship type, which alone separates the
#: groups well on this simulator (97% against 15% tankers).
NO_SHIP_TYPE = tuple(f for f in MODEL_FEATURES if f != "is_tanker")


@dataclass
class SeedRuns:
    """The label-collecting runs of one seed."""

    churn: StreamSystem
    churn_run: StreamRun
    random: StreamSystem
    random_run: StreamRun

    @property
    def rows(self) -> list[LabelledRow]:
        return [*self.churn.own_labels(), *self.random.own_labels()]


def primary_metric(run: StreamRun, budget: int) -> float:
    return run_metrics.primary_metric([c.catches for c in run.day_counts], budget)


def run_system(
    seed: int, config: SimulatorConfig, days: int, method: str, **kwargs: object
) -> tuple[StreamSystem, StreamRun]:
    system = StreamSystem(
        method, seed, config.inspection_budget, config.clean_cooldown_days, **kwargs  # type: ignore[arg-type]
    )
    run = run_streams(seed, config, days, system, system.decide)
    return system, run


def population_auc(
    runs: SeedRuns, days: range, score: Callable[[dict[str, dict[str, float]]], dict[str, float]]
) -> float:
    """Mean per-day AUC over the eligible hulls of the random-picker run."""
    truth = runs.random_run.shadow_imos
    values = []
    for day in days:
        eligible = runs.random.eligible_by_day[day]
        features = {imo: runs.random.features_by_day[day][imo] for imo in eligible}
        scores = score(features)
        values.append(auc([scores[imo] for imo in eligible], [imo in truth for imo in eligible]))
    return statistics.mean(v for v in values if not math.isnan(v))


def scorer_scores(scorer: RiskScorer) -> Callable[[dict[str, dict[str, float]]], dict[str, float]]:
    return lambda features: {hull.imo: hull.score for hull in scorer.rank(features)}


def churn_scores(features: dict[str, dict[str, float]]) -> dict[str, float]:
    return {hull.imo: hull.score for hull in rank_by_churn_features(features)}


def selective_auc(rows: Sequence[LabelledRow], score: Callable[..., dict[str, float]]) -> float:
    scores = [score({row.imo: row.features})[row.imo] for row in rows]
    return auc(scores, [row.label for row in rows])


def fmt(values: Sequence[float]) -> str:
    return f"{statistics.mean(values):.3f} (SD {statistics.stdev(values):.3f})"


def main() -> None:
    logging.disable(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=None, help="path to a simulator YAML config")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--split-day", type=int, default=15)
    parser.add_argument(
        "--messages", type=int, default=2, help="AIS messages per hull-day (default 2, fast)"
    )
    parser.add_argument("--latency-messages", type=int, default=None)
    parser.add_argument("--save", default=None, help="write the frozen scorer here")
    args = parser.parse_args()

    base = load_config(args.config)
    config = replace(base, messages_per_hull_per_day=args.messages)
    budget = config.inspection_budget
    seeds = list(DEV_SEEDS)
    test_days = range(args.split_day, args.days)

    runs: dict[int, SeedRuns] = {}
    for seed in seeds:
        churn, churn_run = run_system(seed, config, args.days, "churn_rule")
        rand, rand_run = run_system(seed, config, args.days, "random")
        runs[seed] = SeedRuns(churn, churn_run, rand, rand_run)
        print(
            f"seed {seed}: churn P {primary_metric(churn_run, budget):.3f}, "
            f"random P {primary_metric(rand_run, budget):.3f}"
        )

    table: dict[str, dict[str, list[float]]] = {}

    def record(name: str, metric: str, value: float) -> None:
        table.setdefault(name, {}).setdefault(metric, []).append(value)

    for seed in seeds:
        others = frozenset(s for s in seeds if s != seed)
        split = TrainingSplit(others, args.split_day, frozenset({seed}))
        train = [r for s in others for r in runs[s].rows if r.day < args.split_day]
        test = [r for r in runs[seed].rows if r.day >= args.split_day]
        check_rows(test, split, "test")
        listings = [
            r
            for s in others
            for r in listing_rows(s, runs[s].random.features_by_day, range(args.split_day))
        ]

        record("random", "P", primary_metric(runs[seed].random_run, budget))
        record("churn_rule", "P", primary_metric(runs[seed].churn_run, budget))
        record("churn_rule", "population AUC", population_auc(runs[seed], test_days, churn_scores))
        record("churn_rule", "selective AUC", selective_auc(test, churn_scores))

        variants: list[tuple[str, RiskScorer, dict[str, object]]] = [
            ("scorer", train_scorer(train, split), {}),
            ("scorer, retrained on day 15", train_scorer(train, split), {"retrain_day": 15}),
            ("scorer without ship type (ablation)", train_scorer(train, split, NO_SHIP_TYPE), {}),
            ("scorer + agent features", train_scorer(train, split, FEATURE_NAMES), {}),
            ("scorer + listing labels (AUC only)", train_scorer([*train, *listings], split), {}),
        ]
        for name, model, extra in variants:
            if "AUC only" not in name:
                system, run = run_system(seed, config, args.days, "scorer", scorer=model, **extra)
                record(name, "P", primary_metric(run, budget))
                if extra:
                    continue
            population = population_auc(runs[seed], test_days, scorer_scores(model))
            record(name, "population AUC", population)
            record(name, "selective AUC", selective_auc(test, scorer_scores(model)))
        done = (f"{n} P {m['P'][-1]:.2f}" for n, m in table.items() if "P" in m)
        print(f"seed {seed}: " + ", ".join(done))

    print()
    print(f"{len(seeds)} development seeds, {args.days} days, {args.messages} AIS messages per "
          f"hull-day, text_signal {config.text_signal}, coupling_signal {config.coupling_signal}")
    print(f"| Method | P (catches per 20) | population AUC, days {args.split_day}-{args.days - 1} "
          "| selective AUC |")
    print("|---|---|---|---|")
    for name, metrics in table.items():
        cells = [
            fmt(metrics[m]) if m in metrics else "-"
            for m in ("P", "population AUC", "selective AUC")
        ]
        print(f"| {name} | " + " | ".join(cells) + " |")

    all_rows = [r for s in seeds for r in runs[s].rows]
    frozen = train_frozen_scorer(all_rows, args.days)
    print(
        f"\nfrozen scorer {frozen.info.version}: {frozen.info.rows} rows, "
        f"{frozen.info.positives} positive, seeds {list(frozen.info.train_seeds)}, "
        f"features {list(MODEL_FEATURES)}"
    )
    if args.save:
        frozen.save(args.save)
        print(f"saved to {args.save}")

    latency_config = replace(
        base,
        messages_per_hull_per_day=args.latency_messages or base.messages_per_hull_per_day,
    )
    system, _ = run_system(seeds[0], latency_config, args.split_day, "churn_rule")
    timings = []
    hulls = 0
    for _ in range(5):
        start = time.perf_counter()
        features = system.store.features(args.split_day)
        frozen.rank(features)
        timings.append(time.perf_counter() - start)
        hulls = len(features)
    print(
        f"latency, day {args.split_day}, {latency_config.messages_per_hull_per_day} AIS messages "
        f"per hull-day, {hulls} known hulls: feature build + scoring median "
        f"{statistics.median(timings) * 1000:.0f} ms (max {max(timings) * 1000:.0f} ms)"
    )


if __name__ == "__main__":
    main()
