"""Plot one simulated run: transients and residuals with the chosen window (docs/run-example.png)."""

from __future__ import annotations

import asyncio
import math
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from thermolab.driver import driver_session  # noqa: E402
from thermolab.pipeline.controller import Pipeline  # noqa: E402
from thermolab.presets import PRESETS  # noqa: E402
from thermolab.settings import DEFAULT_SETTINGS  # noqa: E402
from thermolab.sim_driver import SimulatedDriver  # noqa: E402
from thermolab.simulator import SimulatorConfig  # noqa: E402


def main(preset: str, out: Path) -> None:
    s = replace(DEFAULT_SETTINGS, time_compression=math.inf)
    driver = SimulatedDriver(SimulatorConfig(PRESETS[preset], seed=3), s, time_compression=math.inf)
    analysed: list[dict[str, Any]] = []
    scouts: list[dict[str, Any]] = []

    async def emit(type_: str, phase: str, progress: float, message: str, data: dict | None) -> None:
        if type_ == "transient_analyzed" and data:
            analysed.append(data)

    def record(r: dict[str, Any]) -> None:
        if r["phase"] == "search":
            scouts.append(r)

    async def go() -> dict[str, Any]:
        with driver_session(driver):
            return await Pipeline(driver, s, emit, threading.Event(), record=record).run()

    result = asyncio.run(go())
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4))
    for r in scouts:
        a1.plot(r["times"], r["rise"], color="0.75", lw=1)
    for d in analysed:
        a1.plot(d["times"], d["rise"], color="C0", lw=1)
    a1.set_xscale("log")
    a1.set_xlabel("time since heating started (s)")
    a1.set_ylabel("temperature rise (K)")
    a1.set_title(f"{PRESETS[preset].name}: scouts (grey) and precision series (blue)")
    last = analysed[-1]
    w = result["window"]
    a2.axvspan(last["times"][w["start"]], last["times"][w["end"] - 1], color="C0", alpha=0.12,
               label="consensus window")
    a2.plot(last["times"], last["residuals"], ".", ms=3, color="0.2")
    a2.axhline(0, color="0.6", lw=0.8)
    a2.set_ylim(-6 * last["noise"], 6 * last["noise"])
    a2.set_xlabel("time since heating started (s)")
    a2.set_ylabel("residual (K)")
    a2.set_title(f"residuals, last iteration; λ = {result['conductivity']:.4g} "
                 f"(true {PRESETS[preset].conductivity}), CV {result['repeatability']['cv_percent']:.2f}%")
    a2.legend(loc="upper right", fontsize=8)
    fig.tight_layout()
    fig.savefig(out, dpi=110)
    print(f"wrote {out}")


if __name__ == "__main__":
    preset = sys.argv[1] if len(sys.argv) > 1 else "pmma"
    main(preset, Path(sys.argv[2] if len(sys.argv) > 2 else "docs/run-example.png"))
