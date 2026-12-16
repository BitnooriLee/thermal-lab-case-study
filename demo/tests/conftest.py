from __future__ import annotations

import asyncio
import math
import threading
from dataclasses import replace
from typing import Any

import pytest

from thermolab.driver import driver_session
from thermolab.pipeline.controller import Pipeline, RunOptions
from thermolab.presets import PRESETS
from thermolab.settings import DEFAULT_SETTINGS, Settings
from thermolab.sim_driver import SimulatedDriver
from thermolab.simulator import SimulatorConfig


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark tests by folder: tests/unit -> unit, tests/integration -> integration."""
    for item in items:
        path = str(item.fspath)
        if "/unit/" in path:
            item.add_marker(pytest.mark.unit)
        elif "/integration/" in path:
            item.add_marker(pytest.mark.integration)


FAST = replace(DEFAULT_SETTINGS, time_compression=math.inf)


class Recorder:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def __call__(self, type_: str, phase: str, progress: float, message: str,
                       data: dict[str, Any] | None) -> None:
        self.events.append({"type": type_, "phase": phase, "progress": progress, "message": message,
                            "data": data})

    def types(self) -> list[str]:
        return [e["type"] for e in self.events]


def make_driver(preset: str = "glass", settings: Settings = FAST, compression: float = math.inf,
                **sim: Any) -> SimulatedDriver:
    sim.setdefault("seed", 7)
    sim.setdefault("half_thickness_m", settings.sample_half_thickness_m)
    cfg = SimulatorConfig(PRESETS[preset], **sim)
    return SimulatedDriver(cfg, settings, time_compression=compression)


def run_pipeline(
    driver: SimulatedDriver,
    settings: Settings = FAST,
    options: RunOptions | None = None,
    stop: threading.Event | None = None,
) -> tuple[dict[str, Any], Recorder, list[dict[str, Any]]]:
    rec = Recorder()
    records: list[dict[str, Any]] = []

    async def go() -> dict[str, Any]:
        with driver_session(driver):
            p = Pipeline(driver, settings, rec, stop or threading.Event(), options, records.append)
            return await p.run()

    return asyncio.run(go()), rec, records
