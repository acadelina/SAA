"""Measure the LLM identity resolver against the track-matching baseline (E13).

Run with:
    python -I scripts/analysis/measure_resolver.py --no-llm
    python -I scripts/analysis/measure_resolver.py

1. **Records.** The simulator publishes its streams for ``--days`` days on
   ``--seed`` (a development seed by default: the resolver prompt is developed
   on these) into the in-process system, which builds identity records from
   the published AIS exactly as the ``get_timeline`` tool does: one per
   (IMO, MMSI) pair. Only records whose AIS reported an IMO are used. The
   simulator reports a hull's true IMO whenever it reports one, so that IMO is
   the label (evaluation only); it is then removed from the record, or every
   pair would be decided by it.
2. **Pairs.** Half the pairs are positives, two records of one hull (with
   different MMSIs); half are negatives, two records of different hulls, half
   of them with the same ship type class so the type alone cannot decide.
   The order within a pair and of the pairs is random (``--pair-seed``).
3. **Scores.** ``resolver.track_match`` and, unless ``--no-llm``,
   ``resolver.llm_resolve`` on the LLM set by ``VLLM_BASE_URL`` and
   ``VLLM_MODEL``, give a verdict on each pair. Same hull is the positive
   class: precision, recall and F1, then calibration over confidence bins
   (count, mean confidence, share of verdicts that were right) and the
   expected calibration error. An LLM reply that is not a verdict counts as
   "different hulls" in precision, recall and F1, is counted separately, and
   is left out of the calibration table and its error: it has no confidence.

In this simulator a hull keeps its name and flag when it changes MMSI, so
the names can decide most pairs; the baseline does not read names.
"""

from __future__ import annotations

import argparse
import logging
import random
import time
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from shifting_hulls.features import IdentityGroup
from shifting_hulls.llm import LLMSettings, sync_client
from shifting_hulls.mcp_server import Resolve
from shifting_hulls.resolver import IdentityRecord, llm_resolve, track_match
from shifting_hulls.simulator_config import SimulatorConfig, load_config
from shifting_hulls.simulator_loop import run_streams
from shifting_hulls.stream_system import StreamSystem

#: Upper edges of the confidence bins; the first bin starts at 0.
BIN_EDGES = (0.5, 0.6, 0.7, 0.8, 0.9, 1.0)


@dataclass(frozen=True)
class Pair:
    """Two identity records and whether they are one hull (the label)."""

    left: IdentityRecord
    right: IdentityRecord
    same_hull: bool


def simulated_groups(seed: int, config: SimulatorConfig, days: int) -> list[IdentityGroup]:
    """The identity groups the system holds after ``days`` days of a random-picker run."""
    system = StreamSystem("random", seed, config.inspection_budget, config.clean_cooldown_days)
    run_streams(seed, config, days, system, system.decide)
    return system.store.groups(days)


def records_by_hull(groups: Iterable[IdentityGroup]) -> dict[str, list[IdentityRecord]]:
    """The records that reported an IMO, by that IMO, with the IMO removed."""
    by_hull: dict[str, list[IdentityRecord]] = defaultdict(list)
    for group in sorted(groups, key=lambda g: (g.imo or "", g.mmsi)):
        if group.imo is not None:
            record = IdentityRecord.from_group(group).model_copy(update={"imo": None})
            by_hull[group.imo].append(record)
    return dict(by_hull)


def build_pairs(
    by_hull: dict[str, list[IdentityRecord]], n_pairs: int, rng: random.Random
) -> list[Pair]:
    """``n_pairs`` labelled pairs: half positives, half negatives (half of those same type)."""
    hulls = sorted(by_hull)
    multi = [imo for imo in hulls if len(by_hull[imo]) >= 2]
    n_positive = n_pairs // 2
    n_negative = n_pairs - n_positive
    if len(multi) < n_positive or len(hulls) < 2:
        raise ValueError(
            f"{len(multi)} hulls with two or more records, fewer than {n_positive} positives"
        )
    pairs = []
    for imo in rng.sample(multi, n_positive):
        left, right = rng.sample(by_hull[imo], 2)
        pairs.append(Pair(left, right, True))

    def tanker(imo: str) -> bool:
        return by_hull[imo][0].tanker

    for number in range(n_negative):
        first = rng.choice(hulls)
        others = [imo for imo in hulls if imo != first]
        if number < n_negative // 2:
            same_type = [imo for imo in others if tanker(imo) == tanker(first)]
            others = same_type or others
        second = rng.choice(others)
        pairs.append(Pair(rng.choice(by_hull[first]), rng.choice(by_hull[second]), False))

    pairs = [Pair(p.right, p.left, p.same_hull) if rng.random() < 0.5 else p for p in pairs]
    rng.shuffle(pairs)
    return pairs


def resolve_all(pairs: Sequence[Pair], resolve: Resolve, name: str) -> list[dict[str, Any]]:
    """Every pair's verdict, with progress every ten pairs (the LLM takes seconds a pair)."""
    verdicts = []
    start = time.perf_counter()
    for number, pair in enumerate(pairs, start=1):
        verdicts.append(resolve([pair.left, pair.right]))
        if number % 10 == 0 or number == len(pairs):
            elapsed = time.perf_counter() - start
            print(f"  {name}: {number}/{len(pairs)} pairs, {elapsed:.0f} s", flush=True)
    return verdicts


