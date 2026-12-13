"""Configuration for Simulator v1: fleet generation and the AIS stream.

Defaults match the notation and calibration sections of
``docs/specs/simulation_rules.md`` (N = 1000 hulls, 5% shadow at day 0) and
the measured marginals in Section 2 and Section 5 of the Milestone 2 plan:
MMSI churn, concurrent MMSIs and the Danish AIS missing-field rates. The
fleet, the AIS stream and the inspection rules of ``simulation_rules.md``
Section 1 (``simulator_world``) are configured here. Compliance events, hull
adaptation and the signal-strength channels are later milestones and are not
modelled yet.

Every field has a default so ``SimulatorConfig()`` alone is a valid
configuration; a YAML file only needs to list the values it overrides.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

#: Development seeds: prompt tuning, threshold choice, scorer training,
#: debugging. Never used for a reported result (simulation_rules.md 6.1).
DEV_SEEDS: tuple[int, ...] = tuple(range(1001, 1006))

#: Evaluation seeds: the main experiment and every reported result, and
#: nothing else (simulation_rules.md 6.1).
EVALUATION_SEEDS: tuple[int, ...] = tuple(range(2001, 2011))


@dataclass(frozen=True)
class SimulatorConfig:
    """Parameters for fleet generation and AIS stream emission.

    Attributes are grouped as they appear in the plan: fleet size and
    composition, then AIS stream timing and noise, then the measured
    calibration rates.
    """

    # Fleet (docs/specs/simulation_rules.md, Notation; plan Section 2.2)
    n_hulls: int = 1000
    shadow_fraction: float = 0.05

    # Cohort composition (plan Section 1: pilot cohort is 97% tankers among
    # shadow hulls and 15% among the detained-only comparison group).
    shadow_tanker_rate: float = 0.97
    clean_tanker_rate: float = 0.15

    # AIS stream timing and noise (plan Section 2.2)
    messages_per_hull_per_day: int = 20
    ais_off_prob: float = 0.05
    position_jump_prob: float = 0.01

    # Measured marginals (plan Section 2.1 and 2.3; simulation_rules.md
    # Section 5). MMSI churn is per vessel-year; the generator converts it to
    # a daily probability.
    shadow_mmsi_churn_per_year: float = 0.65
    clean_mmsi_churn_per_year: float = 0.18
    concurrent_mmsi_rate: float = 0.175

    # Warm start (simulation_rules.md 1.2). Day-0 hulls and replacement hulls
    # carry a prior identity history, drawn from the distribution below, so
    # that identity-churn features are not degenerate at the start of a run.
    # Only the churn rates above are measured. The age bounds are an
    # assumption: the AIS era is about 14 years, and hulls younger than a
    # year have had little opportunity to churn. The number of prior MMSIs is
    # then a Poisson draw at the hull's per-year rate over its age, and
    # ``history_messages_per_mmsi`` sets how many AIS messages each retired
    # identity leaves behind. See ``docs/specs/simulation_rules.md``
    # Section 5.
    warm_start_min_age_years: float = 1.0
    warm_start_max_age_years: float = 14.0
    history_messages_per_mmsi: int = 4

    # Missing or placeholder AIS fields, measured on one day of Danish AIS
    # (plan Section 2.1). ``nav_status`` has no real "missing" value in the
    # schema (it is a required 0-15 code), so the generator uses AIS code 15,
    # "not defined", as the placeholder for a missing reading.
    draft_missing_rate: float = 0.28
    nav_status_missing_rate: float = 0.17
    imo_missing_rate: float = 0.42

    @property
    def n_shadow(self) -> int:
        """Number of shadow hulls at day 0, rounded to the nearest whole hull."""
        return round(self.n_hulls * self.shadow_fraction)

    # Inspections, catches and cooldown (simulation_rules.md Section 1, and
    # the config sketch in Section 3.3). Kept in one block, after the fleet
    # and AIS settings, and checked by ``__post_init__``.
    #
    # K, the number of hulls in every daily plan (Notation).
    inspection_budget: int = 20
    # What happens to a caught shadow hull (Section 1.2). Only
    # "remove_and_replace" is supported; anything else is rejected.
    caught_shadow_action: str = "remove_and_replace"
    # Days from a catch on day d to the replacement's entry, before the
    # decision on day d + delay (Sections 1.2 and 1.4). At least 1.
    replacement_delay_days: int = 1
    # A clean hull inspected on day d is eligible again from day d + this
    # (Section 1.3). 0 means no cooldown.
    clean_cooldown_days: int = 7
    # Clean turnover (Section 1.2, changed 13 Dec 2026, proposed). With
    # "matched", each day's catches also retire (N - S) / S clean hulls per
    # catch, chosen at random, and new clean hulls enter alongside the
    # shadow replacements, so newcomers are shadow at the fleet's base rate
    # S / N. "none" brings in shadow replacements only, which makes every
    # newcomer a shadow hull; keep it for sensitivity runs.
    clean_turnover: str = "matched"

    def __post_init__(self) -> None:
        _check_inspection_settings(self)


#: The only value of ``caught_shadow_action`` the spec allows (Section 1.2).
SUPPORTED_CAUGHT_SHADOW_ACTIONS: tuple[str, ...] = ("remove_and_replace",)

#: Values of ``clean_turnover``; the first is the default.
SUPPORTED_CLEAN_TURNOVER: tuple[str, ...] = ("matched", "none")


def _require_int(name: str, value: object, minimum: int) -> None:
    # bool is a subclass of int, and YAML turns "yes" into True.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}, got {value}")


def _check_inspection_settings(config: SimulatorConfig) -> None:
    """Reject inspection settings the rules in Section 1 do not define."""
    if config.caught_shadow_action not in SUPPORTED_CAUGHT_SHADOW_ACTIONS:
        raise ValueError(
            f"caught_shadow_action {config.caught_shadow_action!r} is not supported; "
            f"the only supported value is {SUPPORTED_CAUGHT_SHADOW_ACTIONS[0]!r} "
            "(simulation_rules.md 1.2)"
        )
    if config.clean_turnover not in SUPPORTED_CLEAN_TURNOVER:
        raise ValueError(
            f"clean_turnover {config.clean_turnover!r} is not supported; "
            f"use one of {', '.join(SUPPORTED_CLEAN_TURNOVER)}"
        )
    _require_int("inspection_budget", config.inspection_budget, 1)
    _require_int("replacement_delay_days", config.replacement_delay_days, 1)
    _require_int("clean_cooldown_days", config.clean_cooldown_days, 0)


def load_config(path: str | Path | None) -> SimulatorConfig:
    """Load a ``SimulatorConfig`` from a YAML file, or the defaults if ``path`` is ``None``.

    The YAML file only needs to set the fields it overrides; every field
    missing from it keeps its ``SimulatorConfig`` default. An empty or
    missing-but-present file yields the defaults.
    """
    if path is None:
        return SimulatorConfig()
    raw: Any = yaml.safe_load(Path(path).read_text())
    data: dict[str, Any] = raw or {}
    return SimulatorConfig(**data)
