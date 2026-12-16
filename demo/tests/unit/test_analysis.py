"""Line fit, residual checks, window ranking, physics band."""

from __future__ import annotations

import numpy as np
import pytest

from thermolab.analysis.config import sensor_geometry, window_config
from thermolab.analysis.dfunction import rise_scale, table_for
from thermolab.analysis.residuals import curvature, durbin_watson, heteroscedasticity, run_checks, runs_test
from thermolab.analysis.window import (
    WindowConfig,
    WindowFit,
    analyse_transient,
    candidate_windows,
    fit_window,
    rank_windows,
    select_window,
)
from thermolab.settings import DEFAULT_SETTINGS as S

SENSOR = sensor_geometry(S)
CFG = window_config(S)
LIMIT = S.check_z_limit


def synthetic(lam: float, kappa: float, power: float = 0.05, t_end: float = 20.0, n: int = 200,
              noise: float = 0.0, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    t = t_end / n * np.arange(1, n + 1)
    tau = np.sqrt(kappa * t) / SENSOR.radius
    y = 0.3 + rise_scale(power, SENSOR.radius, lam) * table_for(SENSOR)(tau)
    return t, y + np.random.default_rng(seed).normal(0, noise, n)


# ---- line fit -------------------------------------------------------------
def test_fit_recovers_conductivity_and_diffusivity_on_noiseless_data() -> None:
    t, y = synthetic(1.14, 6.8e-7)
    fit, _ = fit_window(t, y, 0.05, SENSOR, 3, 200, CFG)
    assert fit.conductivity == pytest.approx(1.14, rel=1e-3)
    assert fit.kappa == pytest.approx(6.8e-7, rel=1e-2)
    assert fit.intercept == pytest.approx(0.3, abs=1e-3)  # contact offset lands in the intercept


@pytest.mark.parametrize("lam,kappa", [(0.19, 1.1e-7), (16.2, 4.05e-6), (110.0, 3.4e-5)])
def test_fit_spans_three_decades(lam: float, kappa: float) -> None:
    t_end = SENSOR.radius**2 / kappa
    t, y = synthetic(lam, kappa, power=lam * 0.1, t_end=t_end)
    fit, _ = fit_window(t, y, lam * 0.1, SENSOR, 3, 200, CFG)
    assert fit.conductivity == pytest.approx(lam, rel=2e-3)


# ---- residual checks: pass white noise, flag a crafted bad case ------------
@pytest.fixture
def white() -> np.ndarray:
    return np.random.default_rng(42).normal(0, 1, 120)


def test_all_checks_pass_white_noise(white: np.ndarray) -> None:
    x = np.linspace(0, 1, white.size)
    assert all(c.passed for c in run_checks(white, x, x, LIMIT))


def test_runs_test_flags_blocks_and_alternation() -> None:
    blocks = np.repeat([1.0, -1.0], 60)
    alternating = np.tile([1.0, -1.0], 60)
    assert abs(runs_test(blocks)[1]) > LIMIT
    assert abs(runs_test(alternating)[1]) > LIMIT


def test_durbin_watson_flags_a_random_walk() -> None:
    walk = np.cumsum(np.random.default_rng(1).normal(0, 1, 120))
    walk -= walk.mean()
    dw, z = durbin_watson(walk)
    assert dw < 1.0 and abs(z) > LIMIT


def test_heteroscedasticity_flags_growing_spread() -> None:
    rng = np.random.default_rng(2)
    fitted = np.linspace(0, 1, 200)
    res = rng.normal(0, 1, 200) * (0.05 + fitted * 3)
    assert abs(heteroscedasticity(res, fitted)[1]) > LIMIT


def test_curvature_flags_a_leftover_bend() -> None:
    x = np.linspace(-1, 1, 120)
    res = x**2 - np.mean(x**2) + np.random.default_rng(3).normal(0, 0.05, 120)
    assert abs(curvature(res, x)[1]) > LIMIT


# ---- ranking and tie rules -------------------------------------------------
def wf(start: int, end: int, se: float, fails: int = 0, violation: float = 0.0) -> WindowFit:
    from thermolab.analysis.residuals import CheckResult

    checks = [CheckResult(f"c{i}", 0.0, 9.0 if i < fails else 0.0, i >= fails) for i in range(4)]
    return WindowFit(start, end, 1e-6, 1.0, 0.0, 1.0, se, checks, violation)


def test_good_beats_bad_even_with_higher_se() -> None:
    assert rank_windows([wf(3, 100, 1.0, fails=1), wf(10, 100, 5.0)], 0.1).start == 10


def test_fewer_failures_rank_first_among_bad() -> None:
    assert rank_windows([wf(3, 100, 1.0, fails=2), wf(10, 100, 5.0, fails=1)], 0.1).start == 10


def test_lower_se_wins_outside_the_tie_tolerance() -> None:
    assert rank_windows([wf(3, 100, 1.0), wf(10, 100, 0.8)], 0.1).start == 10


def test_se_within_tolerance_is_a_tie_broken_by_earlier_start() -> None:
    assert rank_windows([wf(3, 100, 1.05), wf(10, 100, 1.0)], 0.1).start == 3


def test_equal_start_tie_broken_by_longer_window() -> None:
    assert rank_windows([wf(3, 90, 1.0), wf(3, 150, 1.02)], 0.1).end == 150


def test_physics_band_preferred_and_fallback_flagged() -> None:
    inside = wf(20, 100, 2.0)
    outside = wf(3, 100, 1.0, violation=0.5)
    chosen, flags = select_window([inside, outside], 0.1)
    assert chosen is inside and flags == []
    chosen, flags = select_window([wf(3, 100, 1.0, violation=0.5), wf(5, 100, 1.0, violation=0.2)], 0.1)
    assert chosen.start == 5 and flags == ["outside_physics_band"]


def test_analysis_flags_physics_band_when_sample_is_too_thin() -> None:
    t, y = synthetic(1.14, 6.8e-7, noise=0.002)
    a = analyse_transient(t, y, 0.05, SENSOR, CFG, half_thickness=1e-3)
    assert "outside_physics_band" in a.flags


def test_window_search_skips_early_distortion() -> None:
    t, y = synthetic(1.14, 6.8e-7, noise=0.002, seed=5)
    y[:25] -= 0.05 * np.exp(-t[:25] / t[5])  # early-time lag
    a = analyse_transient(t, y, 0.05, SENSOR, CFG, half_thickness=S.sample_half_thickness_m)
    assert a.window.start >= 6
    assert a.window.conductivity == pytest.approx(1.14, rel=0.02)


def test_candidate_windows_respect_skip_and_minimum_length() -> None:
    cfg = WindowConfig(skip_points=3, min_window_points=30, min_window_fraction=0.2, window_step=3)
    s, e = candidate_windows(200, cfg)
    assert s.min() >= 3 and (e - s).min() >= 40 and e.max() == 200
