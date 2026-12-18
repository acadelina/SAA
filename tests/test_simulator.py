"""Tests for Simulator v1: fleet generation and the AIS stream.

Statistical assertions use wide tolerance bands. Every run here is fully
deterministic given its seed (see ``shifting_hulls.simrng``), so a test
never flakes from one run to the next; the bands only guard against a future
change to the generators drifting far from the calibration targets in
``docs/specs/simulation_rules.md``.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from shifting_hulls.schemas import AisMessage, is_valid_imo
from shifting_hulls.simulator import (
    HISTORY_DAY,
    RedisStreamPublisher,
    publish_messages,
    simulate_days,
)
from shifting_hulls.simulator_ais import EPOCH, generate_day
from shifting_hulls.simulator_config import DEV_SEEDS, SimulatorConfig, load_config
from shifting_hulls.simulator_fleet import generate_fleet, generate_replacement
from shifting_hulls.simulator_history import generate_history, hull_history

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_generate_fleet_is_deterministic_given_a_seed() -> None:
    config = SimulatorConfig(n_hulls=200)
    first = generate_fleet(2001, config)
    second = generate_fleet(2001, config)

    assert [(h.imo, h.mmsi, h.name, h.lat, h.lon) for h in first.hulls] == [
        (h.imo, h.mmsi, h.name, h.lat, h.lon) for h in second.hulls
    ]


def test_generate_fleet_uses_a_different_seed_differently() -> None:
    config = SimulatorConfig(n_hulls=200)
    first = generate_fleet(2001, config)
    second = generate_fleet(2002, config)

    assert [h.imo for h in first.hulls] != [h.imo for h in second.hulls]


def test_generate_fleet_shadow_count_and_identity_validity() -> None:
    config = SimulatorConfig(n_hulls=1000, shadow_fraction=0.05)
    fleet = generate_fleet(2001, config)

    assert len(fleet.hulls) == 1000
    assert sum(h.is_shadow for h in fleet.hulls) == 50

    imos = [h.imo for h in fleet.hulls]
    mmsis = [h.mmsi for h in fleet.hulls]
    assert len(set(imos)) == len(imos)
    assert len(set(mmsis)) == len(mmsis)
    assert all(is_valid_imo(imo) for imo in imos)
    assert all(len(mmsi) == 9 and mmsi.isdigit() for mmsi in mmsis)


def test_generate_fleet_biases_shadow_hulls_toward_tankers() -> None:
    config = SimulatorConfig(
        n_hulls=2000, shadow_fraction=0.5, shadow_tanker_rate=0.97, clean_tanker_rate=0.15
    )
    fleet = generate_fleet(2001, config)

    def tanker_share(is_shadow: bool) -> float:
        group = [h for h in fleet.hulls if h.is_shadow is is_shadow]
        tankers = sum(1 for h in group if 80 <= h.ship_type <= 89)
        return tankers / len(group)

    shadow_share = tanker_share(True)
    clean_share = tanker_share(False)
    assert shadow_share > 0.9
    assert clean_share < 0.25
    assert shadow_share > clean_share


def test_generate_fleet_concurrent_mmsi_rate_is_near_target() -> None:
    config = SimulatorConfig(n_hulls=3000, concurrent_mmsi_rate=0.175)
    fleet = generate_fleet(2001, config)

    concurrent = sum(1 for h in fleet.hulls if h.secondary_mmsi is not None)
    rate = concurrent / len(fleet.hulls)
    assert 0.12 <= rate <= 0.23


def test_generate_day_messages_validate_against_the_ais_schema() -> None:
    config = SimulatorConfig(n_hulls=100, messages_per_hull_per_day=8)
    fleet = generate_fleet(2001, config)

    for day in range(3):
        messages = generate_day(fleet, day, config)
        assert messages
        for message in messages:
            AisMessage.model_validate(message)


def test_generate_day_is_deterministic_for_the_same_seed_and_day() -> None:
    config = SimulatorConfig(n_hulls=50, messages_per_hull_per_day=6)
    first = generate_day(generate_fleet(2001, config), 0, config)
    second = generate_day(generate_fleet(2001, config), 0, config)
    assert first == second


def test_generate_day_moves_positions_between_days() -> None:
    config = SimulatorConfig(n_hulls=20, messages_per_hull_per_day=4, ais_off_prob=0.0)
    fleet = generate_fleet(2001, config)
    day0_positions = [(h.lat, h.lon) for h in fleet.hulls]
    generate_day(fleet, 0, config)
    generate_day(fleet, 1, config)
    day2_positions = [(h.lat, h.lon) for h in fleet.hulls]

    assert day0_positions != day2_positions


def test_ais_off_prob_controls_message_count() -> None:
    config_always_off = SimulatorConfig(n_hulls=10, messages_per_hull_per_day=5, ais_off_prob=1.0)
    config_never_off = SimulatorConfig(
        n_hulls=10, messages_per_hull_per_day=5, ais_off_prob=0.0, ais_gap_mean_per_hull_day=0.0
    )

    assert generate_day(generate_fleet(2001, config_always_off), 0, config_always_off) == []
    always_on = generate_day(generate_fleet(2001, config_never_off), 0, config_never_off)
    assert len(always_on) == 10 * 5


def test_mmsi_churn_rate_is_higher_for_shadow_than_clean_hulls() -> None:
    config = SimulatorConfig(
        n_hulls=60,
        shadow_fraction=0.5,
        messages_per_hull_per_day=0,
        shadow_mmsi_churn_per_year=0.65,
        clean_mmsi_churn_per_year=0.18,
    )
    fleet = generate_fleet(2001, config)
    shadow_hulls = [h for h in fleet.hulls if h.is_shadow]
    clean_hulls = [h for h in fleet.hulls if not h.is_shadow]

    days = 800
    shadow_changes = 0
    clean_changes = 0
    for day in range(days):
        before = {h.imo: h.mmsi for h in fleet.hulls}
        generate_day(fleet, day, config)
        for hull in shadow_hulls:
            if hull.mmsi != before[hull.imo]:
                shadow_changes += 1
        for hull in clean_hulls:
            if hull.mmsi != before[hull.imo]:
                clean_changes += 1

    shadow_rate = shadow_changes / (len(shadow_hulls) * days) * 365
    clean_rate = clean_changes / (len(clean_hulls) * days) * 365

    assert 0.3 <= shadow_rate <= 1.1
    assert 0.05 <= clean_rate <= 0.4
    assert shadow_rate > clean_rate


def test_missing_field_rates_are_near_their_configured_targets() -> None:
    config = SimulatorConfig(
        n_hulls=300,
        messages_per_hull_per_day=10,
        draft_missing_rate=0.28,
        nav_status_missing_rate=0.17,
        imo_missing_rate=0.42,
    )
    fleet = generate_fleet(2001, config)
    messages = generate_day(fleet, 0, config)
    total = len(messages)

    draft_missing = sum(1 for m in messages if m["draft"] is None) / total
    nav_status_missing = sum(1 for m in messages if m["nav_status"] == 15) / total
    imo_missing = sum(1 for m in messages if m["imo"] is None) / total

    assert math.isclose(draft_missing, 0.28, abs_tol=0.06)
    assert math.isclose(nav_status_missing, 0.17, abs_tol=0.06)
    assert math.isclose(imo_missing, 0.42, abs_tol=0.06)


def test_heading_and_cog_stay_within_the_schema_bounds() -> None:
    config = SimulatorConfig(n_hulls=50, messages_per_hull_per_day=10)
    fleet = generate_fleet(2001, config)
    for day in range(5):
        for message in generate_day(fleet, day, config):
            heading = message["heading"]
            assert heading == 511 or 0 <= heading <= 359
            assert 0 <= message["cog"] < 360
            assert -90 <= message["lat"] <= 90
            assert -180 <= message["lon"] <= 180


class FakePublisher:
    """Records every xadd call instead of talking to Redis."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def xadd(self, name: str, fields: dict[str, str]) -> object:
        self.calls.append((name, dict(fields)))
        return f"{len(self.calls)}-0"


