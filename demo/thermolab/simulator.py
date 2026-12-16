"""Simulated sample + plane sensor, on a simulated clock.

Physics (see README, "Simulator"):
* sample response: P / (pi^1.5 a lam) * D_slab(tau), superposed over every
  heating pulse since the start, so residual heat carries over between runs;
* contact film: an offset P * R_c that settles with time constant contact_tau_s;
* sensor heat capacity: first-order lag with time constant C / (8 lam a);
* bath drift (linear), Gaussian reading noise, resistance thermometer R0 (1 + beta dT).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .analysis.dfunction import DTable, SensorGeometry, d_table, rise_scale
from .presets import Material
from .settings import DEFAULT_SETTINGS, SIM_DEFAULTS, Settings

FAULT_KINDS = ("drop", "late", "truncate", "stall", "disconnect")


@dataclass(frozen=True)
class FaultConfig:
    """Inject faults by probability per acquisition, or on chosen acquisition numbers (0-based)."""

    probability: dict[str, float] = field(default_factory=dict)
    on_acquisitions: dict[str, frozenset[int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for kind in (*self.probability, *self.on_acquisitions):
            if kind not in FAULT_KINDS:
                raise ValueError(f"unknown fault kind {kind!r}; known: {FAULT_KINDS}")


@dataclass(frozen=True)
class SimulatorConfig:
    material: Material
    noise_k: float = SIM_DEFAULTS.noise_k
    drift_k_per_s: float = SIM_DEFAULTS.drift_k_per_s
    contact_resistance_k_per_w: float = SIM_DEFAULTS.contact_resistance_k_per_w
    contact_tau_s: float = SIM_DEFAULTS.contact_tau_s
    sensor_heat_capacity_j_per_k: float = SIM_DEFAULTS.sensor_heat_capacity_j_per_k
    half_thickness_m: float | None = DEFAULT_SETTINGS.sample_half_thickness_m
    faults: FaultConfig = field(default_factory=FaultConfig)
    seed: int = 0


@dataclass
class _Pulse:
    on: float
    off: float | None
    power: float


class SimulatedSample:
    """Holds the thermal state of the sample and the simulated clock (seconds)."""

    def __init__(self, config: SimulatorConfig, settings: Settings = DEFAULT_SETTINGS) -> None:
        self.config = config
        self.geometry = SensorGeometry(
            settings.sensor_radius_m, settings.sensor_rings, settings.ring_width_m
        )
        self.table: DTable = d_table(
            self.geometry.radius,
            self.geometry.rings,
            self.geometry.ring_width,
            config.half_thickness_m,
        )
        self.now = 0.0
        self.pulses: list[_Pulse] = []
        self.rng = np.random.default_rng(config.seed)
        mat = config.material
        self.lag_tau_s = config.sensor_heat_capacity_j_per_k / (
            8.0 * mat.conductivity * self.geometry.radius
        )

    # --- heater ---
    def heater_on(self, power: float) -> None:
        self.heater_off()
        self.pulses.append(_Pulse(self.now, None, power))

    def heater_off(self) -> None:
        if self.pulses and self.pulses[-1].off is None:
            self.pulses[-1].off = self.now

    @property
    def heating(self) -> bool:
        return bool(self.pulses) and self.pulses[-1].off is None

    # --- physics ---
    def _step(self, dt: np.ndarray, power: float) -> np.ndarray:
        """Response (K) to a power step switched on dt seconds ago (0 for dt <= 0)."""
        mat = self.config.material
        dt = np.asarray(dt, dtype=float)
        tau = np.sqrt(np.clip(dt, 0.0, None) * mat.diffusivity) / self.geometry.radius
        out = rise_scale(power, self.geometry.radius, mat.conductivity) * self.table(tau)
        rc = self.config.contact_resistance_k_per_w
        if rc > 0:
            tc = max(self.config.contact_tau_s, 1e-12)
            out = out + np.where(dt > 0, power * rc * (1.0 - np.exp(-np.clip(dt, 0, None) / tc)), 0.0)
        return out

    def _pulses_response(self, t_abs: np.ndarray, pulses: list[_Pulse]) -> np.ndarray:
        total = np.zeros_like(t_abs, dtype=float)
        for p in pulses:
            total += self._step(t_abs - p.on, p.power)
            if p.off is not None:
                total -= self._step(t_abs - p.off, p.power)
        return total

    def residual_rise(self, t_abs: np.ndarray | float) -> np.ndarray:
        """Temperature left over from closed pulses (K)."""
        t = np.atleast_1d(np.asarray(t_abs, dtype=float))
        closed = [p for p in self.pulses if p.off is not None]
        return self._pulses_response(t, closed)

    def drift(self, t_abs: np.ndarray | float) -> np.ndarray:
        return self.config.drift_k_per_s * np.atleast_1d(np.asarray(t_abs, dtype=float))

    def prune(self) -> None:
        """Forget closed pulses whose remaining contribution is negligible."""
        keep: list[_Pulse] = []
        for p in self.pulses:
            if p.off is not None and self.now - p.off > 10 * (p.off - p.on):
                c = self._pulses_response(np.array([self.now]), [p])[0]
                if abs(c) < 1e-7:
                    continue
            keep.append(p)
        self.pulses = keep

    def heated_signal(self, rel_times: np.ndarray, power: float) -> np.ndarray:
        """Sensor reading (K) of a new pulse started now, at rel_times, with sensor lag."""
        if len(rel_times) == 0:
            return rel_times
        sub = 8  # oversampling for the lag filter
        fine = np.linspace(0.0, rel_times[-1], sub * len(rel_times) + 1)
        x = self._step(fine, power)
        tau = self.lag_tau_s
        if tau > 0 and len(fine) > 1:
            h = fine[1] - fine[0]
            e = math.exp(-h / tau)
            g = (tau / h) * (1.0 - e)
            y = np.empty_like(x)
            y[0] = 0.0
            for k in range(len(x) - 1):
                y[k + 1] = x[k + 1] + (y[k] - x[k]) * e - (x[k + 1] - x[k]) * g
            x = y
        return np.interp(rel_times, fine, x)

    def noise(self, n: int, scale: float = 1.0) -> np.ndarray:
        return self.rng.normal(0.0, self.config.noise_k * scale, n)
