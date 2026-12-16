"""Sample presets: rounded handbook-type property values (demo choices, see README)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Material:
    key: str
    name: str
    conductivity: float  # W/(m K)
    volumetric_heat_capacity: float  # J/(m^3 K) = density * specific heat

    @property
    def diffusivity(self) -> float:
        return self.conductivity / self.volumetric_heat_capacity


PRESETS: dict[str, Material] = {
    m.key: m
    for m in (
        Material("foam", "Polyurethane foam", 0.035, 30.0 * 1400.0),
        Material("pmma", "Acrylic (PMMA)", 0.19, 1190.0 * 1466.0),
        Material("glass", "Borosilicate glass", 1.14, 2230.0 * 750.0),
        Material("steel", "Stainless steel 304", 16.2, 8000.0 * 500.0),
        Material("brass", "Brass", 110.0, 8530.0 * 380.0),
    )
}
