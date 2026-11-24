"""Simulated plotter: same interface and timing behaviour as a real plotter, no hardware.

Used for tests, for development on a machine without the plotter, and for demos.

- Estimates come from an estimator function; the default uses the NextDraw library's
  offline plot preview, so simulated plots take as long as real ones (divided by `speed`).
- A plot advances travel linearly over the estimated time and can be paused; the returned
  SVG carries the pause position in a `data-axiom-sim-resume` attribute on the root
  element, and resuming continues from there.
- Like the NextDraw library, the travel counter of a resumed plot starts at 0 and jumps to
  the pause point after `resume_skip_s`.
- Manual commands update a simple machine state (pen, motors, position) and are logged.
- `fail_with` makes the next plot end with that code (e.g. CONNECT_FAILED).
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from axiom.plotter.base import (
    Estimate,
    ManualCommand,
    PlotCode,
    PlotOptions,
    PlotResult,
    PlotterBusy,
    PlotterError,
)

Estimator = Callable[[str, PlotOptions], Estimate]

RESUME_ATTR = "data-axiom-sim-resume"
_RESUME_RE = re.compile(rf'\s{RESUME_ATTR}="([0-9.]+),([0-9.]+)"')
_SVG_OPEN_RE = re.compile(r"<svg\b")


def _nextdraw_estimate(svg: str, options: PlotOptions) -> Estimate:
    from axiom.plotter.nextdraw_backend import NextDrawBackend

    return NextDrawBackend().estimate(svg, options)


def _strip_resume(svg: str) -> str:
    return _RESUME_RE.sub("", svg)


def _with_resume(svg: str, travel_mm: float, pendown_mm: float) -> str:
    svg = _strip_resume(svg)
    return _SVG_OPEN_RE.sub(f'<svg {RESUME_ATTR}="{travel_mm:.3f},{pendown_mm:.3f}"', svg, count=1)


def _read_resume(svg: str) -> tuple[float, float] | None:
    match = _RESUME_RE.search(svg)
    return (float(match.group(1)), float(match.group(2))) if match else None


@dataclass
class MachineState:
    pen_up: bool = True
    motors_enabled: bool = False
    x_mm: float = 0.0
    y_mm: float = 0.0
    log: list[str] = field(default_factory=list)


class SimulatedBackend:
    name = "simulated"

    def __init__(
        self,
        *,
        speed: float = 1.0,
        estimator: Estimator | None = None,
        tick_s: float = 0.02,
        resume_skip_s: float = 0.2,
    ) -> None:
        if speed <= 0:
            raise ValueError("speed must be positive")
        self.speed = speed
        self.estimator = estimator or _nextdraw_estimate
        self.tick_s = tick_s
        self.resume_skip_s = resume_skip_s
        self.machine = MachineState()
        self.fail_with: PlotCode | None = None
        self.plots: list[tuple[str, bool]] = []  # (svg without resume data, resume) per plot
        self._lock = threading.Lock()
        self._pause = threading.Event()
        self._travel: float | None = None

    def estimate(self, svg: str, options: PlotOptions) -> Estimate:
        return self.estimator(_strip_resume(svg), options)

    def resume_position_mm(self, svg: str) -> float | None:
        stored = _read_resume(svg)
        return stored[1] if stored else None

    def request_pause(self) -> None:
        if self._travel is not None:
            self._pause.set()

    def travel_mm(self) -> float | None:
        return self._travel

    def plot(self, svg: str, options: PlotOptions, *, resume: bool = False) -> PlotResult:
        if not self._lock.acquire(blocking=False):
            raise PlotterBusy("a plot or command is already running")
        try:
            return self._run(svg, options, resume)
        finally:
            self._travel = None
            self._pause.clear()
            self._lock.release()

    def _run(self, svg: str, options: PlotOptions, resume: bool) -> PlotResult:
        clean = _strip_resume(svg)
        self.plots.append((clean, resume))
        started = time.monotonic()
        if self.fail_with is not None:
            code, self.fail_with = self.fail_with, None
            return PlotResult(code, None, 0.0, 0.0, 0.0)

        est = self.estimator(clean, options)
        duration = est.time_s / self.speed
        start_travel = start_pendown = 0.0
        if resume:
            stored = _read_resume(svg)
            if stored is None:
                raise PlotterError("no resume data in SVG")
            start_travel, start_pendown = stored

        self.machine.motors_enabled = True
        self._travel = 0.0
        fraction_done = start_travel / est.total_mm if est.total_mm else 1.0
        jumped = not resume
        while True:
            elapsed = time.monotonic() - started
            if not jumped and elapsed >= self.resume_skip_s:
                jumped = True
            run_time = max(0.0, elapsed - (0.0 if not resume else self.resume_skip_s))
            fraction = min(1.0, fraction_done + (run_time / duration if duration else 1.0))
            if jumped:
                self._travel = fraction * est.total_mm
            if self._pause.is_set() and jumped:
                travel = fraction * est.total_mm
                pendown = fraction * est.pendown_mm
                self.machine.pen_up = True
                return PlotResult(
                    PlotCode.PAUSED,
                    _with_resume(clean, travel, pendown),
                    elapsed,
                    pendown - start_pendown,
                    travel - start_travel,
                )
            if fraction >= 1.0:
                self.machine.pen_up = True
                self.machine.x_mm = self.machine.y_mm = 0.0
                return PlotResult(
                    PlotCode.OK,
                    clean,
                    elapsed,
                    est.pendown_mm - start_pendown,
                    est.total_mm - start_travel,
                )
            time.sleep(self.tick_s)

    def manual(
        self, command: ManualCommand, options: PlotOptions, distance_mm: float | None = None
    ) -> PlotCode:
        if command.needs_distance and distance_mm is None:
            raise PlotterError(f"{command.value} needs a distance")
        if not self._lock.acquire(blocking=False):
            raise PlotterBusy("a plot or command is already running")
        try:
            m = self.machine
            match command:
                case ManualCommand.RAISE_PEN:
                    m.pen_up = True
                case ManualCommand.LOWER_PEN:
                    m.pen_up = False
                case ManualCommand.TOGGLE_PEN:
                    m.pen_up = not m.pen_up
                case ManualCommand.WALK_HOME:
                    m.x_mm = m.y_mm = 0.0
                    m.motors_enabled = True
                case ManualCommand.ENABLE_MOTORS:
                    m.motors_enabled = True
                case ManualCommand.DISABLE_MOTORS:
                    m.motors_enabled = False
                case ManualCommand.WALK_X:
                    m.x_mm += distance_mm or 0.0
                    m.motors_enabled = True
                case ManualCommand.WALK_Y:
                    m.y_mm += distance_mm or 0.0
                    m.motors_enabled = True
            m.log.append(command.value if distance_mm is None else f"{command.value} {distance_mm}")
            return PlotCode.OK
        finally:
            self._lock.release()
