"""Run file ("thermolab-run/1") for offline re-analysis.

    {
      "format": "thermolab-run/1",
      "run_id": "...",
      "sensor": {"radius_m": .., "rings": .., "ring_width_m": ..},
      "sample_half_thickness_m": ..,
      "power_w": .., "heating_time_s": ..,
      "iterations": [{"times": [...], "rise": [...]}, ...],   # same length each
      "stored": {"window": {"start": .., "end": ..}, "conductivity": ..}
    }
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import numpy as np

from ..analysis.series import analyse_iterations, summarise_series
from ..analysis.stats import IterationData
from ..settings import Settings

FORMAT = "thermolab-run/1"


def build_bundle(
    run_id: str, settings: Settings, power: float, heating_time: float,
    iterations: list[dict[str, Any]], result: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "run_id": run_id,
        "sensor": {"radius_m": settings.sensor_radius_m, "rings": settings.sensor_rings,
                   "ring_width_m": settings.ring_width_m},
        "sample_half_thickness_m": settings.sample_half_thickness_m,
        "power_w": power,
        "heating_time_s": heating_time,
        "iterations": [{"times": it["times"], "rise": it["rise"]} for it in iterations],
        "stored": None if result is None else {
            "window": {"start": result["window"]["start"], "end": result["window"]["end"]},
            "conductivity": result["conductivity"],
        },
    }


def reanalyse(bundle: dict[str, Any], base: Settings) -> dict[str, Any]:
    """Run the live analysis code on a saved run file."""
    if bundle.get("format") != FORMAT:
        raise ValueError(f"unsupported format {bundle.get('format')!r}; expected {FORMAT}")
    iters = bundle.get("iterations") or []
    if not iters:
        raise ValueError("run file has no iterations")
    lengths = {len(it["times"]) for it in iters}
    if len(lengths) != 1:
        raise ValueError("iterations have different point counts")
    sensor = bundle["sensor"]
    s = replace(base, sensor_radius_m=sensor["radius_m"], sensor_rings=int(sensor["rings"]),
                ring_width_m=sensor["ring_width_m"],
                sample_half_thickness_m=bundle["sample_half_thickness_m"])
    power = float(bundle["power_w"])
    data = [IterationData(np.asarray(it["times"], float), np.asarray(it["rise"], float), power)
            for it in iters]
    analyses = analyse_iterations(data, s)
    summary = summarise_series(data, analyses, s)
    return {"source_run_id": bundle.get("run_id"), "stored": bundle.get("stored"), "now": summary}
