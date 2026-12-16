"""Pipeline controller: one asyncio task per run, owning every phase.

Driver calls are blocking and run in a worker thread (asyncio.to_thread).
Samples streamed from the worker reach the event loop through
loop.call_soon_threadsafe into an asyncio.Queue; a forwarder task publishes
them in order. Stop sets a threading.Event that the worker checks between
samples, so a Stop is honoured even while a transient is running.
"""

from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from ..analysis import search
from ..analysis.config import sensor_geometry, window_config
from ..analysis.series import summarise_series
from ..analysis.stats import IterationData
from ..analysis.validate import acquisition_problem
from ..analysis.window import TransientAnalysis, analyse_transient
from ..driver import InstrumentDriver, Transient
from ..errors import ConnectionLost, MeasurementError, SafetyError
from ..settings import Settings

EmitFn = Callable[[str, str, float, str, dict[str, Any] | None], Awaitable[None]]
RecordFn = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class RunOptions:
    precision_iterations: int = 5
    equilibrate: bool = True
    fixed_wait_s: float = 0.0  # used instead of equilibration when equilibrate is False


@dataclass
class SearchResult:
    power: float
    heating_time: float
    kappa: float
    conductivity: float
    iterations: int
    retries: int
    history: list[dict[str, Any]] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


class Pipeline:
    def __init__(
        self,
        driver: InstrumentDriver,
        settings: Settings,
        emit: EmitFn,
        stop: threading.Event,
        options: RunOptions | None = None,
        record: RecordFn | None = None,
    ) -> None:
        self.driver = driver
        self.s = settings
        self.emit = emit
        self.stop = stop
        self.options = options or RunOptions(settings.precision_iterations)
        self.record = record or (lambda _r: None)
        self.wcfg = window_config(settings)
        self.sensor = sensor_geometry(settings)
        self.warnings: list[str] = []
        self.baseline = math.nan
        self._queue: asyncio.Queue[tuple[str, str, float, str, dict[str, Any]]] = asyncio.Queue()
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------------ helpers
    async def _forward(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                await self.emit(*item)
            finally:
                self._queue.task_done()

    async def _thread(self, fn: Callable[..., Any], *args: Any) -> Any:
        return await asyncio.to_thread(fn, *args)

    async def _warn(self, phase: str, progress: float, message: str, **data: Any) -> None:
        self.warnings.append(message)
        await self.emit("warning", phase, progress, message, data or None)

    def _analyse(self, tr: Transient) -> TransientAnalysis:
        return analyse_transient(
            tr.times, tr.rise, tr.power_w, self.sensor, self.wcfg, self.s.sample_half_thickness_m
        )

    def _post_rise_check(self, a: TransientAnalysis, power: float) -> None:
        if a.total_rise > self.s.rise_ceiling_k:
            raise SafetyError(
                "rise_ceiling_post",
                f"Total rise {a.total_rise:.2f} K is above the {self.s.rise_ceiling_k} K ceiling.",
                "Lower the heating power.",
                suggested_power_w=power * self.s.target_rise_k / a.total_rise,
            )

    async def _acquire(
        self, phase: str, progress: float, power: float, heating_time: float, label: str
    ) -> Transient:
        """One acquisition with live sample events. Raises ConnectionLost/SafetyError/RunCancelled."""
        loop = self._loop
        assert loop is not None
        every = self.s.sample_event_every
        buf_t: list[float] = []
        buf_y: list[float] = []

        def on_sample(i: int, t: float, y: float) -> None:
            buf_t.append(round(t, 6))
            buf_y.append(round(y, 6))
            if len(buf_t) >= every:
                payload = {"label": label, "t": buf_t.copy(), "rise": buf_y.copy(), "first": i == every - 1}
                buf_t.clear()
                buf_y.clear()
                loop.call_soon_threadsafe(
                    self._queue.put_nowait, ("samples", phase, progress, "", payload)
                )

        def work() -> Transient:
            try:
                self.driver.set_power(power)
                return self.driver.acquire_transient(
                    heating_time, self.s.samples_per_transient, on_sample, self.stop
                )
            finally:
                self.driver.heater_off()  # worker finally: heating off on every exit

        await self.emit("transient_started", phase, progress, f"{label}: {power:.4g} W for {heating_time:.4g} s",
                        {"label": label, "power_w": power, "heating_time_s": heating_time})
        try:
            tr = await self._thread(work)
        finally:
            if buf_t:
                self._queue.put_nowait(("samples", phase, progress, "", {"label": label, "t": buf_t, "rise": buf_y}))
            await self._queue.join()
        return tr

    async def _recover(self) -> None:
        def work() -> None:
            self.driver.heater_off()
            try:
                self.driver.close()
            finally:
                self.driver.connect()

        await self._thread(work)

    async def _acquire_usable(
        self, phase: str, progress: float, power: float, heating_time: float, label: str,
        before_retry: Callable[[], Awaitable[Any]] | None = None,
    ) -> Transient | None:
        """Acquire, check, and retry an unusable transient a limited number of times.

        ``before_retry`` runs before each retry: the aborted transient left heat in
        the sample, so the sample must be back at rest before heating again.
        """
        for attempt in range(self.s.acquisition_retries + 1):
            reason: str
            if attempt > 0 and before_retry is not None:
                await before_retry()
            try:
                tr = await self._acquire(phase, progress, power, heating_time, label)
                problem = acquisition_problem(
                    tr.times, tr.rise, heating_time, self.s.samples_per_transient,
                    tr.stalled, self.s.timing_tolerance, self.s.min_rise_for_fit_k,
                    check_rise=phase != "search",
                )
                self.record({"phase": phase, "label": label, "attempt": attempt,
                             "usable": problem is None, "problem": problem, **tr.to_dict()})
                if problem is None:
                    return tr
                reason = problem
            except ConnectionLost as exc:
                reason = exc.code
            await self.emit("transient_unusable", phase, progress,
                            f"{label}: unusable ({reason}), attempt {attempt + 1}",
                            {"label": label, "reason": reason, "attempt": attempt})
            await self._recover()
        return None

    # ------------------------------------------------------------------ phases
    async def run(self) -> dict[str, Any]:
        self._loop = asyncio.get_running_loop()
        forwarder = asyncio.create_task(self._forward())
        try:
            await self.emit("phase_started", "setup", 0.0, "Reading resting baseline", None)
            self.baseline = await self._thread(self.driver.read_resting_resistance)
            await self.emit("baseline", "setup", 0.01, f"Baseline {self.baseline:.6f} ohm",
                            {"resistance_ohm": self.baseline})
            found = await self.settings_search()
            return await self.precision_series(found)
        finally:
            forwarder.cancel()

    async def settings_search(self) -> SearchResult:
        s = self.s
        phase = "search"
        await self.emit("phase_started", phase, 0.02, "Phase 1: searching heating settings", None)
        power, time_s = s.seed_power_w, s.seed_time_s
        kappa_est: float | None = None
        power_failures = 0
        retries = 0
        history: list[dict[str, Any]] = []
        flags: list[str] = []
        for it in range(s.max_search_iterations):
            progress = 0.02 + 0.28 * it / s.max_search_iterations
            if it > 0:
                retries += 1
                wait = search.retry_wait(retries, s)
                await self.emit("cooling_wait", phase, progress, f"Cooling {wait:.0f} s before next scout",
                                {"wait_s": wait})
                await self._thread(self.driver.idle, wait, self.stop)
            search.check_power_ceiling(power, s)
            tr = await self._acquire_usable(
                phase, progress, power, time_s, f"scout {it + 1}",
                lambda: self._thread(self.driver.idle, search.retry_wait(1, s), self.stop),
            )
            if tr is None:
                raise MeasurementError("scout_unusable", "Scout transients kept failing.",
                                       "Check the instrument connection and sensor.")
            a = await self._thread(self._analyse, tr)
            self._post_rise_check(a, power)
            above_floor = a.total_rise >= search.noise_floor(a.noise, s)
            no_window = "outside_physics_band" in a.flags
            if above_floor and not no_window:
                kappa_est = a.window.kappa
            step: dict[str, Any] = {"iteration": it + 1, "power_w": power, "heating_time_s": time_s,
                                    "rise_k": a.total_rise, "noise_k": a.noise,
                                    "kappa": a.window.kappa if above_floor else None,
                                    "conductivity": a.window.conductivity if above_floor else None}
            if above_floor and no_window and time_s > s.min_heating_time_s:
                new_time = search.shorten_without_window(time_s, s)
                prop = search.propose_power(power, a.total_rise, a.noise, s)
                step.update(action="time_shorten_no_window", next_power_w=prop.power, next_time_s=new_time)
                history.append(step)
                await self.emit("scout_result", phase, progress,
                                f"Scout {it + 1}: no window inside the physics band -> shorten to "
                                f"{new_time:.4g} s", step)
                search.check_power_ceiling(prop.power, s)
                power, time_s = prop.power, new_time
                continue
            if not search.rise_in_band(a.total_rise, s):
                prop = search.propose_power(power, a.total_rise, a.noise, s)
                power_failures += 1
                new_time = time_s
                if power_failures >= s.power_failures_before_time:
                    new_time = search.lengthen_time(time_s, kappa_est, s)
                step.update(action=prop.reason, next_power_w=prop.power, next_time_s=new_time)
                history.append(step)
                await self.emit("scout_result", phase, progress,
                                f"Scout {it + 1}: rise {a.total_rise:.3g} K out of band -> {prop.reason}", step)
                search.check_power_ceiling(prop.power, s)  # hard stop, never clamp
                power, time_s = prop.power, new_time
                continue
            power_failures = 0
            if kappa_est is None:  # in band but no usable window: keep searching
                raise MeasurementError("no_diffusivity", "Rise in band but no usable analysis window.",
                                       "Check the sample size against the sensor.")
            target = search.target_time(kappa_est, s)
            new_time, kind = search.choose_heating_time(time_s, target, s)
            step.update(action=f"time_{kind}", target_time_s=target)
            if kind == "keep":
                history.append(step)
                await self.emit("scout_result", phase, progress,
                                f"Scout {it + 1}: rise {a.total_rise:.3g} K in band, time accepted", step)
                result = SearchResult(power, time_s, kappa_est, a.window.conductivity, it + 1, retries,
                                      history, flags)
                await self.emit("settings_chosen", phase, 0.3,
                                f"Settings: {power:.4g} W, {time_s:.4g} s",
                                {"power_w": power, "heating_time_s": time_s, "kappa": kappa_est,
                                 "iterations": it + 1})
                return result
            rs = search.rescale_power(power, a.window.intercept, a.window.slope, kappa_est,
                                      new_time, self.sensor, s)
            if rs.refused:
                flags.append("time_rescale_refused")
                step.update(action="rescale_refused", predicted_rise_k=rs.predicted_rise)
                history.append(step)
                await self._warn(phase, progress, "Time change refused: predicted rise above band; "
                                 "keeping scout settings", predicted_rise_k=rs.predicted_rise)
                return SearchResult(power, time_s, kappa_est, a.window.conductivity, it + 1, retries,
                                    history, flags)
            step.update(next_power_w=rs.power, next_time_s=new_time, predicted_rise_k=rs.predicted_rise)
            history.append(step)
            await self.emit("scout_result", phase, progress,
                            f"Scout {it + 1}: time {kind} to {new_time:.4g} s, power {rs.power:.4g} W", step)
            search.check_power_ceiling(rs.power, s)
            power, time_s = rs.power, new_time
        raise MeasurementError(
            "search_exhausted",
            f"No acceptable settings after {s.max_search_iterations} scouts.",
            "Check sensor contact and sample size; the rise never settled in the band.",
            history=history,
        )

    async def equilibrate(self, progress: float, label: str) -> bool:
        s = self.s
        phase = "precision"
        elapsed = 0.0
        while True:
            r = await self._thread(self.driver.read_resting_resistance)
            dev = abs(r / self.baseline - 1.0)
            remaining = max(s.equil_timeout_s - elapsed, 0.0)
            await self.emit("equilibration", phase, progress,
                            f"{label}: waiting for rest, deviation {dev:.2e}",
                            {"elapsed_s": elapsed, "remaining_s": remaining, "deviation": dev,
                             "tolerance": s.equil_tolerance})
            if dev <= s.equil_tolerance:
                return True
            if elapsed >= s.equil_timeout_s:
                await self._warn(phase, progress, f"{label}: equilibration timed out "
                                 f"(deviation {dev:.2e}); proceeding", deviation=dev)
                return False
            await self._thread(self.driver.idle, s.equil_poll_s, self.stop)
            elapsed += s.equil_poll_s

    async def _settle(self, progress: float, label: str) -> None:
        if self.options.equilibrate:
            await self.equilibrate(progress, label)
        elif self.options.fixed_wait_s > 0:
            await self._thread(self.driver.idle, self.options.fixed_wait_s, self.stop)

    async def precision_series(self, found: SearchResult) -> dict[str, Any]:
        s = self.s
        phase = "precision"
        n = self.options.precision_iterations
        power, clamped = search.clamp_power(found.power, s)
        if clamped:
            await self._warn(phase, 0.3, f"Power clamped to ceiling {s.power_ceiling_w} W")
        await self.emit("phase_started", phase, 0.3, f"Phase 2: {n} precision transients", None)
        data: list[IterationData] = []
        analyses: list[TransientAnalysis] = []
        kept: list[int] = []
        for i in range(n):
            progress = 0.3 + 0.65 * i / n
            label = f"iteration {i + 1}"
            await self._settle(progress, label)
            tr = await self._acquire_usable(phase, progress, power, found.heating_time, label,
                                            lambda p=progress, lb=label: self._settle(p, lb))
            if tr is None:
                await self.emit("iteration_dropped", phase, progress, f"{label}: dropped after retries",
                                {"iteration": i})
                self.warnings.append(f"{label} dropped")
                continue
            a = await self._thread(self._analyse, tr)
            self._post_rise_check(a, power)
            data.append(IterationData(tr.times, tr.rise, power))
            analyses.append(a)
            kept.append(i)
            await self.emit("transient_analyzed", phase, 0.3 + 0.65 * (i + 1) / n,
                            f"{label}: lambda {a.window.conductivity:.4g} W/mK ({'good' if a.window.good else 'bad'})",
                            {"iteration": i, "times": a.times.tolist(), "rise": a.rise.tolist(),
                             "residuals": a.residuals.tolist(), **a.summary()})
        if not data:
            raise MeasurementError("no_usable_iterations", "Every precision transient was unusable.",
                                   "Check the instrument connection and sensor, then rerun.")
        return await self._finish(found, power, clamped, data, analyses, kept)

    async def _finish(
        self, found: SearchResult, power: float, clamped: bool,
        data: list[IterationData], analyses: list[TransientAnalysis], kept: list[int],
    ) -> dict[str, Any]:
        await self.emit("phase_started", "analysis", 0.96, "Consensus window and repeatability", None)
        summary = await self._thread(summarise_series, data, analyses, self.s)
        for k, item in zip(kept, summary["iterations"], strict=True):
            item["index"] = k
        result: dict[str, Any] = {
            **summary,
            "settings": {"power_w": power, "heating_time_s": found.heating_time, "power_clamped": clamped},
            "search": {"iterations": found.iterations, "retries": found.retries, "history": found.history},
            "flags": sorted({*found.flags, *summary["flags"]}),
            "warnings": list(self.warnings),
            "driver": self.driver.metadata(),
        }
        true = result["driver"].get("true_conductivity")
        if true:
            result["relative_error"] = result["conductivity"] / true - 1.0
        return result
