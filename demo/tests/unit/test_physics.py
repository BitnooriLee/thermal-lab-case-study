"""D(tau) and the simulator physics."""

from __future__ import annotations

import math
import threading

import numpy as np
import pytest

from tests.conftest import make_driver
from thermolab.analysis.dfunction import d_table, rise_scale
from thermolab.presets import PRESETS

A = 4e-3


def test_d_tends_to_uniform_disk_limit_for_many_rings() -> None:
    # Mean rise of a uniformly heated disk in an infinite medium: D(inf) = 4 / (3 sqrt(pi)).
    table = d_table(A, 40, A / 200)
    assert table(1000.0)[0] == pytest.approx(4 / (3 * math.sqrt(math.pi)), rel=0.02)


def test_d_is_zero_at_zero_and_increasing() -> None:
    table = d_table(A, 10, 1e-4)
    taus = np.logspace(-3, 2, 200)
    d = table(taus)
    assert table(0.0)[0] == 0.0
    assert np.all(np.diff(d) > 0)


def test_ring_width_only_shifts_d_by_a_near_constant() -> None:
    wide, thin = d_table(A, 10, 1e-4), d_table(A, 10, 1e-5)
    shift = thin(np.array([1.0, 3.0, 10.0])) - wide(np.array([1.0, 3.0, 10.0]))
    assert np.ptp(shift) < 0.02 * shift.mean()


def test_slab_matches_infinite_medium_before_the_heat_reaches_the_faces() -> None:
    inf, slab = d_table(A, 10, 1e-4), d_table(A, 10, 1e-4, 15e-3)
    assert slab(0.8)[0] == pytest.approx(inf(0.8)[0], rel=1e-5)
    assert slab(10.0)[0] < inf(10.0)[0] * 0.95  # isothermal faces cap the rise


def test_ideal_simulator_reproduces_the_model() -> None:
    d = make_driver("pmma", noise_k=0.0, contact_resistance_k_per_w=0.0, sensor_heat_capacity_j_per_k=0.0,
                    half_thickness_m=None)
    d.connect()
    d.set_power(0.02)
    tr = d.acquire_transient(100.0, 200, None, threading.Event())
    m = PRESETS["pmma"]
    tau = np.sqrt(m.diffusivity * tr.times) / A
    expected = rise_scale(0.02, A, m.conductivity) * d_table(A, 10, 1e-4)(tau)
    # rise is computed from resistance, so allow the tiny thermometer non-linearity
    np.testing.assert_allclose(tr.rise, expected, rtol=1e-6, atol=1e-9)


def test_residual_heat_decays_and_is_kept_between_transients() -> None:
    d = make_driver("pmma", noise_k=0.0)
    d.connect()
    base = d.read_resting_resistance()
    d.set_power(0.02)
    d.acquire_transient(100.0, 200, None, threading.Event())
    just_after = d.read_resting_resistance()
    d.idle(20000.0, threading.Event())
    later = d.read_resting_resistance()
    assert just_after > base * (1 + 1e-4)  # warm right after heating
    assert abs(later / base - 1) < 1e-6  # back to rest after a long wait


def test_heater_state_is_recorded() -> None:
    d = make_driver("glass")
    d.connect()
    d.set_power(0.05)
    d.acquire_transient(5.0, 200, None, threading.Event())
    assert [on for _, on in d.heater_log] == [True, False]
    assert not d.heater_on
