"""Measure what the compliance stream reveals about the label, at each signal strength (E8).

Runs the simulator in-process (no Redis or database) on the development
seeds, 30 days each, with a random picker driving the inspections so that
catches and replacements happen at the baseline rate. For each sweep value
s (``text_signal = coupling_signal = s``, ``simulation_rules.md`` 4.3) it
reports, separately for shadow and clean hulls:

* events per hull-day (spec 4.2's s = 0 check: these must match), over all
  hull-days and over the hulls whose thinning windows (W days from each
  coupled change, D19) all close inside the run while the hull is in the
  fleet. A hull caught, or a run ending, inside a window keeps the coupled
  event's lead, so only the second figure should match at every s;
* the share of in-run identity changes (churn and newcomers' entry
  hand-overs) with a matching event (same IMO or MMSI, published within
  1 day; spec 2.2), which is the coupling channel;
* the share of hulls whose registry remark names one of their real prior
  MMSIs, which is the text channel, and the share with any remark.

The picker reads the hidden eligibility, which is fine here: it only drives
the run, and nothing it does feeds the measurements. AIS volume is cut to
one message per hull-day because nothing measured depends on it (churn and
compliance draws do not).

Usage:
    python -I scripts/analysis/measure_compliance_stream.py
    python -I scripts/analysis/measure_compliance_stream.py --seeds 1001 --days 10
"""

from __future__ import annotations

import argparse
import re
from collections import defaultdict
from dataclasses import replace

from shifting_hulls.simrng import derive_rng
from shifting_hulls.simulator_compliance import MATCH_WINDOW, ComplianceStream
from shifting_hulls.simulator_config import DEV_SEEDS, SimulatorConfig
from shifting_hulls.simulator_world import SimulatedWorld

SWEEP = (0.0, 0.25, 0.5, 1.0)
_MMSI_IN_TEXT = re.compile(r"MMSI ([0-9]{9})")


def measure(seed: int, config: SimulatorConfig, days: int) -> dict[str, list[int]]:
    """Counts for one run, keyed by measure; each value is [shadow, clean]."""
    world = SimulatedWorld(seed, config)
    stream = ComplianceStream(seed, config)
    rng = derive_rng(seed, "random-picker", 0)
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    subjects: set[str] = set()
    hull_days: dict[str, int] = defaultdict(int)
    hull_events: dict[str, int] = defaultdict(int)
    change_days: dict[str, list[int]] = defaultdict(list)

    def tally(name: str, is_shadow: bool, amount: int = 1) -> None:
        counts[name][0 if is_shadow else 1] += amount

    for day in range(days):
        world.start_day(day)
        eligible = [imo for imo in world.in_service_imos() if world.is_eligible(imo, day)]
        world.inspect(day, rng.sample(eligible, config.inspection_budget), f"p-{day:04d}")
        world.generate_ais(day)
        changes = world.identity_changes(day)
        events = stream.generate_day(day, world.fleet.hulls, changes)
        for hull in world.fleet.hulls:
            tally("hull_days", hull.is_shadow)
            hull_days[hull.imo] += 1
        for event in events:
            subjects.add(stream.subject(event.event_id))
            hull_events[stream.subject(event.event_id)] += 1
            tally("events", world.hull(stream.subject(event.event_id)).is_shadow)
        for change in changes:
            if change.kind == "warm_start":
                continue  # Not coupled (D19); the column is about in-run changes.
            shadow = world.hull(change.imo).is_shadow
            change_days[change.imo].append(change.day)
            tally("changes", shadow)
            # Events about a change are drawn on its day, so the day's events suffice.
            matched = any(
                (event.imo == change.imo or event.mmsi == change.new_mmsi)
                and change.at <= event.publish_time < change.at + MATCH_WINDOW
                for event in events
            )
            tally("matched_changes", shadow, int(matched))
        world.end_day(day)

    for imo, in_fleet in hull_days.items():
        left = world.left_day(imo)
        # The last day a hull draws events: its catch day, the day before its
        # retirement, or the run's last day.
        last = days - 1 if left is None else left - (world.caught_day(imo) is None)
        is_shadow = world.hull(imo).is_shadow
        if all(day + stream.thinning_days - 1 <= last for day in change_days[imo]) or not is_shadow:
            tally("complete_hull_days", is_shadow, in_fleet)
            tally("complete_events", is_shadow, hull_events[imo])

    for imo in subjects:
        hull = world.hull(imo)
        remark = stream.remark(hull)
        tally("hulls_with_events", hull.is_shadow)
        tally("any_remark", hull.is_shadow, int(remark is not None))
        named = set(_MMSI_IN_TEXT.findall(remark or ""))
        tally("true_identity_remark", hull.is_shadow, int(bool(named & set(hull.prior_mmsis))))
    return counts


def _share(counts: dict[str, list[int]], top: str, bottom: str, index: int) -> str:
    denominator = counts[bottom][index]
    return "n/a" if denominator == 0 else f"{counts[top][index] / denominator:.3f}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", default=list(DEV_SEEDS))
    parser.add_argument("--days", type=int, default=30)
    args = parser.parse_args()

    print(
        "s     group   events/hull-day  complete windows  matched changes (n)  "
        "remark names real prior  any remark"
    )
    for strength in SWEEP:
        config = replace(
            SimulatorConfig(),
            text_signal=strength,
            coupling_signal=strength,
            messages_per_hull_per_day=1,
        )
        total: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for seed in args.seeds:
            for name, (shadow, clean) in measure(seed, config, args.days).items():
                total[name][0] += shadow
                total[name][1] += clean
        for index, group in ((0, "shadow"), (1, "clean")):
            print(
                f"{strength:<5} {group:<7} {_share(total, 'events', 'hull_days', index):>15}  "
                f"{_share(total, 'complete_events', 'complete_hull_days', index):>16}  "
                f"{_share(total, 'matched_changes', 'changes', index):>8} "
                f"({total['changes'][index]:>5})     "
                f"{_share(total, 'true_identity_remark', 'hulls_with_events', index):>21}  "
                f"{_share(total, 'any_remark', 'hulls_with_events', index):>10}"
            )


if __name__ == "__main__":
    main()
