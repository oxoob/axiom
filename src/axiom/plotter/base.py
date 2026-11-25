"""Plotter backend interface and the data types shared by all backends.

A backend drives one plotter (real or simulated). It is synchronous and does one plot at a
time: `plot()` blocks until the plot ends, while `request_pause()` and `travel_mm()` may be
called from other threads during that plot. Run-state bookkeeping (jobs, resume, progress
across a pause) lives in `axiom.plotter.manager`, not in the backends.

Units: millimetres and seconds throughout.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from axiom.config import PlotterSettings


class PlotCode(enum.IntEnum):
    """How a plot (or manual command) ended; values follow the NextDraw API error codes."""

    OK = 0
    LAYER_PAUSE = 1  # paused by a pause programmed in a layer name (NextDraw Layer Control)
    CONNECT_FAILED = 101
    PAUSE_BUTTON = 102
    PAUSED = 103  # paused by software request
    USB_LOST = 104
    POWER_LOST = 105
    HOMING_FAILED = 106
    UNKNOWN = 999

    @classmethod
    def from_value(cls, value: int) -> PlotCode:
        try:
            return cls(abs(value))
        except ValueError:
            return cls.UNKNOWN

    @property
    def is_pause(self) -> bool:
        """Stopped in a way that can be resumed with the returned SVG."""
        return self in (PlotCode.LAYER_PAUSE, PlotCode.PAUSE_BUTTON, PlotCode.PAUSED)

    @property
    def message(self) -> str:
        return _CODE_MESSAGES[self]


_CODE_MESSAGES = {
    PlotCode.OK: "ok",
    PlotCode.LAYER_PAUSE: "paused by a layer pause",
    PlotCode.CONNECT_FAILED: "failed to connect to the plotter",
    PlotCode.PAUSE_BUTTON: "paused by the pause button",
    PlotCode.PAUSED: "paused",
    PlotCode.USB_LOST: "lost USB connection",
    PlotCode.POWER_LOST: "lost power",
    PlotCode.HOMING_FAILED: "homing failed",
    PlotCode.UNKNOWN: "unknown error",
}


class ManualCommand(enum.StrEnum):
    """Manual machine controls; values are the NextDraw `utility_cmd` names."""

    RAISE_PEN = "raise_pen"
    LOWER_PEN = "lower_pen"
    TOGGLE_PEN = "toggle"
    WALK_HOME = "walk_home"
    ENABLE_MOTORS = "enable_xy"
    DISABLE_MOTORS = "disable_xy"
    WALK_X = "walk_mmx"  # needs distance_mm
    WALK_Y = "walk_mmy"  # needs distance_mm

    @property
    def needs_distance(self) -> bool:
        return self in (ManualCommand.WALK_X, ManualCommand.WALK_Y)


@dataclass(frozen=True)
class PlotOptions:
    """Machine and pen settings for a plot; None leaves the library default."""

    model: int = 9  # NextDraw 1117
    penlift: int = 1
    homing: bool = True
    port: str | None = None
    speed_pendown: int | None = None  # 1-100
    speed_penup: int | None = None  # 1-100
    pen_pos_up: int | None = None  # 0-100
    pen_pos_down: int | None = None  # 0-100
    reordering: int | None = None  # 0-4: NextDraw plot optimization

    # The pen and plot settings a project may set (None there: keep the machine's value).
    PEN_FIELDS = ("speed_pendown", "speed_penup", "pen_pos_up", "pen_pos_down", "reordering")

    def with_settings(self, settings: Mapping[str, Any]) -> PlotOptions:
        """These options with a project's plot settings applied (None values are skipped)."""
        changes = {k: settings[k] for k in self.PEN_FIELDS if settings.get(k) is not None}
        return replace(self, **changes)

    def pen_settings(self) -> dict[str, int]:
        """The pen and plot settings that are set (for display)."""
        return {k: getattr(self, k) for k in self.PEN_FIELDS if getattr(self, k) is not None}

    @classmethod
    def from_settings(cls, settings: PlotterSettings) -> PlotOptions:
        return cls(
            model=settings.model,
            penlift=settings.penlift,
            homing=settings.homing,
            port=settings.port,
        )


@dataclass(frozen=True)
class Estimate:
    time_s: float
    pendown_mm: float
    total_mm: float  # pen-up + pen-down travel
    pen_lifts: int


@dataclass(frozen=True)
class PlotResult:
    code: PlotCode
    output_svg: str | None  # carries resume data when code.is_pause
    elapsed_s: float
    pendown_mm: float
    total_mm: float


class PlotterError(RuntimeError):
    pass


class PlotterBusy(PlotterError):
    """A plot is running; the request needs an idle plotter."""


class PlotterBackend(Protocol):
    name: str

    def estimate(self, svg: str, options: PlotOptions) -> Estimate:
        """Offline estimate; never touches the hardware."""
        ...

    def plot(self, svg: str, options: PlotOptions, *, resume: bool = False) -> PlotResult:
        """Plot (or resume, with an SVG returned by a paused plot). Blocks until it ends."""
        ...

    def request_pause(self) -> None:
        """Ask the running plot to pause. Thread-safe; no effect when idle."""
        ...

    def travel_mm(self) -> float | None:
        """Pen-up + pen-down travel of the running plot so far; None when idle.

        During a resume this counts from 0 and jumps to the pause point once the
        already-plotted part has been skipped (as the NextDraw library does)."""
        ...

    def resume_position_mm(self, svg: str) -> float | None:
        """Pen-down distance at which a paused SVG will resume; None if not paused."""
        ...

    def manual(
        self, command: ManualCommand, options: PlotOptions, distance_mm: float | None = None
    ) -> PlotCode:
        """Run a manual machine control. Raises PlotterBusy while a plot runs."""
        ...
