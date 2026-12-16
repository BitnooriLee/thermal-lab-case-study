"""Phase 1 settings rules, Phase 2 clamp, statistics and acquisition checks."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from thermolab.analysis import search
from thermolab.analysis.config import sensor_geometry
from thermolab.analysis.stats import repeatability
from thermolab.analysis.validate import acquisition_problem
from thermolab.errors import SafetyError
from thermolab.settings import DEFAULT_SETTINGS as S


def test_power_ratio_uses_linear_scaling() -> None:
    p = search.propose_power(0.1, 1.0, 0.001, S)
    assert p.reason == "ratio" and p.power == pytest.approx(0.1 * S.target_rise_k / 1.0)


def test_power_step_is_capped_both_ways() -> None:
    up = search.propose_power(0.1, 0.1, 0.001, S)  # ratio 20 -> capped at 10
    down = search.propose_power(1.0, 9.0, 0.001, replace(S, max_power_step=2.0))
    assert up.reason == "ratio_capped" and up.power == pytest.approx(0.1 * S.max_power_step)
    assert down.reason == "ratio_capped" and down.power == pytest.approx(0.5)


def test_below_noise_floor_steps_by_fixed_factor() -> None:
    p = search.propose_power(0.1, 0.01, 0.001, S)
    assert p.reason == "below_floor" and p.power == pytest.approx(0.1 * S.floor_step)
    # the floor also scales with measured noise
    assert search.noise_floor(0.01, S) == pytest.approx(0.2)


def test_in_band_keeps_power() -> None:
    assert search.propose_power(0.1, S.target_rise_k, 0.001, S).reason == "in_band"


def test_time_lengthening_stops_at_the_boundary_limit() -> None:
    kappa = 1e-6
    limit = search.boundary_time_limit(kappa, S)
    assert 2 * np.sqrt(kappa * limit) == pytest.approx(S.probing_depth_fraction * S.sample_half_thickness_m)
    assert search.lengthen_time(10.0, kappa, S) == pytest.approx(20.0)
    assert search.lengthen_time(limit * 0.9, kappa, S) == pytest.approx(limit)
    assert search.lengthen_time(limit * 2, kappa, S) == pytest.approx(limit * 2)  # never lengthens past
    assert search.lengthen_time(10.0, None, S) == 10.0  # unknown boundary: keep the time


def test_asymmetric_time_changes() -> None:
    assert search.choose_heating_time(30.0, 10.0, S) == (10.0, "shorten")  # clear overshoot
    assert search.choose_heating_time(15.0, 10.0, S) == (15.0, "keep")  # mild overshoot is kept
    assert search.choose_heating_time(1.0, 100.0, S) == (4.0, "lengthen")  # capped step
    assert search.choose_heating_time(9.0, 10.0, S) == (9.0, "keep")


def test_target_time_aims_at_tau_and_respects_limits() -> None:
    kappa = 1e-6
    t = search.target_time(kappa, S)
    assert np.sqrt(kappa * t) / S.sensor_radius_m == pytest.approx(S.target_tau)
    assert search.target_time(1.0, S) == S.min_heating_time_s
    assert search.target_time(1e-12, S) == S.max_heating_time_s


def test_rescale_keeps_predicted_rise_on_target_or_refuses() -> None:
    sensor = sensor_geometry(S)
    ok = search.rescale_power(0.05, 0.0, 4.0, 6.8e-7, 30.0, sensor, S)
    assert not ok.refused and ok.predicted_rise == pytest.approx(S.target_rise_k)
    # a huge contact offset that scales with power makes the target unreachable within the cap
    bad = search.rescale_power(0.05, 10.0, 4.0, 6.8e-7, 30.0, sensor, replace(S, max_power_step=1.0))
    assert bad.refused


def test_power_ceiling_is_a_hard_stop_in_phase_1() -> None:
    with pytest.raises(SafetyError) as exc:
        search.check_power_ceiling(S.power_ceiling_w * 1.01, S)
    assert exc.value.code == "power_ceiling" and exc.value.action
    search.check_power_ceiling(S.power_ceiling_w, S)  # at the ceiling is fine


def test_phase_2_entry_clamps() -> None:
    assert search.clamp_power(S.power_ceiling_w * 2, S) == (S.power_ceiling_w, True)
    assert search.clamp_power(1.0, S) == (1.0, False)


def test_retry_wait_grows_to_a_cap() -> None:
    waits = [search.retry_wait(k, S) for k in range(1, 20)]
    assert waits[0] == S.retry_wait_base_s
    assert all(b >= a for a, b in zip(waits, waits[1:], strict=False))
    assert waits[-1] == S.retry_wait_cap_s


def test_repeatability_and_iqr_outliers() -> None:
    r = repeatability([1.0, 1.01, 0.99, 1.0, 1.005, 1.3], 1.0)
    assert r.n == 6 and r.outliers == [5] and not r.stable
    r = repeatability([1.0, 1.001, 0.999, 1.0005, 0.9995], 1.0)
    assert r.stable and r.cv_percent < 0.1 and r.outliers == []


@pytest.mark.parametrize(
    "kind,expected",
    [("ok", None), ("short", "wrong_point_count"), ("late", "late_samples"), ("stall", "stalled"),
     ("flat", "no_rise"), ("inverted", "inverted_rise")],
)
def test_acquisition_checks(kind: str, expected: str | None) -> None:
    n, th = 200, 10.0
    t = th / n * np.arange(1, n + 1)
    y = np.linspace(0.1, 2.0, n)
    stalled = False
    if kind == "short":
        t, y = t[:150], y[:150]
    elif kind == "late":
        t = t.copy()
        t[50] += 0.6 * th / n
    elif kind == "stall":
        stalled = True
    elif kind == "flat":
        y = np.zeros(n)
    elif kind == "inverted":
        y = -y
    assert acquisition_problem(t, y, th, n, stalled, S.timing_tolerance, S.min_rise_for_fit_k) == expected
