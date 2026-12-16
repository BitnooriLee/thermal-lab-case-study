"""Pipeline + simulated instrument together (no HTTP): accuracy, equilibration,
robustness, safety and cooperative cancellation."""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import replace

import numpy as np
import pytest

from tests.conftest import FAST, Recorder, make_driver, run_pipeline
from thermolab.benchmark import ACCURACY_TOLERANCE
from thermolab.driver import driver_session
from thermolab.errors import ConnectionLost, MeasurementError, RunCancelled, SafetyError
from thermolab.pipeline.controller import Pipeline, RunOptions, SearchResult
from thermolab.simulator import FaultConfig


# ---- accuracy ----------------------------------------------------------------
@pytest.mark.parametrize("preset", ["pmma", "glass", "steel", "brass"])
@pytest.mark.parametrize("seed", [11, 12])
def test_recovers_true_conductivity_on_low_noise_presets(preset: str, seed: int) -> None:
    driver = make_driver(preset, seed=seed)
    result, rec, _ = run_pipeline(driver)
    assert abs(result["relative_error"]) <= ACCURACY_TOLERANCE
    assert result["repeatability"]["stable"]
    assert rec.types()[0] == "phase_started"
    assert not driver.heater_on


def test_foam_is_a_documented_hard_case() -> None:
    # Sensor heat capacity is comparable to the heat capacity of the probed foam;
    # the lag bends the curve in a way the residual checks cannot see. See README.
    result, _, _ = run_pipeline(make_driver("foam", seed=11))
    assert -0.15 < result["relative_error"] < -ACCURACY_TOLERANCE


# ---- equilibration ------------------------------------------------------------
def lam_trend(result: dict) -> float:
    lam = np.array([it["conductivity"] for it in result["iterations"]])
    return float(np.polyfit(np.arange(lam.size), lam / lam[0], 1)[0])


def test_equilibration_removes_the_trend_that_a_short_fixed_wait_causes() -> None:
    with_eq, _, _ = run_pipeline(make_driver("pmma", seed=1), options=RunOptions(6, equilibrate=True))
    short, _, _ = run_pipeline(make_driver("pmma", seed=1),
                               options=RunOptions(6, equilibrate=False, fixed_wait_s=30.0))
    assert abs(lam_trend(with_eq)) < 0.001  # < 0.1 % per iteration
    assert lam_trend(short) > 0.005  # residual heat: > 0.5 % per iteration, upward


def test_equilibration_proceeds_within_tolerance_and_reports_progress() -> None:
    result, rec, _ = run_pipeline(make_driver("glass"))
    polls = [e for e in rec.events if e["type"] == "equilibration"]
    assert polls and all("remaining_s" in e["data"] and "deviation" in e["data"] for e in polls)
    assert not any("timed out" in w for w in result["warnings"])


def test_equilibration_times_out_with_a_warning() -> None:
    s = replace(FAST, equil_timeout_s=200.0)
    result, rec, _ = run_pipeline(make_driver("glass", s, drift_k_per_s=1e-4), settings=s,
                                  options=RunOptions(2))
    assert any("timed out" in w for w in result["warnings"])
    assert "warning" in rec.types()


# ---- robustness: each fault -> retry, drop or clean failure ---------------------
def phase2_index(preset: str = "glass") -> int:
    """Acquisition number of the first precision transient (Phase 1 is deterministic per seed)."""
    _, _, records = run_pipeline(make_driver(preset))
    return sum(1 for r in records if r["phase"] == "search")


@pytest.mark.parametrize("kind", ["drop", "late", "truncate", "stall", "disconnect"])
def test_single_fault_is_retried(kind: str) -> None:
    k = phase2_index()
    faults = FaultConfig(on_acquisitions={kind: frozenset({k})})
    result, rec, records = run_pipeline(make_driver("glass", faults=faults), options=RunOptions(3))
    assert "transient_unusable" in rec.types()
    assert result["repeatability"]["n"] == 3
    usable = [r for r in records if r["phase"] == "precision" and r["usable"]]
    assert {len(r["times"]) for r in usable} == {FAST.samples_per_transient}  # never mixed counts