def test_publish_messages_uses_the_consumer_envelope() -> None:
    publisher = FakePublisher()
    messages = [{"mmsi": "273456780"}, {"mmsi": "273456781"}]

    count = publish_messages(publisher, "ais", messages)

    assert count == 2
    assert [name for name, _ in publisher.calls] == ["ais", "ais"]
    assert set(publisher.calls[0][1]) == {"data"}
    assert json.loads(publisher.calls[0][1]["data"]) == {"mmsi": "273456780"}


def test_simulate_days_yields_one_entry_per_day_in_order() -> None:
    config = SimulatorConfig(n_hulls=10, messages_per_hull_per_day=2)
    days = list(simulate_days(2001, config, 4, include_history=False))
    assert [day for day, _ in days] == [0, 1, 2, 3]
    assert all(messages for _, messages in days)


def test_simulate_days_publishes_the_warm_start_before_day_zero() -> None:
    config = SimulatorConfig(n_hulls=200, messages_per_hull_per_day=2)
    days = list(simulate_days(2001, config, 3))
    assert [day for day, _ in days] == [HISTORY_DAY, 0, 1, 2]
    assert days[0][1], "the warm-start batch should carry history messages"


def test_warm_start_gives_shadow_hulls_more_prior_identities_than_clean() -> None:
    config = SimulatorConfig(n_hulls=2000, shadow_fraction=0.5)
    fleet = generate_fleet(2001, config)

    shadow = [len(h.prior_mmsis) for h in fleet.hulls if h.is_shadow]
    clean = [len(h.prior_mmsis) for h in fleet.hulls if not h.is_shadow]

    shadow_mean = sum(shadow) / len(shadow)
    clean_mean = sum(clean) / len(clean)
    # 0.65 and 0.18 changes per year over a mean age of 7.5 years, so about
    # 4.9 and 1.4. Wide bands: this guards against the calibration drifting,
    # it does not test the Poisson draw.
    assert 3.0 <= shadow_mean <= 7.0
    assert 0.6 <= clean_mean <= 2.2
    assert shadow_mean > clean_mean


