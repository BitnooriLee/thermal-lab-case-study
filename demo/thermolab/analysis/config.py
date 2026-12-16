"""Build the analysis configuration from the settings module."""

from __future__ import annotations

from ..settings import Settings
from .dfunction import SensorGeometry
from .window import WindowConfig


def window_config(s: Settings) -> WindowConfig:
    return WindowConfig(
        skip_points=s.skip_points,
        min_window_points=s.min_window_points,
        min_window_fraction=s.min_window_fraction,
        window_step=s.window_step,
        check_z_limit=s.check_z_limit,
        se_tie_tolerance=s.se_tie_tolerance,
        kappa_grid_min=s.kappa_grid_min,
        kappa_grid_max=s.kappa_grid_max,
        kappa_grid_points=s.kappa_grid_points,
        min_tau_end=s.min_tau_end,
        probing_depth_fraction=s.probing_depth_fraction,
        min_span_fraction=s.min_span_fraction,
    )


def sensor_geometry(s: Settings) -> SensorGeometry:
    return SensorGeometry(s.sensor_radius_m, s.sensor_rings, s.ring_width_m)
