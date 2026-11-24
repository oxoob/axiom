"""Plotter abstraction: backends (real NextDraw or simulated) and the plot manager."""

from __future__ import annotations

from typing import TYPE_CHECKING

from axiom.plotter.base import (
    Estimate,
    ManualCommand,
    PlotCode,
    PlotOptions,
    PlotResult,
    PlotterBackend,
    PlotterBusy,
    PlotterError,
)
from axiom.plotter.manager import InvalidState, PlotJob, PlotManager, PlotState

if TYPE_CHECKING:
    from axiom.config import PlotterSettings

__all__ = [
    "Estimate",
    "InvalidState",
    "ManualCommand",
    "PlotCode",
    "PlotJob",
    "PlotManager",
    "PlotOptions",
    "PlotResult",
    "PlotState",
    "PlotterBackend",
    "PlotterBusy",
    "PlotterError",
    "create_backend",
]


def create_backend(settings: PlotterSettings) -> PlotterBackend:
    if settings.backend == "simulated":
        from axiom.plotter.simulated import SimulatedBackend

        return SimulatedBackend(speed=settings.simulation_speed)
    from axiom.plotter.nextdraw_backend import NextDrawBackend

    return NextDrawBackend()