def test_warm_start_never_reuses_a_live_identifier() -> None:
    config = SimulatorConfig(n_hulls=500, shadow_fraction=0.2)
    fleet = generate_fleet(2001, config)

    live = {h.mmsi for h in fleet.hulls}
    live.update(h.secondary_mmsi for h in fleet.hulls if h.secondary_mmsi)
    prior = [mmsi for h in fleet.hulls for mmsi in h.prior_mmsis]

    assert not (set(prior) & live)
    assert len(set(prior)) == len(prior), "a prior MMSI should belong to one hull only"


def test_history_messages_precede_the_epoch() -> None:
    config = SimulatorConfig(n_hulls=300, shadow_fraction=0.2)
    fleet = generate_fleet(2001, config)
    history = generate_history(fleet, config)

    assert history, "a fleet with prior identities should produce history"
    for message in history:
        assert datetime.fromisoformat(str(message["ts"])) < EPOCH


def test_history_is_deterministic() -> None:
    config = SimulatorConfig(n_hulls=100, shadow_fraction=0.2)
    first = generate_history(generate_fleet(2001, config), config)
    second = generate_history(generate_fleet(2001, config), config)
    assert first == second


def test_history_messages_validate_against_the_ais_schema() -> None:
    config = SimulatorConfig(n_hulls=200, shadow_fraction=0.2)
    for message in generate_history(generate_fleet(2001, config), config):
        AisMessage.model_validate(message)


def test_history_gives_every_prior_identity_its_own_messages() -> None:
    config = SimulatorConfig(n_hulls=200, shadow_fraction=0.3, history_messages_per_mmsi=3)
    fleet = generate_fleet(2001, config)
    history = generate_history(fleet, config)

    seen: dict[str, set[str]] = {}
    for message in history:
        seen.setdefault(str(message["imo"]), set()).add(str(message["mmsi"]))

    hull_with_history = next(h for h in fleet.hulls if h.prior_mmsis)
    # Every prior identity, plus the current one in the day before day 0.
    assert seen[hull_with_history.imo] == {*hull_with_history.prior_mmsis, hull_with_history.mmsi}
    assert len(history) == sum(len(h.prior_mmsis) + 1 for h in fleet.hulls) * 3


