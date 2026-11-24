"""Plotter model data (name and travel), read from the NextDraw library's model table."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

INCH_MM = 25.4


@dataclass(frozen=True)
class ModelInfo:
    model: int
    name: str
    travel_x_mm: float
    travel_y_mm: float

    def fits(self, width_mm: float, height_mm: float, tolerance_mm: float = 0.5) -> bool:
        """True if the size fits in either orientation (the library auto-rotates)."""
        x, y = self.travel_x_mm + tolerance_mm, self.travel_y_mm + tolerance_mm
        return (width_mm <= x and height_mm <= y) or (width_mm <= y and height_mm <= x)


@cache
def model_info(model: int) -> ModelInfo:
    # Library internal (nextdrawcore), verified with nextdraw-api 1.7.5.
    from nextdrawcore.nextdraw_options.models import plotters

    if not 1 <= model < len(plotters):
        raise ValueError(f"unknown plotter model {model}")
    p = plotters[model]
    name = getattr(p, "model_name", f"model {model}")  # set per instance in the library
    return ModelInfo(model, name, p.travel_x * INCH_MM, p.travel_y * INCH_MM)
