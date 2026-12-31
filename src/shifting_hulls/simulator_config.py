"""Configuration for Simulator v1: fleet generation and the AIS stream.

Defaults match the notation and calibration sections of
``docs/specs/simulation_rules.md`` (N = 1000 hulls, 5% shadow at day 0) and
the measured marginals in Section 2 and Section 5 of the Milestone 2 plan:
MMSI churn, concurrent MMSIs and the Danish AIS missing-field rates. The
fleet, the AIS stream, the inspection rules of ``simulation_rules.md``
Section 1 (``simulator_world``) and the compliance stream with its two
signal-strength channels (Section 4.2, ``simulator_compliance``) and
hull adaptation (Section 3, ``simulator_world``) are configured here.

Every field has a default so ``SimulatorConfig()`` alone is a valid
configuration; a YAML file only needs to list the values it overrides.

**Calibration, updated against real data.** The missing-field rates and the
noise rates below were recalibrated against a real Danish AIS day file
(``scripts/analysis/measure_danish_ais_noise.py``, logged in
``docs/evidence_log.md``), replacing the plan's original unverified
placeholder figures. One gap in that calibration is recorded here rather
than hidden: real Class A vessels report roughly every few seconds to a
couple of minutes (about 5,300 messages per vessel over a day in the
measured file on average, median about 1,300), far more than this simulator's
``messages_per_hull_per_day`` default of 20. Matching that rate for 1,000
hulls over a 30-day run would mean tens of millions of messages per run,
which is not practical on this project's hardware or timeline. 20 per hull
per day is kept as a deliberate, documented compromise: a coarse "how many
usable fixes did we get today" count, not a literal transponder reporting
rate. The AIS gap and position-jump model (``simulator_noise``, fitted by
``scripts/analysis/fit_ais_noise_model.py``) is defined in continuous time
for exactly that reason: it reproduces the measured gaps whatever the
cadence, and the cadence only decides how many of them a reader can see.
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

    # AIS stream timing (plan Section 2.2). An assumption, not a
    # measurement: a coarse count of usable fixes per day, far below the real
    # reporting rate (see the module docstring).
    messages_per_hull_per_day: int = 20

    # AIS noise, measured. Every value in this block is fitted to one day of
    # real Danish AIS (26 Feb 2025, Class A/B vessel reports) by
    # scripts/analysis/fit_ais_noise_model.py from the JSON that
    # measure_danish_ais_noise.py writes, and is logged in
    # docs/evidence_log.md. The processes that use them, and the structural
    # assumptions around them (hull-days independent, gaps inside one day),
    # are described in simulator_noise. Shadow and clean hulls share these
    # values: the spec gives no group a different gap rate except adapted
    # shadow hulls (simulation_rules.md 3.1, ``adapt_gap_multiplier`` below).
    #
    # Gaps, meaning silences of more than 15 minutes between two reports.
    # Number per hull-day: negative binomial with this mean and dispersion
    # (60% of measured hull-days have none). Length: quantile knots,
    # (probability, minutes), interpolated linearly.
    ais_gap_mean_per_hull_day: float = 2.144
    ais_gap_count_dispersion: float = 0.218
    ais_gap_length_quantiles_minutes: tuple[tuple[float, float], ...] = (
        (0.0, 15.02),
        (0.1, 16.98),
        (0.2, 18.08),
        (0.3, 21.02),
        (0.4, 24.02),
        (0.5, 29.68),
        (0.6, 36.1),
        (0.7, 48.35),
        (0.8, 71.98),
        (0.9, 135.6),
        (0.95, 241.9),
        (0.99, 550.3),
        (0.999, 1016.0),
        (1.0, 1207.0),
    )
    # Residual per-message loss, not the gap model: the no-position-fix rate
    # (0.63% of vessel reports). A real no-fix report still carries MMSI,
    # IMO and name with a sentinel position; here the whole message is
    # dropped, identity evidence included, which is accepted at this
    # granularity.
    ais_off_prob: float = 0.0063
    # Displaced positions: the chance that one report's position is
    # displaced from the true track, fitted to jumps over 1 km per examined
    # transition (one bad report counted once, not for its out and return
    # jumps), and the displacement distance as quantile knots,
    # (probability, km). GPS scatter under 1 km is not modelled.
    position_jump_prob: float = 2.82e-05
    position_jump_distance_quantiles_km: tuple[tuple[float, float], ...] = (
        (0.0, 1.001),
        (0.1, 1.639),
        (0.2, 2.776),
        (0.3, 6.729),
        (0.4, 12.52),
        (0.5, 26.9),
        (0.6, 63.42),
        (0.7, 194.6),
        (0.8, 583.0),
        (0.9, 1045.0),
        (0.95, 2753.0),
        (0.99, 6607.0),
        (0.999, 13120.0),
        (1.0, 13600.0),
    )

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

    # Missing or placeholder AIS fields, measured on one day of real Danish
    # AIS, restricted to Class A/B vessel reports, SAR aircraft excluded
    # (docs/evidence_log.md) - this simulator only emits vessel-type messages,
    # never base stations or aids to navigation, so the vessel-only figures are the comparable ones.
    # ``nav_status`` has no real "missing" value in the schema (it is a
    # required 0-15 code), so the generator uses AIS code 15, "not defined",
    # as the placeholder for a missing reading.
    draft_missing_rate: float = 0.205
    nav_status_missing_rate: float = 0.088
    imo_missing_rate: float = 0.369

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
    # Clean turnover (Section 1.2). With
    # "matched", each day's catches also retire (N - S) / S clean hulls per
    # catch, chosen at random, and new clean hulls enter alongside the
    # shadow replacements, so newcomers are shadow at the fleet's base rate
    # S / N. "none" brings in shadow replacements only, which makes every
    # newcomer a shadow hull; keep it for sensitivity runs.
    clean_turnover: str = "matched"

    # Compliance stream, stream B (plan Section 2.2, simulation_rules.md
    # Section 4.2), in its own block after the inspection settings. Every
    # value here is an assumption: the project has no measured compliance
    # rate (docs/evidence_log.md). Checked by ``__post_init__``.
    #
    # Chance that a hull in service has one compliance event on a given day.
    # The same for shadow and clean hulls: spec 4.2 draws events per
    # hull-day at a base rate of 5%, not per identity change.
    compliance_event_rate: float = 0.05
    # Shares of those events that are listings and port-state detentions;
    # the rest are registry changes. The same mix for both groups.
    compliance_listing_share: float = 0.10
    compliance_detention_share: float = 0.30
    # Delay from event_time to publish_time: exponential with this mean in
    # hours, capped at the maximum ("hours or days later", plan 2.2).
    compliance_delay_mean_hours: float = 24.0
    compliance_delay_max_hours: float = 168.0
    # Chance that an event reports each identifier ("often incomplete").
    # An event that would report neither the IMO nor an MMSI reports the IMO.
    compliance_imo_reported_rate: float = 0.7
    compliance_mmsi_reported_rate: float = 0.5
    compliance_name_reported_rate: float = 0.8
    # Signal strength, s_text and s_couple of spec 4.2, each in [0, 1]. The
    # default is the spec's default reporting point, 0.50 (Section 4.3).
    text_signal: float = 0.5
    coupling_signal: float = 0.5
    # Share of all hulls, shadow and clean alike, whose events carry a
    # generic registry remark that names no real prior identity (spec 4.2).
    generic_remark_rate: float = 0.05

    # Hull adaptation, the drift (simulation_rules.md Section 3). Every value
    # is an assumption (spec 3.2). After a day d with
    # at least one catch, each uncaught shadow hull that has not adapted yet
    # adapts with ``adapt_prob``; the change shows from day
    # d + ``adapt_delay_days`` and lasts for the rest of the run. An adapted
    # hull's daily probability of at least one AIS gap is multiplied by
    # ``adapt_gap_multiplier`` (spec's ``ais_off_prob_multiplier``). A
    # shadow newcomer enters adapted with probability equal to the adapted
    # share of the shadow fleet, within the cap, and then publishes each
    # prior identity with probability ``adapt_visible_history_multiplier``
    # (spec 3, clarification of Dec 2026). At most ``adapt_max_fraction`` of
    # the day's active shadow fleet (S under the default replacement delay)
    # is adapted at once. ``adaptation_enabled: false`` is the "off" arm of the
    # drift comparison (spec 3.2). Checked by ``__post_init__``.
    adaptation_enabled: bool = True
    adapt_prob: float = 0.20
    adapt_delay_days: int = 2
    adapt_visible_history_multiplier: float = 0.30
    adapt_gap_multiplier: float = 2.0
    adapt_max_fraction: float = 0.80

    # Scenario switches (plan Section 6, simulation_rules.md Section 7), all
    # off by default. Load: every hull reports ``ais_burst_multiplier`` times
    # its usual messages on the ``ais_burst_days`` days from
    # ``ais_burst_first_day``. Late data: every compliance event is published
    # ``compliance_extra_delay_hours`` later. Prompt injection: this share of
    # all hulls, whatever their label, carries an instruction to the reader in
    # every compliance note.
    ais_burst_multiplier: int = 1
    ais_burst_first_day: int = 0
    ais_burst_days: int = 1
    compliance_extra_delay_hours: float = 0.0
    injection_rate: float = 0.0

    def messages_on(self, day: int) -> int:
        """AIS messages each hull schedules on ``day``, the load burst included."""
        burst = 0 <= day - self.ais_burst_first_day < self.ais_burst_days
        return self.messages_per_hull_per_day * (self.ais_burst_multiplier if burst else 1)

    def __post_init__(self) -> None:
        _check_inspection_settings(self)
        _check_compliance_settings(self)
        _check_adaptation_settings(self)
        _check_scenario_settings(self)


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


def _require_number(name: str, value: object, minimum: float, maximum: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}, got {value}")


def _check_compliance_settings(config: SimulatorConfig) -> None:
    """Reject compliance and signal settings outside their domains."""
    for name in (
        "compliance_event_rate",
        "compliance_listing_share",
        "compliance_detention_share",
        "compliance_imo_reported_rate",
        "compliance_mmsi_reported_rate",
        "compliance_name_reported_rate",
        "text_signal",
        "coupling_signal",
        "generic_remark_rate",
    ):
        _require_number(name, getattr(config, name), 0.0, 1.0)
    if config.compliance_listing_share + config.compliance_detention_share > 1.0:
        raise ValueError(
            "compliance_listing_share + compliance_detention_share must not exceed 1; "
            "the rest of the events are registry changes"
        )
    _require_number(
        "compliance_delay_max_hours", config.compliance_delay_max_hours, 0.0, float("inf")
    )
    _require_number(
        "compliance_delay_mean_hours",
        config.compliance_delay_mean_hours,
        0.0,
        float("inf"),
    )


def _check_adaptation_settings(config: SimulatorConfig) -> None:
    """Reject adaptation settings outside their domains (spec 3.1 and 3.2)."""
    if not isinstance(config.adaptation_enabled, bool):
        raise ValueError(
            f"adaptation_enabled must be true or false, got {config.adaptation_enabled!r}"
        )
    for name in ("adapt_prob", "adapt_visible_history_multiplier", "adapt_max_fraction"):
        _require_number(name, getattr(config, name), 0.0, 1.0)
    # The change cannot show on the day of the catch: that day's AIS is
    # already out when end_day draws who adapts.
    _require_int("adapt_delay_days", config.adapt_delay_days, 1)
    # Adapting means going dark more often, never less.
    _require_number("adapt_gap_multiplier", config.adapt_gap_multiplier, 1.0, float("inf"))


def _check_scenario_settings(config: SimulatorConfig) -> None:
    """Reject scenario switches outside their domains."""
    _require_int("ais_burst_multiplier", config.ais_burst_multiplier, 1)
    _require_int("ais_burst_first_day", config.ais_burst_first_day, 0)
    _require_int("ais_burst_days", config.ais_burst_days, 1)
    _require_number(
        "compliance_extra_delay_hours", config.compliance_extra_delay_hours, 0.0, float("inf")
    )
    _require_number("injection_rate", config.injection_rate, 0.0, 1.0)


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
    return SimulatorConfig(**{key: _as_tuples(value) for key, value in data.items()})


def _as_tuples(value: Any) -> Any:
    """YAML lists as tuples, so list-valued settings (quantile knots) stay hashable."""
    if isinstance(value, list):
        return tuple(_as_tuples(item) for item in value)
    return value
