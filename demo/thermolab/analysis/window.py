"""Fit one transient and choose its analysis window from the residuals.

For a trial diffusivity kappa, x = D(tau(t, kappa)) makes the rise a straight
line, dT = c0 + c1 x. The fit scans kappa on a log grid for all candidate
windows at once (prefix sums make each window's least-squares fit O(1)), then
refines kappa by a parabola in log kappa. The chosen kappa is the one with the
lowest residual sum of squares, as in the usual iterative plane-source fit.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from numpy.typing import NDArray

from .dfunction import DTable, SensorGeometry, conductivity_from_slope, table_for
from .residuals import CheckResult, run_checks

FloatArray = NDArray[np.float64]
IntArray = NDArray[np.int64]


@dataclass(frozen=True)
class WindowConfig:
    skip_points: int = 3
    min_window_points: int = 30
    min_window_fraction: float = 0.2
    window_step: int = 3
    check_z_limit: float = 3.0
    se_tie_tolerance: float = 0.10
    kappa_grid_min: float = 1e-8
    kappa_grid_max: float = 1e-3
    kappa_grid_points: int = 161
    min_tau_end: float = 0.3
    probing_depth_fraction: float = 0.9
    min_span_fraction: float = 0.3


@dataclass
class WindowFit:
    start: int  # first index
    end: int  # one past the last index
    kappa: float
    slope: float
    intercept: float
    conductivity: float
    se: float
    checks: list[CheckResult]
    violation: float  # 0 inside the physics band

    @property
    def length(self) -> int:
        return self.end - self.start

    @property
    def failures(self) -> int:
        return sum(1 for c in self.checks if not c.passed)

    @property
    def good(self) -> bool:
        return self.failures == 0


@dataclass
class TransientAnalysis:
    window: WindowFit
    times: FloatArray
    rise: FloatArray
    x: FloatArray  # D(tau) at the chosen kappa, all points
    fitted: FloatArray  # c0 + c1 x, all points
    residuals: FloatArray  # rise - fitted, all points
    total_rise: float
    noise: float
    windows_scanned: int
    flags: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        w = self.window
        return {
            "start": w.start,
            "end": w.end,
            "t_start": float(self.times[w.start]),
            "t_end": float(self.times[w.end - 1]),
            "conductivity": w.conductivity,
            "diffusivity": w.kappa,
            "verdict": "good" if w.good else "bad",
            "checks": {c.name: {"value": c.value, "z": c.z, "passed": c.passed} for c in w.checks},
            "se": w.se,
            "total_rise": self.total_rise,
            "noise": self.noise,
            "windows_scanned": self.windows_scanned,
            "flags": list(self.flags),
        }


def candidate_windows(n: int, cfg: WindowConfig) -> tuple[IntArray, IntArray]:
    """All (start, end) pairs on the step grid; end is exclusive."""
    min_len = max(cfg.min_window_points, int(math.ceil(cfg.min_window_fraction * n)))
    starts = np.arange(cfg.skip_points, n - min_len + 1, cfg.window_step)
    ends_grid = np.arange(n, cfg.skip_points + min_len - 1, -cfg.window_step)[::-1]
    s_list: list[int] = []
    e_list: list[int] = []
    for s in starts:
        for e in ends_grid:
            if e - s >= min_len:
                s_list.append(int(s))
                e_list.append(int(e))
    return np.array(s_list, dtype=np.int64), np.array(e_list, dtype=np.int64)


def estimate_noise(rise: FloatArray, skip: int = 0) -> float:
    """Reading noise from second differences (insensitive to a smooth signal)."""
    y = rise[skip:]
    if y.size < 4:
        return 0.0
    return float(np.std(np.diff(y, n=2)) / math.sqrt(6.0))


def total_rise(rise: FloatArray, tail: int = 5) -> float:
    return float(np.mean(rise[-tail:])) if rise.size else 0.0


def _kappa_grid(cfg: WindowConfig) -> FloatArray:
    return np.logspace(
        math.log10(cfg.kappa_grid_min), math.log10(cfg.kappa_grid_max), cfg.kappa_grid_points
    )


def _best_kappa(
    times: FloatArray, rise: FloatArray, table: DTable, radius: float,
    starts: IntArray, ends: IntArray, cfg: WindowConfig,
) -> FloatArray:
    """Least-squares kappa for every window (vectorised over the grid)."""
    grid = _kappa_grid(cfg)
    tau = np.sqrt(np.outer(grid, times)) / radius  # K x N
    x = table(tau.ravel()).reshape(tau.shape)
    y = np.broadcast_to(rise, x.shape)

    def prefix(a: FloatArray) -> FloatArray:
        return np.concatenate([np.zeros((a.shape[0], 1)), np.cumsum(a, axis=1)], axis=1)

    px, pxx, py, pxy, pyy = (prefix(a) for a in (x, x * x, y, x * y, y * y))
    n = (ends - starts).astype(float)

    def win(p: FloatArray) -> FloatArray:
        return p[:, ends] - p[:, starts]

    sx, sxx, sy, sxy, syy = (win(p) for p in (px, pxx, py, pxy, pyy))
    vxx = sxx - sx * sx / n
    vxy = sxy - sx * sy / n
    vyy = syy - sy * sy / n
    with np.errstate(divide="ignore", invalid="ignore"):
        ssr = vyy - np.where(vxx > 0, vxy * vxy / vxx, 0.0)
        ssr = np.where(vxy > 0, ssr, np.inf)  # slope must be positive
    k = np.argmin(ssr, axis=0)
    logk = np.log(grid)
    out = np.exp(logk[k])
    inner = (k > 0) & (k < grid.size - 1)
    idx = np.nonzero(inner)[0]
    if idx.size:
        f0 = ssr[k[idx] - 1, idx]
        f1 = ssr[k[idx], idx]
        f2 = ssr[k[idx] + 1, idx]
        den = f0 - 2.0 * f1 + f2
        ok = np.isfinite(den) & (den > 0)
        shift = np.where(ok, 0.5 * (f0 - f2) / np.where(ok, den, 1.0), 0.0)
        h = logk[1] - logk[0]
        out[idx] = np.exp(logk[k[idx]] + np.clip(shift, -0.5, 0.5) * h)
    return np.asarray(out, dtype=np.float64)


def _line(x: FloatArray, y: FloatArray) -> tuple[float, float]:
    xm, ym = x.mean(), y.mean()
    vxx = float(np.sum((x - xm) ** 2))
    slope = float(np.sum((x - xm) * (y - ym)) / vxx) if vxx > 0 else 0.0
    return slope, float(ym - slope * xm)


def physics_violation(
    t_end: float, kappa: float, radius: float, half_thickness: float | None, cfg: WindowConfig,
    span_fraction: float = 1.0,
) -> float:
    """0 inside the band; otherwise how far outside, in log units.

    span_fraction is the share of the total rise that the window's fitted line
    covers. A window on a flat, saturated tail fits well but carries no slope
    information, so it is outside the band.
    """
    v = 0.0
    if span_fraction < cfg.min_span_fraction:
        v += math.log(cfg.min_span_fraction / max(span_fraction, 1e-6))
    tau_end = math.sqrt(kappa * t_end) / radius
    if tau_end < cfg.min_tau_end:
        v += math.log(cfg.min_tau_end / tau_end)
    if half_thickness is not None:
        depth = 2.0 * math.sqrt(kappa * t_end)
        limit = cfg.probing_depth_fraction * half_thickness
        if depth > limit:
            v += math.log(depth / limit)
    return v


def fit_window(
    times: FloatArray, rise: FloatArray, power: float, sensor: SensorGeometry,
    start: int, end: int, cfg: WindowConfig, half_thickness: float | None = None,
    kappa: float | None = None,
) -> tuple[WindowFit, FloatArray]:
    """Fit one window. Returns the fit and x = D(tau) for all points."""
    table = table_for(sensor)
    if kappa is None:
        kappa = float(
            _best_kappa(times, rise, table, sensor.radius,
                        np.array([start]), np.array([end]), cfg)[0]
        )
    x_all = table(np.sqrt(kappa * times) / sensor.radius)
    x, y = x_all[start:end], rise[start:end]
    slope, intercept = _line(x, y)
    fitted = intercept + slope * x
    res = y - fitted
    se = float(np.sqrt(np.mean(res**2)) / math.sqrt(res.size))
    lam = conductivity_from_slope(power, sensor.radius, slope) if slope > 0 else float("nan")
    checks = run_checks(res, fitted, x, cfg.check_z_limit)
    rise_total = max(total_rise(rise), 1e-12)
    span = slope * float(x[-1] - x[0]) / rise_total
    viol = physics_violation(float(times[end - 1]), kappa, sensor.radius, half_thickness, cfg, span)
    return WindowFit(start, end, kappa, slope, intercept, lam, se, checks, viol), x_all


def rank_windows(fits: list[WindowFit], tie_tolerance: float) -> WindowFit:
    """Fewer failed checks first; then lowest SE with ties; then earlier start, longer window."""
    fewest = min(f.failures for f in fits)
    group = [f for f in fits if f.failures == fewest]
    se_min = min(f.se for f in group)
    tied = [f for f in group if f.se <= se_min * (1.0 + tie_tolerance)]
    return min(tied, key=lambda f: (f.start, -f.length))


def select_window(fits: list[WindowFit], tie_tolerance: float) -> tuple[WindowFit, list[str]]:
    """Apply the physics band, then the ranking. Falls back to the least-violating window."""
    inside = [f for f in fits if f.violation == 0.0]
    if inside:
        return rank_windows(inside, tie_tolerance), []
    least = min(f.violation for f in fits)
    near = [f for f in fits if f.violation <= least + 1e-9]
    return rank_windows(near, tie_tolerance), ["outside_physics_band"]


def analyse_transient(
    times: FloatArray, rise: FloatArray, power: float, sensor: SensorGeometry,
    cfg: WindowConfig, half_thickness: float | None = None,
) -> TransientAnalysis:
    """Scan all candidate windows, choose one, and return the full result."""
    times = np.asarray(times, dtype=np.float64)
    rise = np.asarray(rise, dtype=np.float64)
    starts, ends = candidate_windows(times.size, cfg)
    if starts.size == 0:
        raise ValueError(f"transient too short for analysis ({times.size} points)")
    table = table_for(sensor)
    kappas = _best_kappa(times, rise, table, sensor.radius, starts, ends, cfg)
    fits: list[WindowFit] = []
    for s, e, k in zip(starts, ends, kappas, strict=True):
        fit, _ = fit_window(times, rise, power, sensor, int(s), int(e), cfg, half_thickness, float(k))
        if fit.slope > 0 and math.isfinite(fit.conductivity):
            fits.append(fit)
    if not fits:
        raise ValueError("no window has a positive slope")
    chosen, flags = select_window(fits, cfg.se_tie_tolerance)
    _, x_all = fit_window(times, rise, power, sensor, chosen.start, chosen.end, cfg,
                          half_thickness, chosen.kappa)
    fitted = chosen.intercept + chosen.slope * x_all
    if not chosen.good:
        flags.append("no_window_passed_all_checks")
    edge = (chosen.kappa <= cfg.kappa_grid_min * 1.01) or (chosen.kappa >= cfg.kappa_grid_max * 0.99)
    if edge:
        flags.append("diffusivity_at_search_limit")
    return TransientAnalysis(
        window=chosen, times=times, rise=rise, x=x_all, fitted=fitted,
        residuals=rise - fitted, total_rise=total_rise(rise),
        noise=estimate_noise(rise, cfg.skip_points), windows_scanned=len(fits), flags=flags,
    )
