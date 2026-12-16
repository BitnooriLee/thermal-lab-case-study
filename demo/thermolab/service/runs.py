"""Run manager: one instrument, one run at a time, one asyncio task per run."""

from __future__ import annotations

import asyncio
import math
import threading
import uuid
from dataclasses import dataclass, field, fields, replace
from typing import Any

from ..driver import InstrumentDriver
from ..errors import LabError, RunCancelled
from ..pipeline.controller import Pipeline, RunOptions
from ..presets import PRESETS, Material
from ..settings import DEFAULT_SETTINGS, Settings
from ..sim_driver import SimulatedDriver
from ..simulator import FaultConfig, SimulatorConfig
from .bundle import build_bundle
from .events import EventBus
from .models import StartRequest
from .storage import Storage

STOP_GRACE_S = 10.0  # after Stop, cancel the task if the worker has not returned by then


class InstrumentBusy(Exception):
    pass


@dataclass
class RunHandle:
    run_id: str
    driver: InstrumentDriver
    settings: Settings
    stop: threading.Event
    options: RunOptions
    task: asyncio.Task[None] | None = None
    precision: list[dict[str, Any]] = field(default_factory=list)


def settings_from(req: StartRequest) -> Settings:
    types = {f.name: f.type for f in fields(Settings)}
    overrides: dict[str, Any] = {
        k: int(v) if types[k] in ("int", int) else float(v) for k, v in req.settings_overrides.items()
    }
    if req.time_compression is not None:
        overrides["time_compression"] = math.inf if req.time_compression == 0 else req.time_compression
    if req.precision_iterations is not None:
        overrides["precision_iterations"] = req.precision_iterations
    return replace(DEFAULT_SETTINGS, **overrides)


def driver_from(req: StartRequest, s: Settings) -> SimulatedDriver:
    base = PRESETS[req.preset]
    material = Material(
        base.key if req.conductivity is None and req.volumetric_heat_capacity is None else "custom",
        base.name,
        req.conductivity or base.conductivity,
        req.volumetric_heat_capacity or base.volumetric_heat_capacity,
    )
    extra: dict[str, Any] = {}
    if req.noise_k is not None:
        extra["noise_k"] = req.noise_k
    if req.drift_k_per_s is not None:
        extra["drift_k_per_s"] = req.drift_k_per_s
    faults = FaultConfig(
        probability=dict(req.faults.probability),
        on_acquisitions={k: frozenset(v) for k, v in req.faults.on_acquisitions.items()},
    )
    cfg = SimulatorConfig(material, half_thickness_m=s.sample_half_thickness_m, faults=faults,
                          seed=req.seed, **extra)
    return SimulatedDriver(cfg, s)


class RunManager:
    def __init__(self, storage: Storage, bus: EventBus) -> None:
        self.storage = storage
        self.bus = bus
        self.active: RunHandle | None = None
        self.last: RunHandle | None = None
        self._start_lock = asyncio.Lock()

    @property
    def busy(self) -> bool:
        return self.active is not None

    async def start(self, req: StartRequest) -> str:
        async with self._start_lock:
            if self.active is not None:
                raise InstrumentBusy(self.active.run_id)
            s = settings_from(req)
            driver = driver_from(req, s)
            run_id = uuid.uuid4().hex[:12]
            self.storage.create_run(run_id, req.model_dump(), simulated=driver.simulated)
            options = RunOptions(s.precision_iterations, req.equilibrate, req.fixed_wait_s)
            handle = RunHandle(run_id, driver, s, threading.Event(), options)
            self.active = handle
            handle.task = asyncio.create_task(self._run(handle))
            return run_id

    async def stop(self, run_id: str) -> bool:
        h = self.active
        if h is None or h.run_id != run_id:
            return False
        h.stop.set()
        asyncio.get_running_loop().call_later(STOP_GRACE_S, self._force_cancel, h)
        return True

    def _force_cancel(self, h: RunHandle) -> None:
        if h.task is not None and not h.task.done():
            h.task.cancel()

    async def shutdown(self) -> None:
        h = self.active
        if h is not None and h.task is not None:
            h.stop.set()
            try:
                await asyncio.wait_for(asyncio.shield(h.task), STOP_GRACE_S)
            except (TimeoutError, asyncio.CancelledError):
                h.task.cancel()
            h.driver.heater_off()

    async def _run(self, h: RunHandle) -> None:
        rid = h.run_id

        async def emit(type_: str, phase: str, progress: float, message: str,
                       data: dict[str, Any] | None) -> None:
            await self.bus.publish(rid, type_, phase, progress, message, data)

        def record(rec: dict[str, Any]) -> None:
            self.storage.append_transient(rid, rec)
            if rec["phase"] == "precision" and rec["usable"]:
                h.precision.append(rec)

        pipeline = Pipeline(h.driver, h.settings, emit, h.stop, h.options, record)
        await emit("run_started", "setup", 0.0, "Run started", {"driver": h.driver.metadata()})
        try:
            await asyncio.to_thread(h.driver.connect)
            result = await pipeline.run()
            power = result["settings"]["power_w"]
            bundle = build_bundle(rid, h.settings, power, result["settings"]["heating_time_s"],
                                  h.precision, result)
            self.storage.write_json(rid, "run.json", bundle)
            self.storage.write_json(rid, "result.json", result)
            self.storage.update_snapshot(rid, status="completed", result=result)
            cv = result["repeatability"]["cv_percent"]
            await emit("run_completed", "done", 1.0,
                       f"lambda = {result['conductivity']:.4g} W/(m K), CV {cv:.2f}%", {"result": result})
        except (RunCancelled, asyncio.CancelledError):
            self.storage.update_snapshot(rid, status="cancelled")
            await emit("run_cancelled", "done", 1.0, "Run stopped by operator", None)
        except LabError as exc:
            err = exc.to_dict()
            self.storage.write_json(rid, "result.json", {"error": err})
            self.storage.update_snapshot(rid, status="failed", error=err)
            await emit("run_failed", "done", 1.0, f"{exc.code}: {exc.message}", {"error": err})
        except Exception as exc:  # noqa: BLE001 - report any bug as a failed run, never hang
            err = {"code": "internal", "category": "analysis", "message": str(exc),
                   "action": "Report this run id; the event log has the details.", "details": {}}
            self.storage.update_snapshot(rid, status="failed", error=err)
            await emit("run_failed", "done", 1.0, f"internal: {exc}", {"error": err})
        finally:
            h.driver.heater_off()  # never raises
            await asyncio.to_thread(h.driver.close)
            self.last = h
            self.active = None
