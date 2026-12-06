"""Fleet generation for Simulator v1.

Builds a seeded day-0 fleet of hulls. A ``shadow_fraction`` of them are
shadow hulls, biased toward tanker ship types to match the pilot cohort
described in Section 1 of the Milestone 2 plan (97% tankers among shadow
hulls, 15% among the detained-only comparison group). A
``concurrent_mmsi_rate`` share of hulls, shadow and clean alike, start with a
second active MMSI, matching the "two MMSIs active at once" noise measured in
Section 2.1 of the plan.

Catches, replacement, cooldown, hull adaptation and the compliance and
inspection-result streams are later milestones and are not modelled here;
this module only builds the day-0 state that the AIS stream (``simulator_ais``)
reads and mutates one simulated day at a time.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from shifting_hulls.simulator_config import SimulatorConfig
from shifting_hulls.simulator_identities import (
    random_call_sign,
    random_flag,
    random_imo,
    random_mmsi,
    random_name,
)

#: AIS ship-type codes for tankers (70-79 is cargo, 80-89 is tanker).
TANKER_SHIP_TYPES = tuple(range(80, 90))
OTHER_SHIP_TYPES = tuple(range(60, 80))


@dataclass
class Hull:
    """One vessel's identity and motion state.

    ``mmsi`` is the hull's current primary identifier; AIS churn
    (``simulator_ais``) reassigns it in place. ``secondary_mmsi`` is a second
    identifier active concurrently with the primary one, for the share of
    hulls calibrated to show two active MMSIs; it is fixed at fleet
    generation and does not change.
    """

    imo: str
    mmsi: str
    secondary_mmsi: str | None
    name: str
    flag: str
    call_sign: str
    ship_type: int
    is_shadow: bool
    lat: float
    lon: float
    sog: float
    cog: float
    draft: float


@dataclass
class Fleet:
    """A generated fleet and the seed it was built from.

    The seed is kept so AIS generation can derive per-hull, per-day random
    streams that depend only on (fleet seed, day, hull), never on process
    state (see ``shifting_hulls.simrng``).
    """

    seed: int
    hulls: list[Hull] = field(default_factory=list)


def _ship_type(rng: random.Random, is_shadow: bool, config: SimulatorConfig) -> int:
    tanker_rate = config.shadow_tanker_rate if is_shadow else config.clean_tanker_rate
    if rng.random() < tanker_rate:
        return rng.choice(TANKER_SHIP_TYPES)
    return rng.choice(OTHER_SHIP_TYPES)


def generate_fleet(seed: int, config: SimulatorConfig | None = None) -> Fleet:
    """Build a deterministic day-0 fleet of ``config.n_hulls`` hulls.

    Exactly ``config.n_shadow`` hulls are marked shadow; the rest are clean.
    Calling this twice with the same ``seed`` and ``config`` produces hulls
    with identical fields in the same order.
    """
    config = config or SimulatorConfig()
    rng = random.Random(seed)

    used_mmsi: set[str] = set()
    used_imo: set[str] = set()

    n_shadow = config.n_shadow
    shadow_flags = [True] * n_shadow + [False] * (config.n_hulls - n_shadow)
    rng.shuffle(shadow_flags)

    hulls: list[Hull] = []
    for is_shadow in shadow_flags:
        secondary = (
            random_mmsi(rng, used_mmsi)
            if rng.random() < config.concurrent_mmsi_rate
            else None
        )
        hulls.append(
            Hull(
                imo=random_imo(rng, used_imo),
                mmsi=random_mmsi(rng, used_mmsi),
                secondary_mmsi=secondary,
                name=random_name(rng),
                flag=random_flag(rng),
                call_sign=random_call_sign(rng),
                ship_type=_ship_type(rng, is_shadow, config),
                is_shadow=is_shadow,
                lat=rng.uniform(-60.0, 60.0),
                lon=rng.uniform(-180.0, 180.0),
                sog=rng.uniform(0.0, 18.0),
                cog=rng.uniform(0.0, 360.0),
                draft=rng.uniform(4.0, 16.0),
            )
        )
    return Fleet(seed=seed, hulls=hulls)
