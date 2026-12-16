"""Acquisition checks: is a transient usable? (pure)"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray


def acquisition_problem(
    times: NDArray[np.float64],
    rise: NDArray[np.float64],
    heating_time_s: float,
    expected_samples: int,
    stalled: bool,
    timing_tolerance: float,
    min_rise_k: float,
    check_rise: bool = True,
) -> str | None:
    """Return a reason code if the transient is unusable, else None.

    Phase 1 passes check_rise=False: a tiny rise there is information (step power up).
    """
    if stalled:
        return "stalled"
    if times.size != expected_samples:
        return "wrong_point_count"
    dt = heating_time_s / expected_samples
    expected = dt * np.arange(1, expected_samples + 1)
    if np.any(np.abs(times - expected) > timing_tolerance * dt):
        return "late_samples"
    if not check_rise:
        return None
    tail = float(np.mean(rise[-5:]))
    if tail < -min_rise_k:
        return "inverted_rise"
    if tail < min_rise_k:
        return "no_rise"
    return None
