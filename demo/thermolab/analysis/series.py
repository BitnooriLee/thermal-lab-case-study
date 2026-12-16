"""Multi-iteration result: consensus window + repeatability.

Used by the live pipeline and by offline re-analysis, so both take exactly the
same code path.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from ..settings import Settings
from .config import sensor_geometry, window_config
from .stats import IterationData, consensus_window, repeatability
from .window import TransientAnalysis, analyse_transient


def analyse_iterations(data: list[IterationData], s: Settings) -> list[TransientAnalysis]:
    sensor, cfg = sensor_geometry(s), window_config(s)
    return [
        analyse_transient(d.times, d.rise, d.power, sensor, cfg, s.sample_half_thickness_m) for d in data
    ]


def summarise_series(
    data: list[IterationData], analyses: list[TransientAnalysis], s: Settings
) -> dict[str, Any]:
    cons = consensus_window(
        data,
        [(a.window.start, a.window.end) for a in analyses],
        sensor_geometry(s),
        window_config(s),
        s.sample_half_thickness_m,
    )
    rep = repeatability(cons.chosen.conductivities, s.stable_cv_percent, s.iqr_min_iterations, s.iqr_factor)
    times = data[0].times
    c = cons.chosen
    return {
        "conductivity": rep.mean,
        "diffusivity": float(np.mean(c.diffusivities)),
        "repeatability": rep.to_dict(),
        "window": {
            "start": c.start, "end": c.end, "source": c.source, "in_band": c.in_band,
            "t_start": float(times[c.start]), "t_end": float(times[c.end - 1]),
        },
        "iterations": [
            {"conductivity": c.conductivities[j], "conductivity_own_window": a.window.conductivity,
             **a.summary()}
            for j, a in enumerate(analyses)
        ],
        "candidates": [
            {"start": k.start, "end": k.end, "source": k.source, "cv_percent": k.cv_percent,
             "in_band": k.in_band}
            for k in cons.candidates
        ],
        "flags": sorted({*cons.flags, *(f for a in analyses for f in a.flags)}),
    }
