"""Dimensionless time function D(tau) of a plane sensor made of concentric rings.

Source: S. E. Gustafsson, Rev. Sci. Instrum. 62(3), 797-804 (1991),
https://doi.org/10.1063/1.1142087. For a sensor of ``m`` equally spaced rings
(outer radius ``a``) carrying a uniform areal power density, the mean
temperature rise of the sensor in an infinite medium is

    dT(t) = P / (pi**1.5 * a * lam) * D(tau),   tau = sqrt(kappa * t) / a

    D(tau) = [m(m+1)]**-2 * Int_0^tau dsigma / sigma**2 *
             sum_l l sum_k k exp(-(l**2 + k**2) / (4 sigma**2 m**2))
                              * I0(l k / (2 sigma**2 m**2))

Two demo additions, both documented in demo/README.md:

* Ring width. Ideal zero-width rings make the self term diverge
  logarithmically as sigma -> 0. Each ring is given a Gaussian cross-section
  of standard deviation ``ring_width``; this is the same as replacing
  sigma**2 by sigma**2 + eps**2 in the kernel, eps**2 = ring_width**2 / (2 a**2).
  At tau >> eps the change is a constant offset in D, which the linear fit's
  intercept absorbs.
* Finite sample. The sample is a slab whose faces are held at bath temperature
  at a distance ``half_thickness`` above and below the sensor. The method of
  images gives an alternating sum of Gaussians (a Jacobi theta function).

This module is pure NumPy/SciPy: no I/O, no global state except a cache.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from numpy.typing import NDArray
from scipy.special import i0e

FloatArray = NDArray[np.float64]

PI_15 = float(np.pi**1.5)


@dataclass(frozen=True)
class SensorGeometry:
    """Plane sensor geometry. All lengths in metres."""

    radius: float
    rings: int
    ring_width: float


def _theta4(x: FloatArray) -> FloatArray:
    """sum_{n in Z} (-1)**n exp(-n**2 x), stable for all x > 0."""
    out = np.empty_like(x)
    big = x >= 1.0
    n = np.arange(1, 8)[:, None]
    xb = x[big][None, :]
    out[big] = 1.0 + 2.0 * np.sum((-1.0) ** n * np.exp(-(n**2) * xb), axis=0)
    xs = x[~big][None, :]
    k = np.arange(0, 8)[:, None]
    out[~big] = np.sqrt(np.pi / xs[0]) * 2.0 * np.sum(
        np.exp(-(np.pi**2) * (k + 0.5) ** 2 / xs), axis=0
    )
    return out


def _ring_sum(sig: FloatArray, rings: int) -> FloatArray:
    """sum_l l sum_k k exp(-(l^2+k^2)/(4 s^2 m^2)) I0(lk/(2 s^2 m^2)), scaled form."""
    m = rings
    idx = np.arange(1, m + 1, dtype=float)
    lk = np.outer(idx, idx).ravel()
    diff2 = (np.subtract.outer(idx, idx) ** 2).ravel()
    s2m2 = (sig**2 * m**2)[:, None]
    # exp(-(l^2+k^2)/(4 s^2 m^2)) I0(z) = exp(-(l-k)^2/(4 s^2 m^2)) * i0e(z), z = lk/(2 s^2 m^2)
    terms = lk[None, :] * np.exp(-diff2[None, :] / (4.0 * s2m2)) * i0e(lk[None, :] / (2.0 * s2m2))
    return np.asarray(terms.sum(axis=1), dtype=np.float64)


@dataclass(frozen=True)
class DTable:
    """Tabulated D(tau) for one sensor geometry and one sample thickness."""

    log_tau: FloatArray
    values: FloatArray

    def __call__(self, tau: FloatArray | float) -> FloatArray:
        t = np.atleast_1d(np.asarray(tau, dtype=float))
        out = np.zeros_like(t)
        pos = t > 0
        out[pos] = np.interp(np.log(t[pos]), self.log_tau, self.values)
        return out


@lru_cache(maxsize=32)
def d_table(
    radius: float,
    rings: int,
    ring_width: float,
    half_thickness: float | None = None,
    tau_min: float = 1e-4,
    tau_max: float = 1e3,
    points: int = 4000,
) -> DTable:
    """Build D(tau) on a log grid. ``half_thickness=None`` means infinite medium."""
    log_tau = np.linspace(np.log(tau_min), np.log(tau_max), points)
    sig = np.exp(log_tau)
    eps2 = ring_width**2 / (2.0 * radius**2)
    sig_eff = np.sqrt(sig**2 + eps2)
    integrand = sig / sig_eff**3 * _ring_sum(sig_eff, rings)
    if half_thickness is not None:
        x = (half_thickness / (radius * sig_eff)) ** 2
        integrand = integrand * _theta4(x)
    integrand /= (rings * (rings + 1)) ** 2
    # integrate f dsigma = f * sigma d(ln sigma); the part below tau_min is ~sigma^2, negligible
    g = integrand * sig
    steps = 0.5 * (g[1:] + g[:-1]) * np.diff(log_tau)
    values = np.concatenate([[0.0], np.cumsum(steps)])
    return DTable(log_tau=log_tau, values=values)


def table_for(geometry: SensorGeometry, half_thickness: float | None = None) -> DTable:
    return d_table(geometry.radius, geometry.rings, geometry.ring_width, half_thickness)


def rise_scale(power: float, radius: float, conductivity: float) -> float:
    """Prefactor P / (pi^1.5 a lam) in kelvin."""
    return power / (PI_15 * radius * conductivity)


def conductivity_from_slope(power: float, radius: float, slope: float) -> float:
    """Invert dT = c0 + slope * D: lam = P / (pi^1.5 a slope)."""
    return power / (PI_15 * radius * slope)


def tau_of(times: FloatArray, diffusivity: float, radius: float) -> FloatArray:
    return np.sqrt(np.clip(times, 0.0, None) * diffusivity) / radius
