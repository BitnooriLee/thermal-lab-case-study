"""Every tunable number of the demo, each with a one-line reason.

All values are this demo's own choices, picked from the physics of the
simulated sensor (see demo/README.md, "Settings"). Override per run with
``dataclasses.replace(DEFAULT_SETTINGS, ...)``.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    # --- simulated sensor (also used by the analysis, as a real sensor's datasheet would be) ---
    sensor_radius_m: float = 4.0e-3  # mid-size plane sensor; probing depth reaches ~1 cm in ~1 tau
    sensor_rings: int = 10  # enough rings that D(tau) is within 2% of the uniform-disk limit
    ring_width_m: float = 0.1e-3  # Gaussian ring cross-section; removes the ideal-ring singularity
    sensor_r0_ohm: float = 5.0  # resting resistance of the sensing track at bath temperature
    sensor_beta_per_k: float = 4.5e-3  # temperature coefficient of a nickel-like track
    sample_half_thickness_m: float = 15e-3  # slab faces 15 mm above/below the sensor, held at bath

    # --- driver limits ---
    samples_per_transient: int = 200  # a few hundred points: enough for residual statistics
    min_heating_time_s: float = 0.5  # shortest transient the simulated electronics allow
    max_heating_time_s: float = 1280.0  # longest transient; covers the most insulating preset
    stall_timeout_s: float = 2.0  # wall-clock wait for the next sample before declaring a stall
    timing_tolerance: float = 0.25  # a sample later than 25% of the interval is "late"

    # --- safety ---
    power_ceiling_w: float = 20.0  # hard limit; above the most conductive preset's ~12 W need
    rise_ceiling_k: float = 10.0  # stop heating at once beyond 10 K (5x the target rise)

    # --- Phase 1: settings search ---
    seed_power_w: float = 0.005  # low enough that the most insulating preset stays under the rise ceiling
    seed_time_s: float = 20.0  # middle of the driver's range on a log scale
    target_rise_k: float = 2.0  # large against 1-10 mK noise, small enough to stay linear
    rise_band_low_k: float = 1.2  # below this, noise starts to dominate the D(tau) fit
    rise_band_high_k: float = 3.5  # above this, temperature-dependent properties would matter
    max_power_step: float = 10.0  # one change may scale power by at most 10x
    floor_step: float = 4.0  # below the noise floor, step power up by 4x (ratio would be noise)
    noise_floor_k: float = 0.05  # absolute minimum rise that counts as "measured"
    noise_floor_sigmas: float = 20.0  # ...or 20 noise standard deviations, whichever is larger
    power_failures_before_time: int = 3  # after 3 power-only misses, lengthen time too
    time_lengthen_factor: float = 2.0  # factor used by that retry rule
    retry_wait_base_s: float = 30.0  # cooling wait after the first retry (simulated seconds)
    retry_wait_growth: float = 1.5  # each further retry waits 1.5x longer
    retry_wait_cap_s: float = 600.0  # ...up to 10 minutes
    max_search_iterations: int = 12  # give up after 12 scouts and report why
    target_tau: float = 1.0  # aim the transient at tau_end = 1, where D(tau) still bends
    min_tau_end: float = 0.3  # below this the slope and diffusivity cannot be separated
    probing_depth_fraction: float = 0.9  # probing depth 2*sqrt(kappa*t) <= 0.9 * sample thickness
    overshoot_factor: float = 2.0  # shorten a scout only if it ran > 2x the computed maximum
    max_lengthen_step: float = 4.0  # lengthen a too-short scout by at most 4x per step
    time_accept_ratio: float = 0.8  # a scout within 0.8x of the chosen time is accepted as is
    no_window_shorten: float = 4.0  # no in-band window means the front hit the faces: shorten 4x

    # --- Phase 2: precision series ---
    precision_iterations: int = 5  # five repeats give a usable CV and IQR outlier check
    acquisition_retries: int = 2  # retry an unusable transient twice before dropping it
    stable_cv_percent: float = 1.0  # "stable" when the repeatability CV is below 1%
    iqr_min_iterations: int = 5  # IQR outlier flags need at least five values
    iqr_factor: float = 1.5  # Tukey's fences

    # --- equilibration ---
    equil_poll_s: float = 20.0  # poll the resting resistance every 20 simulated seconds
    equil_tolerance: float = 2.0e-5  # relative deviation from baseline (~4 mK with this beta)
    equil_timeout_s: float = 7200.0  # two simulated hours, then proceed with a warning
    probe_readings: int = 16  # average 16 non-heating readings per poll (noise / 4)

    # --- analysis / window selection ---
    skip_points: int = 3  # the first points are always distorted by the sensor's contact layer
    min_window_points: int = 30  # residual statistics need ~30 points
    min_window_fraction: float = 0.2  # ...and at least 20% of the transient
    window_step: int = 3  # scan starts/ends on a 3-point grid (~2000 windows; see README)
    check_z_limit: float = 3.0  # each residual check fails beyond ~3 standard deviations
    se_tie_tolerance: float = 0.10  # SEs within 10% are tied: an RMS from n~50 points is +-10% noisy
    kappa_grid_min: float = 1e-8  # diffusivity search range, m^2/s (foams .. metals)
    kappa_grid_max: float = 1e-3
    kappa_grid_points: int = 161  # ~7% spacing before parabolic refinement
    min_span_fraction: float = 0.3  # a window must cover >= 30% of the rise (flat tails carry no slope)
    min_rise_for_fit_k: float = 0.01  # a transient below this has "no temperature rise"

    # --- runtime ---
    time_compression: float = 2000.0  # simulated seconds per wall second in live demo runs
    keepalive_s: float = 15.0  # WebSocket ping interval
    sample_event_every: int = 10  # publish live chart points in batches of 10 samples


@dataclass(frozen=True)
class SimulatorDefaults:
    """Defaults for the simulated instrument's non-ideal effects."""

    noise_k: float = 0.002  # 2 mK reading noise: a good bridge with a 5-ohm track
    drift_k_per_s: float = 0.0  # bath drift; off by default, swept in the benchmark
    contact_resistance_k_per_w: float = 0.05  # insulating film: constant offset of P * R
    contact_tau_s: float = 0.005  # film settles in ~ thickness^2 / diffusivity (25 um, 1e-7 m^2/s)
    sensor_heat_capacity_j_per_k: float = 0.0005  # thin foil + film; lag time C / (8 lam a)
    bath_temperature_k: float = 296.15  # only used to report absolute temperatures


DEFAULT_SETTINGS = Settings()
SIM_DEFAULTS = SimulatorDefaults()