def test_hull_history_can_end_at_a_later_entry_time() -> None:
    """A replacement's history hands over at its entry, as a day-0 hull's does at day 0."""
    config = SimulatorConfig(n_hulls=200, shadow_fraction=0.3)
    fleet = generate_fleet(2001, config)
    hull = next(h for h in fleet.hulls if len(h.prior_mmsis) >= 2)

    at_epoch = hull_history(hull, fleet.seed, config)
    entry = EPOCH + timedelta(days=12)
    at_entry = hull_history(hull, fleet.seed, config, end=entry)

    assert len(at_epoch) == (len(hull.prior_mmsis) + 1) * config.history_messages_per_mmsi
    shift = [
        datetime.fromisoformat(str(b["ts"])) - datetime.fromisoformat(str(a["ts"]))
        for a, b in zip(at_epoch, at_entry, strict=True)
    ]
    assert set(shift) == {timedelta(days=12)}
    assert all(datetime.fromisoformat(str(m["ts"])) < entry for m in at_entry)


def test_every_hull_sends_its_current_mmsi_in_the_day_before_it_enters() -> None:
    config = SimulatorConfig(n_hulls=300, shadow_fraction=0.2)
    fleet = generate_fleet(2001, config)
    history = generate_history(fleet, config)
    last_day = {
        str(m["mmsi"])
        for m in history
        if EPOCH - timedelta(days=1) <= datetime.fromisoformat(str(m["ts"])) < EPOCH
    }
    assert {h.mmsi for h in fleet.hulls} <= last_day
    assert not last_day & {m for h in fleet.hulls for m in h.prior_mmsis}


def test_day_zero_visibility_does_not_depend_on_the_label() -> None:
    """A hull is visible to the day-0 ranking if a pre-day-0 record carries its IMO.

    Before every hull sent its current MMSI before day 0, a third of clean
    hulls and 7% of shadow hulls had no record at all, which raised the shadow
    share among visible hulls from 5% to 6.8%.
    """
    config = SimulatorConfig()
    visible_shadow = visible = 0
    for seed in DEV_SEEDS:
        fleet = generate_fleet(seed, config)
        seen = {m["imo"] for m in generate_history(fleet, config) if m["imo"] is not None}
        visible += len(seen)
        visible_shadow += sum(1 for h in fleet.hulls if h.is_shadow and h.imo in seen)
    # A hull without prior MMSIs is missed only if all 4 presence messages
    # lack the IMO (0.42 ** 4, about 3%), the same chance for either label.
    assert visible >= 0.98 * config.n_hulls * len(DEV_SEEDS)
    # 250 shadow hulls in 5000: a binomial SD of about 0.3 points around 5%.
    assert abs(visible_shadow / visible - 0.05) < 0.01


def test_day_zero_churn_counts_are_not_degenerate() -> None:
    """The point of the warm start: distinct-MMSI counts differ across hulls on day 0."""
    config = SimulatorConfig(n_hulls=1000, shadow_fraction=0.05)
    fleet = generate_fleet(2001, config)
    history = generate_history(fleet, config)

    counts: dict[str, set[str]] = {}
    for message in history:
        imo = message["imo"]
        if imo is not None:
            counts.setdefault(str(imo), set()).add(str(message["mmsi"]))
    distinct_counts = {len(mmsis) for mmsis in counts.values()}

    assert len(distinct_counts) >= 3, "day-0 churn scores should not all be equal"
    shadow_counts = [
        len(counts.get(h.imo, set())) for h in fleet.hulls if h.is_shadow
    ]
    assert any(count > 1 for count in shadow_counts)


def _issued_identifiers(config: SimulatorConfig) -> tuple[set[str], set[str]]:
    fleet = generate_fleet(2001, config)
    used_mmsi = {h.mmsi for h in fleet.hulls}
    used_mmsi.update(h.secondary_mmsi for h in fleet.hulls if h.secondary_mmsi)
    used_mmsi.update(m for h in fleet.hulls for m in h.prior_mmsis)
    return used_mmsi, {h.imo for h in fleet.hulls}


def test_replacement_is_a_new_shadow_hull_with_fresh_identifiers() -> None:
    config = SimulatorConfig(n_hulls=200)
    used_mmsi, used_imo = _issued_identifiers(config)
    taken_mmsi, taken_imo = set(used_mmsi), set(used_imo)

    hull = generate_replacement(2001, 0, config, used_mmsi, used_imo)

    assert hull.is_shadow
    assert is_valid_imo(hull.imo)
    assert hull.imo not in taken_imo
    assert hull.mmsi not in taken_mmsi
    assert not set(hull.prior_mmsis) & taken_mmsi
    assert hull.imo in used_imo and hull.mmsi in used_mmsi, "new identifiers are reserved"


