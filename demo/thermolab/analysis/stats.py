"""Consensus window across iterations and repeatability statistics (pure)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from .dfunction import SensorGeometry
from .window import WindowConfig, fit_window

FloatArray = NDArray[np.float64]


@dataclass(frozen=True)
class IterationData:
    times: FloatArray
    rise: FloatArray
    power: float


@dataclass
class Repeatability:
    mean: float
    std: float
    cv_percent: float
    n: int
    outliers: list[int]
    stable: bool

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def repeatability(
    values: list[float], stable_cv_percent: float, iqr_min: int = 5, iqr_factor: float = 1.5
) -> Repeatability:
    a = np.asarray(values, dtype=float)
    n = int(a.size)
    mean = float(a.mean())
    std = float(a.std(ddof=1)) if n > 1 else 0.0
    cv = 100.0 * std / mean if mean != 0 else float("inf")
    outliers: list[int] = []
    if n >= iqr_min:
        q1, q3 = np.percentile(a, [25, 75])
        lo, hi = q1 - iqr_factor * (q3 - q1), q3 + iqr_factor * (q3 - q1)
        outliers = [i for i, v in enumerate(a) if v < lo or v > hi]
    return Repeatability(mean, std, cv, n, outliers, bool(n > 1 and cv < stable_cv_percent))


@dataclass
class Candidate:
    start: int
    end: int
    source: str
    conductivities: list[float]
    diffusivities: list[float]
    in_band: bool
    cv_percent: float


@dataclass
class Consensus:
    chosen: Candidate
    candidates: list[Candidate] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


def consensus_window(
    data: list[IterationData],
    windows: list[tuple[int, int]],
    sensor: SensorGeometry,
    cfg: WindowConfig,
    half_thickness: float | None,
) -> Consensus:
    """Pick the window with the lowest CV of lambda across iterations; prefer the physics band."""
    if not data:
        raise ValueError("no iterations")
    n_points = int(data[0].times.size)
    min_len = max(cfg.min_window_points, int(math.ceil(cfg.min_window_fraction * n_points)))
    starts = [w[0] for w in windows]
    ends = [w[1] for w in windows]
    proposals: list[tuple[int, int, str]] = []
    lo, hi = max(starts), min(ends)
    if hi - lo >= min_len:
        proposals.append((lo, hi, "overlap"))
    else:
        proposals.append((int(np.median(starts)), int(np.median(ends)), "median"))
    proposals += [(s, e, f"iteration {i}") for i, (s, e) in enumerate(windows)]
    seen: set[tuple[int, int]] = set()
    cands: list[Candidate] = []
    for s, e, src in proposals:
        if (s, e) in seen or e - s < 3:
            continue
        seen.add((s, e))
        lams: list[float] = []
        kaps: list[float] = []
        band = True
        for d in data:
            fit, _ = fit_window(d.times, d.rise, d.power, sensor, s, e, cfg, half_thickness)
            lams.append(fit.conductivity)
            kaps.append(fit.kappa)
            band = band and fit.violation == 0.0
        arr = np.asarray(lams)
        if not np.all(np.isfinite(arr)):
            continue
        cv = 100.0 * float(arr.std(ddof=1)) / float(arr.mean()) if arr.size > 1 else 0.0
        cands.append(Candidate(s, e, src, lams, kaps, band, cv))
    if not cands:
        raise ValueError("no candidate window gives a finite conductivity")
    inside = [c for c in cands if c.in_band]
    pool = inside or cands
    chosen = min(pool, key=lambda c: c.cv_percent)
    flags = [] if inside else ["consensus_outside_physics_band"]
    return Consensus(chosen, cands, flags)