def test_persistent_fault_drops_the_iteration() -> None:
    k = phase2_index()
    faults = FaultConfig(on_acquisitions={"truncate": frozenset(range(k, k + FAST.acquisition_retries + 1))})
    result, rec, _ = run_pipeline(make_driver("glass", faults=faults), options=RunOptions(3))
    assert "iteration_dropped" in rec.types()
    assert result["repeatability"]["n"] == 2


def test_all_iterations_failing_is_a_clean_failure() -> None:
    k = phase2_index()
    faults = FaultConfig(on_acquisitions={"stall": frozenset(range(k, k + 100))})
    driver = make_driver("glass", faults=faults)
    with pytest.raises(MeasurementError) as exc:
        run_pipeline(driver, options=RunOptions(2))
    assert exc.value.code == "no_usable_iterations"
    assert not driver.heater_on


def test_random_faults_by_probability_still_finish() -> None:
    faults = FaultConfig(probability={"drop": 0.15, "late": 0.15})
    result, _, _ = run_pipeline(make_driver("glass", faults=faults, seed=3), options=RunOptions(3))
    assert abs(result["relative_error"]) <= ACCURACY_TOLERANCE


# ---- safety: heating off on every exit path ------------------------------------
def test_power_ceiling_hard_stop_in_phase_1() -> None:
    s = replace(FAST, power_ceiling_w=1.0)
    driver = make_driver("brass", s)
    with pytest.raises(SafetyError) as exc:
        run_pipeline(driver, settings=s)
    assert exc.value.code == "power_ceiling" and exc.value.action
    assert not driver.heater_on


def test_rise_ceiling_trips_during_the_transient() -> None:
    s = replace(FAST, seed_power_w=0.2)  # far too much for foam
    driver = make_driver("foam", s)
    with pytest.raises(SafetyError) as exc:
        run_pipeline(driver, settings=s)
    assert exc.value.code == "rise_ceiling" and exc.value.details["suggested_power_w"] < 0.2
    assert not driver.heater_on
    assert driver.heater_log[-1][1] is False


def test_phase_2_clamps_power_to_the_ceiling() -> None:
    s = replace(FAST, power_ceiling_w=0.06)
    driver = make_driver("glass", s)
    rec = Recorder()

    async def go() -> dict:
        with driver_session(driver):
            p = Pipeline(driver, s, rec, threading.Event(), RunOptions(2))
            p._loop = asyncio.get_running_loop()
            p.baseline = driver.read_resting_resistance()
            forward = asyncio.create_task(p._forward())
            try:
                return await p.precision_series(SearchResult(0.2, 20.0, 6.8e-7, 1.14, 1, 0))
            finally:
                forward.cancel()

    result = asyncio.run(go())
    assert result["settings"] == {"power_w": 0.06, "heating_time_s": 20.0, "power_clamped": True}
    assert any("clamped" in w for w in result["warnings"])


def test_driver_error_turns_heating_off() -> None:
    driver = make_driver("glass", faults=FaultConfig(probability={"disconnect": 1.0}))
    with pytest.raises(MeasurementError):
        run_pipeline(driver)
    assert not driver.heater_on
    assert driver.connect_count > 1  # recovered (reconnected) before giving up


def test_heater_off_never_raises_even_when_disconnected() -> None:
    driver = make_driver("glass")
    driver.connect()
    driver.set_power(0.05)
    driver.sample.heater_on(0.05)
    driver.close()
    driver.heater_off()
    assert not driver.heater_on
    with pytest.raises(ConnectionLost):
        driver.read_resting_resistance()


def test_stop_during_a_transient_is_honoured_by_the_worker_thread() -> None:
    s = replace(FAST, time_compression=40.0)  # scout of 20 s takes 0.5 s wall
    driver = make_driver("pmma", s, compression=40.0)
    stop = threading.Event()
    rec = Recorder()
    t_stop: list[float] = []

    async def emit(type_: str, phase: str, progress: float, message: str, data: dict | None) -> None:
        await rec(type_, phase, progress, message, data)
        if type_ == "samples" and not stop.is_set():
            assert driver.heater_on  # really mid-transient
            stop.set()
            t_stop.append(time.monotonic())

    async def go() -> None:
        with driver_session(driver):
            await Pipeline(driver, s, emit, stop, RunOptions(2)).run()

    with pytest.raises(RunCancelled):
        asyncio.run(go())
    assert time.monotonic() - t_stop[0] < 1.0  # well before the transient would have ended
    assert not driver.heater_on
    assert driver.acquisitions == 1
