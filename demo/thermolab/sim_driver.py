"""SimulatedDriver: the InstrumentDriver implementation backed by SimulatedSample."""

from __future__ import annotations

import math
import threading
import time
from typing import Any

import numpy as np

from .driver import SampleCallback, SensorInfo, Transient
from .errors import ConnectionLost, MeasurementError, RunCancelled, SafetyError
from .settings import DEFAULT_SETTINGS, Settings
from .simulator import FAULT_KINDS, SimulatedSample, SimulatorConfig


class SimulatedDriver:
    simulated = True

    def __init__(
        self,
        config: SimulatorConfig,
        settings: Settings = DEFAULT_SETTINGS,
        time_compression: float | None = None,
    ) -> None:
        self.config = config
        self.settings = settings
        self.sample = SimulatedSample(config, settings)
        self.compression = settings.time_compression if time_compression is None else time_compression
        self._connected = False
        self._power = 0.0
        self._acquisitions = 0
        self._fault_rng = np.random.default_rng(config.seed + 1_000_003)
        self.heater_log: list[tuple[float, bool]] = []  # (sim time, on?) for tests
        self.connect_count = 0
        self._sensor = SensorInfo(self.sample.geometry, settings.sensor_r0_ohm, settings.sensor_beta_per_k)

    # --- properties ---
    @property
    def sensor(self) -> SensorInfo:
        return self._sensor

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def heater_on(self) -> bool:
        return self.sample.heating

    @property
    def acquisitions(self) -> int:
        return self._acquisitions

    def metadata(self) -> dict[str, Any]:
        m = self.config.material
        return {
            "driver": "simulated",
            "material": m.key,
            "true_conductivity": m.conductivity,
            "true_diffusivity": m.diffusivity,
            "noise_k": self.config.noise_k,
            "drift_k_per_s": self.config.drift_k_per_s,
            "seed": self.config.seed,
        }

    # --- session ---
    def connect(self) -> None:
        self._connected = True
        self.connect_count += 1

    def close(self) -> None:
        self._connected = False

    def _require_connection(self) -> None:
        if not self._connected:
            raise ConnectionLost(
                "not_connected", "Instrument is not connected.", "Reconnect the instrument and retry."
            )

    # --- readings ---
    def _to_resistance(self, rise_k: np.ndarray | float) -> np.ndarray:
        s = self._sensor
        return s.r0_ohm * (1.0 + s.beta_per_k * np.asarray(rise_k, dtype=float))

    def read_resting_resistance(self) -> float:
        self._require_connection()
        now = np.array([self.sample.now])
        temp = self.sample.residual_rise(now) + self.sample.drift(now)
        temp = temp + self.sample.noise(1, 1.0 / math.sqrt(self.settings.probe_readings))
        return float(self._to_resistance(temp)[0])

    def set_power(self, watts: float) -> None:
        self._require_connection()
        if watts <= 0 or not math.isfinite(watts):
            raise MeasurementError("bad_power", f"Invalid power {watts!r} W.", "Use a positive power.")
        self._power = watts

    def heater_off(self) -> None:
        # Never raises. The simulated hardware interlock works even without a connection.
        try:
            if self.sample.heating:
                self.sample.heater_off()
                self.heater_log.append((self.sample.now, False))
        except Exception:  # noqa: BLE001
            pass

    def _sleep_wall(self, sim_seconds: float) -> None:
        if math.isfinite(self.compression) and self.compression > 0 and sim_seconds > 0:
            time.sleep(sim_seconds / self.compression)

    def idle(self, seconds: float, stop: threading.Event) -> None:
        remaining = seconds
        chunk = 0.05 * self.compression if math.isfinite(self.compression) else seconds
        while remaining > 0:
            if stop.is_set():
                raise RunCancelled()
            step = min(remaining, max(chunk, 1e-9))
            self._sleep_wall(step)
            self.sample.now += step
            remaining -= step
        self.sample.prune()

    # --- faults ---
    def _faults_for(self, index: int) -> set[str]:
        fired: set[str] = set()
        f = self.config.faults
        for kind in FAULT_KINDS:
            if index in f.on_acquisitions.get(kind, frozenset()):
                fired.add(kind)
            elif self._fault_rng.random() < f.probability.get(kind, 0.0):
                fired.add(kind)
        return fired

    # --- acquisition ---
    def acquire_transient(
        self,
        heating_time_s: float,
        samples: int,
        on_sample: SampleCallback | None,
        stop: threading.Event,
    ) -> Transient:
        self._require_connection()
        st = self.settings
        if not st.min_heating_time_s <= heating_time_s <= st.max_heating_time_s:
            raise MeasurementError(
                "bad_heating_time",
                f"Heating time {heating_time_s:.3g} s outside driver limits.",
                "Choose a heating time inside the driver limits.",
            )
        index = self._acquisitions
        self._acquisitions += 1
        faults = self._faults_for(index)

        resting = self.read_resting_resistance()
        dt = heating_time_s / samples
        rel = dt * np.arange(1, samples + 1)
        t0 = self.sample.now
        signal = self.sample.heated_signal(rel, self._power)
        background = self.sample.residual_rise(t0 + rel) + self.sample.drift(t0 + rel)
        temps = signal + background + self.sample.noise(samples)
        resist = self._to_resistance(temps)
        s = self._sensor
        rise_all = (resist / resting - 1.0) / s.beta_per_k

        keep = np.ones(samples, dtype=bool)
        stamps = rel.copy()
        stop_at = samples
        stalled = False
        notes: list[str] = []
        if "drop" in faults:
            drop = self._fault_rng.choice(samples, size=max(1, samples // 10), replace=False)
            keep[drop] = False
            notes.append("fault:drop")
        if "late" in faults:
            late = self._fault_rng.choice(samples, size=max(1, samples // 20), replace=False)
            stamps[late] += 0.6 * dt
            notes.append("fault:late")
        if "truncate" in faults:
            stop_at = int(samples * 0.7)
            notes.append("fault:truncate")
        if "stall" in faults:
            stop_at = int(samples * 0.4)
            stalled = True
            notes.append("fault:stall")
        disconnect_at = int(samples * 0.3) if "disconnect" in faults else None

        self.sample.heater_on(self._power)
        self.heater_log.append((t0, True))
        out_idx: list[int] = []
        try:
            for i in range(samples):
                if stop.is_set():
                    raise RunCancelled()
                if disconnect_at is not None and i == disconnect_at:
                    self._connected = False
                    raise ConnectionLost(
                        "connection_lost",
                        "Instrument connection lost during acquisition.",
                        "Check the cable; the pipeline reconnects and retries.",
                    )
                if i >= stop_at:
                    if stalled:
                        self._sleep_wall(st.stall_timeout_s)
                        self.sample.now = t0 + rel[i - 1] + st.stall_timeout_s
                    break
                self._sleep_wall(dt)
                self.sample.now = t0 + rel[i]
                if rise_all[i] > st.rise_ceiling_k:
                    self.heater_off()
                    rise = float(rise_all[i])
                    raise SafetyError(
                        "rise_ceiling",
                        f"Temperature rise {rise:.2f} K passed the {st.rise_ceiling_k} K ceiling.",
                        "Lower the heating power.",
                        suggested_power_w=self._power * st.target_rise_k / rise,
                    )
                if keep[i]:
                    out_idx.append(i)
                    if on_sample is not None:
                        on_sample(i, float(stamps[i]), float(rise_all[i]))
            if stop_at == samples:
                self.sample.now = t0 + heating_time_s
        finally:
            self.heater_off()
        idx = np.array(out_idx, dtype=int)
        return Transient(
            times=stamps[idx],
            resistances=resist[idx],
            rise=rise_all[idx],
            power_w=self._power,
            heating_time_s=heating_time_s,
            requested_samples=samples,
            resting_resistance=resting,
            stalled=stalled,
            notes=notes,
        )
