"""Fleet generation for Simulator v1.

Builds a seeded day-0 fleet of hulls. A ``shadow_fraction`` of them are
shadow hulls, biased toward tanker ship types to match the pilot cohort
described in Section 1 of the Milestone 2 plan (97% tankers among shadow
hulls, 15% among the detained-only comparison group). A
``concurrent_mmsi_rate`` share of hulls, shadow and clean alike, start with a
second active MMSI, matching the "two MMSIs active at once" noise measured in
Section 2.1 of the plan.

Every hull also gets a **warm start** (``simulation_rules.md`` Section 1.2):
an age and the MMSIs it carried before day 0. Without it every hull starts
with one identifier, so on day 0 the churn rule ranks all hulls equally and
the baseline this project exists to beat is degenerate for the first days of
a run. ``simulator_history`` turns this history into AIS messages dated before
day 0, and the same sampler is what the replacement rule uses for a hull that
enters mid-run.

This module builds the day-0 state that the AIS stream (``simulator_ais``)
reads and mutates one simulated day at a time, and the single shadow hull
that replaces a caught one (``generate_replacement``). When a replacement
enters, and everything else about catches and cooldown, is decided by
``simulator_world``, and so is hull adaptation, which this module only
stores on the hull (``Hull.adapted_from_day``). The compliance and
inspection-result streams are generated elsewhere (``simulator_compliance``,
``simulator_world``).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from shifting_hulls.simrng import derive_rng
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

    ``age_years`` and ``prior_mmsis`` are the warm start: the MMSIs this hull
    carried before day 0, oldest first, over an age sampled from
    ``SimulatorConfig``. ``prior_mmsis`` never contains the current or the
    secondary identifier.

    ``adapted_from_day`` is hidden state for the adaptation rule
    (``simulation_rules.md`` Section 3): ``None`` while the hull has not
    adapted, otherwise the first day its adapted behaviour shows. Only
    ``simulator_world`` sets it.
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
    age_years: float = 0.0
    prior_mmsis: tuple[str, ...] = ()
    adapted_from_day: int | None = None

    def adapted_on(self, day: int) -> bool:
        """Whether this hull shows its adapted behaviour on ``day``."""
        return self.adapted_from_day is not None and self.adapted_from_day <= day


@dataclass
class Fleet:
    """A generated fleet and the seed it was built from.

    The seed is kept so AIS generation can derive per-hull, per-day random
    streams that depend only on (fleet seed, day, hull), never on process
    state (see ``shifting_hulls.simrng``).
    """

    seed: int
    hulls: list[Hull] = field(default_factory=list)


@dataclass(frozen=True)
class IdentityHistory:
    """The identity history a hull carries when it enters the simulation."""

    age_years: float
    prior_mmsis: tuple[str, ...]


def _poisson(rng: random.Random, mean: float) -> int:
    """Draw a count from a Poisson distribution with the given mean (Knuth).

    The means used here are small (a hull-year rate times an age in years, so
    well under 10), which keeps the loop cheap. A Poisson draw is the
    assumption being made: MMSI changes are treated as independent events at
    a fixed rate per year, which is what the pilot measured.
    """
    limit = math.exp(-mean)
    count = 0
    product = 1.0
    while True:
        product *= rng.random()
        if product <= limit:
            return count
        count += 1


def sample_identity_history(
    rng: random.Random,
    is_shadow: bool,
    config: SimulatorConfig,
    used_mmsi: set[str],
) -> IdentityHistory:
    """Draw an age and the prior MMSIs for a hull of the given kind.

    Used for every hull of the day-0 fleet and for each replacement hull that
    enters mid-run (``generate_replacement``): the spec requires both to be
    drawn from the same distribution, so both go through this function.

    ``used_mmsi`` is the shared pool of identifiers already taken; the retired
    ones are reserved from it so a prior MMSI can never collide with a live
    one. Callers that need a hull's history must pass the same pool the fleet
    was built with.
    """
    age_years = rng.uniform(config.warm_start_min_age_years, config.warm_start_max_age_years)
    per_year = (
        config.shadow_mmsi_churn_per_year
        if is_shadow
        else config.clean_mmsi_churn_per_year
    )
    prior_count = _poisson(rng, per_year * age_years)
    prior = tuple(random_mmsi(rng, used_mmsi) for _ in range(prior_count))
    return IdentityHistory(age_years=age_years, prior_mmsis=prior)


def _ship_type(rng: random.Random, is_shadow: bool, config: SimulatorConfig) -> int:
    tanker_rate = config.shadow_tanker_rate if is_shadow else config.clean_tanker_rate
    if rng.random() < tanker_rate:
        return rng.choice(TANKER_SHIP_TYPES)
    return rng.choice(OTHER_SHIP_TYPES)


def _new_hull(
    rng: random.Random,
    is_shadow: bool,
    config: SimulatorConfig,
    used_mmsi: set[str],
    used_imo: set[str],
) -> Hull:
    """Draw one hull's identity, type and day-0 motion state, without history.

    The order of the draws is fixed: the day-0 fleet of a given seed depends
    on it, so a change here changes every fleet that was ever generated.
    """
    secondary = (
        random_mmsi(rng, used_mmsi)
        if rng.random() < config.concurrent_mmsi_rate
        else None
    )
    return Hull(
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

    hulls = [
        _new_hull(rng, is_shadow, config, used_mmsi, used_imo)
        for is_shadow in shadow_flags
    ]

    # Warm start, in a second pass so the draws above are exactly what they
    # were before this existed: a fleet generated from a given seed keeps the
    # same hulls, identifiers and positions it had, and only gains the
    # history fields. Each hull's history uses its own derived stream, so one
    # hull's history does not depend on the order the others are processed in.
    for hull in hulls:
        history_rng = derive_rng(seed, "warm-start", hull.imo)
        history = sample_identity_history(
            history_rng, hull.is_shadow, config, used_mmsi
        )
        hull.age_years = history.age_years
        hull.prior_mmsis = history.prior_mmsis

    return Fleet(seed=seed, hulls=hulls)


def generate_replacement(
    seed: int,
    index: int,
    config: SimulatorConfig,
    used_mmsi: set[str],
    used_imo: set[str],
    *,
    is_shadow: bool = True,
) -> Hull:
    """Build the ``index``-th newcomer of a run of one kind (0 for the first).

    By default this is a shadow replacement for a caught hull. With
    ``is_shadow=False`` it is a clean newcomer from the matched clean turnover
    (``simulator_world``). Either way it is a new hull with a new IMO, drawn
    exactly like a day-0 hull of the same kind: the same identity, type and
    motion draws (``_new_hull``) and the same warm-start sampler, seeded the
    same way as on day 0 (``simulation_rules.md`` Section 1.2).

    The draws depend only on ``(seed, kind, index)``, not on which hull left
    or which method was running. So the n-th newcomer of each kind is the same
    hull for every method, which keeps the exogenous draws paired across
    methods as Section 6.1 asks. Shadow and clean newcomers use separate
    streams. ``used_mmsi`` and ``used_imo`` must hold every identifier already
    issued in the run, retired ones included; the new identifiers are reserved
    in them.
    """
    stream = "replacement" if is_shadow else "clean-newcomer"
    rng = derive_rng(seed, stream, index)
    hull = _new_hull(rng, is_shadow, config, used_mmsi, used_imo)
    history = sample_identity_history(
        derive_rng(seed, "warm-start", hull.imo), is_shadow, config, used_mmsi
    )
    hull.age_years = history.age_years
    hull.prior_mmsis = history.prior_mmsis
    return hull
