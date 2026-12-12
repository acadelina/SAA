"""Unit tests for scripts/analysis/fit_ais_noise_model.py.

The end-to-end test runs the measurement script on its 15-row fixture,
tests/fixtures/danish_ais_sample.csv, writes the JSON the real run writes,
and fits it, so the whole measure-then-fit path is exercised on a file small
enough to check by hand. The other tests pin the fitting rules on synthetic
inputs with known answers.
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "analysis"))

import fit_ais_noise_model as fitting  # noqa: E402
import measure_danish_ais_noise as noise  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "danish_ais_sample.csv"


@pytest.fixture(scope="module")
def measured_json(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("noise") / "noise.json"
    noise.main([str(FIXTURE), "--json", str(out)])
    return out


def _knot(knots: list[list[float]], probability: float) -> float:
    (value,) = [v for p, v in knots if p == probability]
    return value


def test_fit_reads_the_measurement_json(measured_json: Path) -> None:
    measured = json.loads(measured_json.read_text(encoding="utf-8"))
    params = fitting.fit(measured)["parameters"]
    # Two hull-days, with 2 and 0 gaps.
    assert params["ais_gap_mean_per_hull_day"] == pytest.approx(1.0)
    # Gap lengths 25 and 445 minutes: the knots are the measured percentiles.
    lengths = params["ais_gap_length_quantiles_minutes"]
    assert lengths[0] == [0.0, 25.0]
    assert lengths[-1] == [1.0, 445.0]
    assert _knot(lengths, 0.5) == pytest.approx(235.0)
    assert _knot(lengths, 0.9) == pytest.approx(403.0)
    assert _knot(lengths, 0.99) == pytest.approx(440.8)
    # One displaced-position event over four examined transitions, 15.6 km.
    assert params["position_jump_prob"] == pytest.approx(0.25)
    distances = params["position_jump_distance_quantiles_km"]
    assert [v for _, v in distances] == pytest.approx([15.57] * len(distances), abs=0.01)
    # One no-fix report among twelve vessel reports.
    assert params["ais_off_prob"] == pytest.approx(1 / 12, rel=0.01)


def test_main_prints_the_fitted_parameters(
    measured_json: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fitting.main([str(measured_json)])
    printed = capsys.readouterr().out
    for name in (
        "ais_off_prob",
        "ais_gap_mean_per_hull_day",
        "ais_gap_count_dispersion",
        "ais_gap_length_quantiles_minutes",
        "position_jump_prob",
        "position_jump_distance_quantiles_km",
    ):
        assert f"{name}:" in printed
    assert "  - [0.5, 235]" in printed
    assert "share_without_gap_measured: 0.5" in printed


def test_json_from_an_older_measurement_is_refused_clearly(
    measured_json: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = json.loads(measured_json.read_text(encoding="utf-8"))
    del old["jump_distances_km"]
    del old["thresholds"]["large_jump_km"]
    path = tmp_path / "old.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    with pytest.raises(SystemExit) as exit_info:
        fitting.main([str(path)])
    assert exit_info.value.code == 2
    error = capsys.readouterr().err
    assert "thresholds.large_jump_km, jump_distances_km" in error
    assert "measure_danish_ais_noise.py" in error


def _negative_binomial(rng: random.Random, mean: float, dispersion: float) -> int:
    rate = rng.gammavariate(dispersion, mean / dispersion)
    count, elapsed = 0, rng.expovariate(1.0)
    while elapsed < rate:
        count += 1
        elapsed += rng.expovariate(1.0)
    return count


def test_negative_binomial_fit_recovers_known_parameters() -> None:
    rng = random.Random(14)
    values = [_negative_binomial(rng, 2.0, 0.25) for _ in range(20_000)]
    mean, dispersion = fitting.fit_negative_binomial(values)
    assert mean == pytest.approx(2.0, rel=0.05)
    assert dispersion == pytest.approx(0.25, rel=0.1)


def test_negative_binomial_quantiles_and_zero_share() -> None:
    # With dispersion large, the negative binomial is close to a Poisson.
    assert fitting.nb_pmf(0, 1.0, 1e6) == pytest.approx(0.3679, abs=1e-3)
    assert fitting.nb_quantile(0.5, 1.0, 1e6) == 1
    assert fitting.nb_quantile(0.3, 1.0, 1e6) == 0


def _synthetic(gaps_per_day: list[int], lengths: list[float]) -> dict[str, Any]:
    return {
        "file": "synthetic",
        "thresholds": {"large_jump_km": 1.0},
        "hull_days": [{"gaps": g} for g in gaps_per_day],
        "gap_lengths_minutes": lengths,
        "jump_distances_km": [0.05, 0.08, 2.0, 30.0],
        "no_fix_rate_per_vessel_row": 0.0063,
        "displaced_position_rate_per_transition": 0.00002,
        "displaced_position_events": 2,
        "jump_checked_transitions": 100_000,
    }


def test_jump_fit_keeps_only_large_jumps() -> None:
    params = fitting.fit(_synthetic([0, 1], [20.0]))["parameters"]
    distances = params["position_jump_distance_quantiles_km"]
    # GPS scatter under 1 km is left out of the displacement distribution.
    assert distances[0] == [0.0, 2.0]
    assert distances[-1] == [1.0, 30.0]
    assert params["position_jump_prob"] == pytest.approx(0.00002)


def test_knots_hold_the_acceptance_percentiles() -> None:
    lengths = [float(m) for m in range(16, 1016)]
    params = fitting.fit(_synthetic([0, 0, 3], lengths))["parameters"]
    knots = params["ais_gap_length_quantiles_minutes"]
    for probability in (0.5, 0.9, 0.99):
        expected = noise.percentile(lengths, probability * 100)
        assert _knot(knots, probability) == pytest.approx(expected, rel=1e-3)