def f1_scores(pairs: Sequence[Pair], verdicts: Sequence[dict[str, Any]]) -> dict[str, float]:
    """Precision, recall and F1 with "same hull" as the positive class."""
    tp = sum(p.same_hull and v["same_hull"] for p, v in zip(pairs, verdicts, strict=True))
    fp = sum(not p.same_hull and v["same_hull"] for p, v in zip(pairs, verdicts, strict=True))
    fn = sum(p.same_hull and not v["same_hull"] for p, v in zip(pairs, verdicts, strict=True))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def calibration(
    pairs: Sequence[Pair], verdicts: Sequence[dict[str, Any]]
) -> tuple[list[tuple[str, int, float, float]], float]:
    """Rows of (bin, count, mean confidence, accuracy) and the expected calibration error.

    Verdicts with an ``"error"`` (no verdict, so no confidence) are left out.
    """
    scored = [(p, v) for p, v in zip(pairs, verdicts, strict=True) if not v.get("error")]
    bins: dict[int, list[tuple[float, bool]]] = defaultdict(list)
    for pair, verdict in scored:
        confidence = float(verdict["confidence"])
        index = next(i for i, edge in enumerate(BIN_EDGES) if confidence < edge or edge == 1.0)
        bins[index].append((confidence, verdict["same_hull"] == pair.same_hull))
    rows = []
    ece = 0.0
    for index, upper in enumerate(BIN_EDGES):
        members = bins.get(index, [])
        lower = BIN_EDGES[index - 1] if index else 0.0
        label = f"[{lower:.1f}, {upper:.1f}{']' if upper == 1.0 else ')'}"
        if not members:
            rows.append((label, 0, float("nan"), float("nan")))
            continue
        mean_confidence = sum(c for c, _ in members) / len(members)
        accuracy = sum(right for _, right in members) / len(members)
        rows.append((label, len(members), mean_confidence, accuracy))
        ece += len(members) / len(scored) * abs(accuracy - mean_confidence)
    return rows, ece


def report(name: str, pairs: Sequence[Pair], verdicts: Sequence[dict[str, Any]]) -> None:
    scores = f1_scores(pairs, verdicts)
    errors = sum(1 for v in verdicts if v.get("error"))
    print(
        f"\n{name}: precision {scores['precision']:.3f}, recall {scores['recall']:.3f}, "
        f"F1 {scores['f1']:.3f}" + (f"; {errors} replies were not a verdict" if errors else "")
    )
    rows, ece = calibration(pairs, verdicts)
    if errors:
        print(f"  calibration over the {len(verdicts) - errors} verdicts; those {errors} left out")
    print(f"  {'confidence':<12} {'count':>5} {'mean conf':>9} {'accuracy':>8}")
    for label, count, mean_confidence, accuracy in rows:
        print(f"  {label:<12} {count:>5} {mean_confidence:>9.3f} {accuracy:>8.3f}")
    print(f"  expected calibration error {ece:.3f}")


def main() -> None:
    logging.disable(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=1001, help="simulator seed (default 1001)")
    parser.add_argument("--days", type=int, default=1, help="simulated days before the records")
    parser.add_argument(
        "--messages", type=int, default=2, help="AIS messages per hull-day (default 2, fast)"
    )
    parser.add_argument("--config", default=None, help="path to a simulator YAML config")
    parser.add_argument("--pairs", type=int, default=30, help="labelled pairs (default 30)")
    parser.add_argument("--pair-seed", type=int, default=0, help="seed of the pair sampling")
    parser.add_argument("--no-llm", action="store_true", help="score the baseline only")
    args = parser.parse_args()

    settings = None
    if not args.no_llm:
        try:
            settings = LLMSettings.from_env()
        except ValueError as exc:
            raise SystemExit(f"{exc}; or pass --no-llm for the baseline only") from exc

    config = replace(load_config(args.config), messages_per_hull_per_day=args.messages)
    by_hull = records_by_hull(simulated_groups(args.seed, config, args.days))
    pairs = build_pairs(by_hull, args.pairs, random.Random(args.pair_seed))
    positives = sum(p.same_hull for p in pairs)
    same_type = sum(not p.same_hull and p.left.tanker == p.right.tanker for p in pairs)
    print(
        f"seed {args.seed}, {args.days} day(s): {len(by_hull)} hulls with reported IMOs; "
        f"{len(pairs)} pairs, {positives} same hull, {len(pairs) - positives} different "
        f"({same_type} of them the same ship type)"
    )

    report("track_match", pairs, [track_match([p.left, p.right]) for p in pairs])
    if settings is not None:
        client = sync_client(settings)

        def resolve(records: Sequence[IdentityRecord]) -> dict[str, Any]:
            return llm_resolve(records, client, settings)

        start = time.perf_counter()
        verdicts = resolve_all(pairs, resolve, settings.model)
        seconds = time.perf_counter() - start
        report(f"llm_resolve ({settings.model})", pairs, verdicts)
        print(f"  {seconds / len(pairs):.1f} s per pair")


if __name__ == "__main__":
    main()