def test_replacement_depends_only_on_seed_and_index() -> None:
    config = SimulatorConfig(n_hulls=200)
    first = generate_replacement(2001, 3, config, *_issued_identifiers(config))
    again = generate_replacement(2001, 3, config, *_issued_identifiers(config))
    other = generate_replacement(2001, 4, config, *_issued_identifiers(config))
    assert first == again
    assert first.imo != other.imo


def test_replacement_warm_start_matches_the_day_zero_shadow_distribution() -> None:
    """Section 1.2: replacements draw their history like day-0 shadow hulls."""
    config = SimulatorConfig(n_hulls=2000, shadow_fraction=0.5)
    fleet = generate_fleet(2001, config)
    day0 = [len(h.prior_mmsis) for h in fleet.hulls if h.is_shadow]

    used_mmsi, used_imo = _issued_identifiers(config)
    replacements = [
        generate_replacement(2001, index, config, used_mmsi, used_imo)
        for index in range(1000)
    ]
    later = [len(h.prior_mmsis) for h in replacements]

    day0_mean = sum(day0) / len(day0)
    later_mean = sum(later) / len(later)
    # Both are about 4.9 with a per-hull SD of about 3, so the difference of
    # two means over 1000 hulls has an SD near 0.13; 0.5 is about 4 SD.
    assert abs(day0_mean - later_mean) < 0.5
    tankers = sum(1 for h in replacements if 80 <= h.ship_type <= 89) / len(replacements)
    assert tankers > 0.9
    ages = [h.age_years for h in replacements]
    assert min(ages) >= config.warm_start_min_age_years
    assert max(ages) <= config.warm_start_max_age_years


def test_a_clean_newcomer_is_drawn_like_a_day_zero_clean_hull() -> None:
    config = SimulatorConfig(n_hulls=2000, shadow_fraction=0.5)
    fleet = generate_fleet(2001, config)
    day0 = [len(h.prior_mmsis) for h in fleet.hulls if not h.is_shadow]

    used_mmsi, used_imo = _issued_identifiers(config)
    newcomers = [
        generate_replacement(2001, index, config, used_mmsi, used_imo, is_shadow=False)
        for index in range(1000)
    ]
    assert not any(h.is_shadow for h in newcomers)
    later = [len(h.prior_mmsis) for h in newcomers]
    # About 1.4 prior MMSIs for both, per-hull SD about 1.4: 0.3 is over 4 SE.
    assert abs(sum(day0) / len(day0) - sum(later) / len(later)) < 0.3
    tankers = sum(1 for h in newcomers if 80 <= h.ship_type <= 89) / len(newcomers)
    assert tankers < 0.25


def test_clean_and_shadow_newcomers_use_separate_streams() -> None:
    config = SimulatorConfig(n_hulls=200)
    shadow = generate_replacement(2001, 0, config, *_issued_identifiers(config))
    clean = generate_replacement(2001, 0, config, *_issued_identifiers(config), is_shadow=False)
    assert shadow.imo != clean.imo


def test_redis_stream_publisher_satisfies_the_protocol() -> None:
    # xadd is never called here; this only checks RedisStreamPublisher is
    # constructible without a live connection (redis-py connects lazily).
    publisher = RedisStreamPublisher("redis://127.0.0.1:6/0")
    assert hasattr(publisher, "xadd")
    publisher.close()


def test_load_config_defaults_and_overrides(tmp_path: Path) -> None:
    assert load_config(None) == SimulatorConfig()

    override = tmp_path / "custom.yaml"
    override.write_text(yaml.safe_dump({"n_hulls": 10, "shadow_fraction": 0.1}))
    config = load_config(override)
    assert config.n_hulls == 10
    assert config.shadow_fraction == 0.1
    assert config.messages_per_hull_per_day == SimulatorConfig().messages_per_hull_per_day


def test_committed_default_config_matches_the_code_defaults() -> None:
    path = REPO_ROOT / "config" / "simulator.yaml"
    assert load_config(path) == SimulatorConfig()


