"""Four randomness checks on fit residuals. Each returns a z-like score.

A window passes a check when |z| <= z_limit. Under white noise every score is
approximately standard normal, so one limit fits all four.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]


@dataclass(frozen=True)
class CheckResult:
    name: str
    value: float  # the raw statistic (runs count, DW, rho, r)
    z: float  # standardised score
    passed: bool


def runs_test(residuals: FloatArray) -> tuple[float, float]:
    """Wald-Wolfowitz runs test about the median. Returns (runs, z)."""
    r = residuals - np.median(residuals)
    signs = r[r != 0] > 0
    n = signs.size
    n1 = int(signs.sum())
    n2 = n - n1
    if n1 == 0 or n2 == 0:
        return 1.0, float("inf")
    runs = 1 + int(np.count_nonzero(signs[1:] != signs[:-1]))
    mu = 2.0 * n1 * n2 / n + 1.0
    var = 2.0 * n1 * n2 * (2.0 * n1 * n2 - n) / (n**2 * (n - 1.0))
    return float(runs), float((runs - mu) / np.sqrt(var))


def durbin_watson(residuals: FloatArray) -> tuple[float, float]:
    """Durbin-Watson statistic; under H0 mean ~2, variance ~4/n. Returns (dw, z)."""
    denom = float(np.sum(residuals**2))
    if denom == 0.0:
        return 2.0, 0.0
    dw = float(np.sum(np.diff(residuals) ** 2) / denom)
    return dw, float((dw - 2.0) / (2.0 / np.sqrt(residuals.size)))


def _rank(a: FloatArray) -> FloatArray:
    order = np.argsort(a, kind="mergesort")
    ranks = np.empty(a.size, dtype=np.float64)
    ranks[order] = np.arange(a.size, dtype=np.float64)
    return ranks


def _pearson(a: FloatArray, b: FloatArray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    den = float(np.sqrt(np.sum(a * a) * np.sum(b * b)))
    return 0.0 if den == 0.0 else float(np.sum(a * b) / den)


def heteroscedasticity(residuals: FloatArray, fitted: FloatArray) -> tuple[float, float]:
    """Spearman rank correlation of |residual| with fitted value. Returns (rho, z)."""
    rho = _pearson(_rank(np.abs(residuals)), _rank(fitted))
    return rho, rho * float(np.sqrt(residuals.size - 1))


def curvature(residuals: FloatArray, x: FloatArray) -> tuple[float, float]:
    """Correlation of residuals with (x - mean x)^2.

    The linear correlation with x is exactly zero for least-squares residuals,
    so leftover structure is tested against the centred square of x, which
    picks up curvature. Returns (r, z).
    """
    xc = x - x.mean()
    r = _pearson(residuals, xc * xc)
    return r, r * float(np.sqrt(residuals.size - 1))


def run_checks(
    residuals: FloatArray, fitted: FloatArray, x: FloatArray, z_limit: float
) -> list[CheckResult]:
    results: list[CheckResult] = []
    for name, (value, z) in (
        ("runs", runs_test(residuals)),
        ("durbin_watson", durbin_watson(residuals)),
        ("heteroscedasticity", heteroscedasticity(residuals, fitted)),
        ("curvature", curvature(residuals, x)),
    ):
        results.append(CheckResult(name, value, z, bool(abs(z) <= z_limit)))
    return results
