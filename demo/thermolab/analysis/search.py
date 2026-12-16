"""Settings-update rules for Phase 1 (pure functions, no I/O)."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..errors import SafetyError
from ..settings import Settings
from .dfunction import SensorGeometry, table_for


@dataclass(frozen=True)
class PowerProposal:
    power: float
    reason: str  # "in_band" | "ratio" | "ratio_capped" | "below_floor"


def noise_floor(noise_k: float, s: Settings) -> float:
    return max(s.noise_floor_k, s.noise_floor_sigmas * noise_k)


def rise_in_band(rise_k: float, s: Settings) -> bool:
    return s.rise_band_low_k <= rise_k <= s.rise_band_high_k


def propose_power(power_used: float, rise_k: float, noise_k: float, s: Settings) -> PowerProposal:
    """Rise is linear in power at fixed time: P_next = P * target / measured, capped."""
    if rise_in_band(rise_k, s):
        return PowerProposal(power_used, "in_band")
    if rise_k < noise_floor(noise_k, s):
        return PowerProposal(power_used * s.floor_step, "below_floor")
    ratio = s.target_rise_k / rise_k
    capped = min(max(ratio, 1.0 / s.max_power_step), s.max_power_step)
    return PowerProposal(power_used * capped, "ratio" if capped == ratio else "ratio_capped")


def check_power_ceiling(power: float, s: Settings) -> None:
    """Phase 1 hard stop: never clamp a power that has no measured result behind it."""
    if power > s.power_ceiling_w:
        raise SafetyError(
            "power_ceiling",
            f"Search proposed {power:.3g} W, above the {s.power_ceiling_w} W ceiling.",
            "Check the sample and sensor contact; raise the ceiling only if the sample is known "
            "to need it, or use a smaller sample-sensor configuration.",
            proposed_power_w=power,
            suggested_power_w=s.power_ceiling_w,
        )


def clamp_power(power: float, s: Settings) -> tuple[float, bool]:
    """Phase 2 entry clamp (allowed: Phase 1 has a measured result)."""
    if power > s.power_ceiling_w:
        return s.power_ceiling_w, True
    return power, False


def boundary_time_limit(kappa: float, s: Settings) -> float:
    """Longest time whose probing depth 2 sqrt(kappa t) stays inside the sample."""
    depth = s.probing_depth_fraction * s.sample_half_thickness_m
    return (depth / 2.0) ** 2 / kappa


def target_time(kappa: float, s: Settings) -> float:
    """Aim tau_end at target_tau, but stay inside the sample and the driver limits."""
    t = (s.target_tau * s.sensor_radius_m) ** 2 / kappa
    t = min(t, boundary_time_limit(kappa, s))
    return min(max(t, s.min_heating_time_s), s.max_heating_time_s)


def lengthen_time(time_s: float, kappa: float | None, s: Settings) -> float:
    """Retry rule: lengthen by a factor, never past the boundary limit or the driver max.

    Without a diffusivity estimate the boundary time is unknown, so the time is kept.
    """
    if kappa is None:
        return time_s
    limit = min(s.max_heating_time_s, boundary_time_limit(kappa, s))
    return max(time_s, min(time_s * s.time_lengthen_factor, limit))


def shorten_without_window(time_s: float, s: Settings) -> float:
    """No window inside the physics band: the heat front reached the faces; shorten."""
    return max(time_s / s.no_window_shorten, s.min_heating_time_s)


def choose_heating_time(scout_time: float, target: float, s: Settings) -> tuple[float, str]:
    """Asymmetric: shorten only on a clear overshoot; lengthen in capped steps."""
    if scout_time > s.overshoot_factor * target:
        return target, "shorten"
    if scout_time < s.time_accept_ratio * target:
        return min(target, scout_time * s.max_lengthen_step), "lengthen"
    return scout_time, "keep"


def predicted_rise(
    power: float, scout_power: float, intercept: float, slope: float,
    kappa: float, time_s: float, sensor: SensorGeometry,
) -> float:
    """Model rise at (power, time) from a scout fit dT = c0 + c1 D(tau); both scale with power."""
    tau = math.sqrt(kappa * time_s) / sensor.radius
    d = float(table_for(sensor)(tau)[0])
    return (power / scout_power) * (intercept + slope * d)


@dataclass(frozen=True)
class Rescale:
    power: float
    predicted_rise: float
    refused: bool


def rescale_power(
    scout_power: float, intercept: float, slope: float, kappa: float,
    new_time: float, sensor: SensorGeometry, s: Settings,
) -> Rescale:
    """New power for a new time so the predicted rise stays near target."""
    at_scout_power = predicted_rise(scout_power, scout_power, intercept, slope, kappa, new_time, sensor)
    ratio = s.target_rise_k / at_scout_power if at_scout_power > 0 else s.max_power_step
    ratio = min(max(ratio, 1.0 / s.max_power_step), s.max_power_step)
    power = scout_power * ratio
    pred = predicted_rise(power, scout_power, intercept, slope, kappa, new_time, sensor)
    return Rescale(power, pred, refused=pred > s.rise_band_high_k)


def retry_wait(retry_index: int, s: Settings) -> float:
    """Cooling wait before retry number retry_index (1-based), growing to a cap."""
    if retry_index <= 0:
        return 0.0
    return min(s.retry_wait_base_s * s.retry_wait_growth ** (retry_index - 1), s.retry_wait_cap_s)