@pytest.mark.parametrize("n_hulls", [1, 2, 1000])
def test_n_shadow_rounds_sensibly(n_hulls: int) -> None:
    config = SimulatorConfig(n_hulls=n_hulls, shadow_fraction=0.05)
    assert 0 <= config.n_shadow <= n_hulls


def test_inspection_settings_default_to_the_spec_values() -> None:
    config = SimulatorConfig()
    assert config.inspection_budget == 20
    assert config.caught_shadow_action == "remove_and_replace"
    assert config.replacement_delay_days == 1
    assert config.clean_cooldown_days == 7
    assert config.clean_turnover == "matched"


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"caught_shadow_action": "flag"}, "only supported value is 'remove_and_replace'"),
        ({"replacement_delay_days": 0}, "replacement_delay_days must be at least 1"),
        ({"clean_cooldown_days": -1}, "clean_cooldown_days must be at least 0"),
        ({"inspection_budget": 0}, "inspection_budget must be at least 1"),
        ({"clean_cooldown_days": 7.5}, "clean_cooldown_days must be an integer"),
        ({"replacement_delay_days": True}, "replacement_delay_days must be an integer"),
        ({"clean_turnover": "all"}, "use one of matched, none"),
    ],
)
def test_load_config_rejects_unsupported_inspection_settings(
    tmp_path: Path, override: dict[str, object], message: str
) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(override))
    with pytest.raises(ValueError, match=message):
        load_config(path)


def test_a_longer_replacement_delay_is_accepted_for_sensitivity_runs() -> None:
    assert SimulatorConfig(replacement_delay_days=2).replacement_delay_days == 2


def test_compliance_settings_default_to_the_spec_values() -> None:
    config = SimulatorConfig()
    # simulation_rules.md 4.2: 5% per hull-day for both groups, a 5% generic
    # remark, and 4.3: s = 0.50 is the default reporting point.
    assert config.compliance_event_rate == 0.05
    assert config.generic_remark_rate == 0.05
    assert config.text_signal == 0.5
    assert config.coupling_signal == 0.5


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"compliance_event_rate": 1.5}, "compliance_event_rate must be between 0.0 and 1.0"),
        ({"text_signal": -0.1}, "text_signal must be between 0.0 and 1.0"),
        ({"coupling_signal": "high"}, "coupling_signal must be a number"),
        ({"generic_remark_rate": True}, "generic_remark_rate must be a number"),
        (
            {"compliance_listing_share": 0.6, "compliance_detention_share": 0.6},
            "must not exceed 1",
        ),
        ({"compliance_delay_mean_hours": -1}, "compliance_delay_mean_hours must be between"),
    ],
)
def test_load_config_rejects_compliance_settings_outside_their_domain(
    tmp_path: Path, override: dict[str, object], message: str
) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(override))
    with pytest.raises(ValueError, match=message):
        load_config(path)


def test_adaptation_settings_default_to_the_spec_values() -> None:
    config = SimulatorConfig()
    # simulation_rules.md 3.2 and 3.3: on by default, p_adapt 0.20, a 2-day
    # delay, 30% of history visible, gap probability doubled, 80% cap.
    assert config.adaptation_enabled is True
    assert config.adapt_prob == 0.20
    assert config.adapt_delay_days == 2
    assert config.adapt_visible_history_multiplier == 0.30
    assert config.adapt_gap_multiplier == 2.0
    assert config.adapt_max_fraction == 0.80


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"adaptation_enabled": "on"}, "adaptation_enabled must be true or false"),
        ({"adapt_prob": 1.5}, "adapt_prob must be between 0.0 and 1.0"),
        ({"adapt_max_fraction": -0.1}, "adapt_max_fraction must be between 0.0 and 1.0"),
        ({"adapt_visible_history_multiplier": 2}, "adapt_visible_history_multiplier must be"),
        ({"adapt_delay_days": 0}, "adapt_delay_days must be at least 1"),
        ({"adapt_delay_days": 1.5}, "adapt_delay_days must be an integer"),
        ({"adapt_gap_multiplier": 0.5}, "adapt_gap_multiplier must be between 1.0 and inf"),
    ],
)
def test_load_config_rejects_adaptation_settings_outside_their_domain(
    tmp_path: Path, override: dict[str, object], message: str
) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(override))
    with pytest.raises(ValueError, match=message):
        load_config(path)
