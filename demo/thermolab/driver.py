"""Instrument driver interface. The pipeline only talks to this Protocol.

Driver calls are blocking, like real instrument libraries. The pipeline runs
them in a worker thread. A real driver implements the same methods; nothing in
the pipeline knows that the demo driver is simulated.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import numpy as np

from .analysis.dfunction import SensorGeometry

SampleCallback = Callable[[int, float, float], None]  # (index, time_s, rise_k)


@dataclass(frozen=True)
class SensorInfo:
    geometry: SensorGeometry
    r0_ohm: float
    beta_per_k: float


@dataclass
class Transient:
    """One acquired heating transient. ``times`` are seconds since heater on."""

    times: np.ndarray
    resistances: np.ndarray
    rise: np.ndarray
    power_w: float
    heating_time_s: float
    requested_samples: int
    resting_resistance: float
    stalled: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "times": self.times.tolist(),
            "resistances": self.resistances.tolist(),
            "rise": self.rise.tolist(),
            "power_w": self.power_w,
            "heating_time_s": self.heating_time_s,
            "requested_samples": self.requested_samples,
            "resting_resistance": self.resting_resistance,
            "stalled": self.stalled,
            "notes": self.notes,
        }


@runtime_checkable
class InstrumentDriver(Protocol):
    simulated: bool

    @property
    def sensor(self) -> SensorInfo: ...

    @property
    def is_connected(self) -> bool: ...

    @property
    def heater_on(self) -> bool: ...

    def connect(self) -> None: ...

    def close(self) -> None: ...

    def read_resting_resistance(self) -> float:
        """Low, non-heating probe reading of the sensor resistance (ohm)."""
        ...

    def set_power(self, watts: float) -> None: ...

    def acquire_transient(
        self,
        heating_time_s: float,
        samples: int,
        on_sample: SampleCallback | None,
        stop: threading.Event,
    ) -> Transient:
        """Heat at the set power, stream samples, turn heating off, return the data.

        Must check ``stop`` between samples and raise RunCancelled after turning
        heating off. Must stop heating at once if the rise passes the ceiling.
        """
        ...

    def heater_off(self) -> None:
        """Turn heating off. Must never raise."""
        ...

    def idle(self, seconds: float, stop: threading.Event) -> None:
        """Wait on the instrument clock (real time for a real driver)."""
        ...

    def metadata(self) -> dict[str, Any]: ...


@contextmanager
def driver_session(driver: InstrumentDriver) -> Iterator[InstrumentDriver]:
    """Connect, yield, and on every exit path turn heating off and close."""
    driver.connect()
    try:
        yield driver
    finally:
        driver.heater_off()
        try:
            driver.close()
        except Exception:  # noqa: BLE001 - closing must not mask the original error
            pass
