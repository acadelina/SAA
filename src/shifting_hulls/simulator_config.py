"""Configuration for Simulator v1: fleet generation and the AIS stream.

Defaults match the notation and calibration sections of
``docs/specs/simulation_rules.md`` (N = 1000 hulls, 5% shadow at day 0) and
the measured marginals in Section 2 and Section 5 of the Milestone 2 plan:
MMSI churn, concurrent MMSIs and the Danish AIS missing-field rates. Only the
fleet and the AIS stream are configured here. Compliance events, inspection
feedback, hull adaptation and the signal-strength channels are later
milestones and are not modelled by this file or by ``simulator_fleet`` /
``simulator_ais``.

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
rate.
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

    # AIS stream timing and noise (plan Section 2.2).
    messages_per_hull_per_day: int = 20
    # Matches the no-position-fix rate measured on real Danish AIS
    # (docs/evidence_log.md), not the "AIS gap" rate also measured there.
    # The two are not interchangeable: "no fix" is a per-message rate (an
    # attempted reading comes back empty), the same thing ais_off_prob
    # models (a scheduled slot produces nothing), while the measured "AIS
    # gap" is defined as more than 15 minutes between *real* vessels'
    # consecutive reports - a threshold that assumes reporting every few
    # seconds, far more often than this simulator's messages_per_hull_per_day
    # models, so it does not map onto a single per-slot probability here.
    # One difference is accepted at this granularity: a real no-fix report
    # still carries MMSI, IMO and name (only the position is a sentinel),
    # while ais_off_prob drops the whole message, identity evidence included.
    ais_off_prob: float = 0.0063
    # Matches the position-jump rate measured on real Danish AIS per
    # examined consecutive-message transition, the same unit as this
    # per-message probability. Caveat: most of the measured jumps are under
    # 100 m over one to five seconds (GPS scatter at one-second timestamp
    # resolution), while a jump here is a random position anywhere on the
    # globe; issue #14 is to refit this.
    position_jump_prob: float = 0.00123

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
