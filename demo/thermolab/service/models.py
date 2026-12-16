"""Request models for the API."""

from __future__ import annotations

from dataclasses import fields

from pydantic import BaseModel, Field, field_validator

from ..presets import PRESETS
from ..settings import Settings
from ..simulator import FAULT_KINDS

_SETTING_NAMES = {f.name for f in fields(Settings)}


class FaultSpec(BaseModel):
    probability: dict[str, float] = Field(default_factory=dict)
    on_acquisitions: dict[str, list[int]] = Field(default_factory=dict)

    @field_validator("probability", "on_acquisitions")
    @classmethod
    def _known(cls, v: dict[str, object]) -> dict[str, object]:
        bad = set(v) - set(FAULT_KINDS)
        if bad:
            raise ValueError(f"unknown fault kinds {sorted(bad)}; known: {list(FAULT_KINDS)}")
        return v


class StartRequest(BaseModel):
    preset: str = "pmma"
    conductivity: float | None = Field(None, gt=0, description="custom sample, W/(m K)")
    volumetric_heat_capacity: float | None = Field(None, gt=0, description="custom sample, J/(m^3 K)")
    noise_k: float | None = Field(None, ge=0)
    drift_k_per_s: float | None = None
    seed: int = 0
    precision_iterations: int | None = Field(None, ge=1, le=20)
    equilibrate: bool = True
    fixed_wait_s: float = Field(0.0, ge=0)
    time_compression: float | None = Field(None, ge=0, description="0 = as fast as possible")
    faults: FaultSpec = Field(default_factory=FaultSpec)
    settings_overrides: dict[str, float] = Field(default_factory=dict)

    @field_validator("preset")
    @classmethod
    def _preset(cls, v: str) -> str:
        if v not in PRESETS:
            raise ValueError(f"unknown preset {v!r}; known: {sorted(PRESETS)}")
        return v

    @field_validator("settings_overrides")
    @classmethod
    def _settings(cls, v: dict[str, float]) -> dict[str, float]:
        bad = set(v) - _SETTING_NAMES
        if bad:
            raise ValueError(f"unknown settings {sorted(bad)}")
        return v
