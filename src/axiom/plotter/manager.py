"""Plot manager: one plot job at a time on a backend, run in a worker thread.

States:
    idle ──start──▶ plotting ──pause──▶ pausing ──▶ paused ──resume──▶ plotting
                       │                               │
                       ├──finished──▶ idle             └──cancel──▶ idle
                       └──failed────▶ error ──cancel/start──▶ idle / plotting

Progress is the travelled distance (pen-up + pen-down) against the estimate. Because a
resumed plot's counter restarts at 0 before jumping to the pause point, the manager reports
the maximum travel seen for the job, so progress never goes backwards.

Position: the manager follows where the carriage is, in mm from home, as far as it can know
(None: unknown). Walking home makes it (0, 0); each walk adds to it. The NextDraw library
also moves the plot origin with every walk (a later plot starts where the walk ended), so
the manager follows that origin too: a plot that ends normally returns to it. A paused or
failed plot leaves the carriage somewhere unknown, and turning the motors off lets it be
pushed by hand, so both forget the position (turning them off forgets the origin too).
"""

from __future__ import annotations

import enum
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

from axiom.plotter.base import (
    Estimate,
    ManualCommand,
    PlotCode,
    PlotOptions,
    PlotResult,
    PlotterBackend,
    PlotterError,
)

logger = logging.getLogger(__name__)


_MOVES = (ManualCommand.WALK_HOME, ManualCommand.WALK_X, ManualCommand.WALK_Y)


def _moved(xy: tuple[float, float] | None, dx: float, dy: float) -> tuple[float, float] | None:
    return None if xy is None else (xy[0] + dx, xy[1] + dy)


def _xy(xy: tuple[float, float] | None) -> dict[str, float] | None:
    return None if xy is None else {"x_mm": round(xy[0], 2), "y_mm": round(xy[1], 2)}


class PlotState(enum.StrEnum):
    IDLE = "idle"
    PLOTTING = "plotting"
    PAUSING = "pausing"
    PAUSED = "paused"
    ERROR = "error"


class InvalidState(PlotterError):
    """The request is not possible in the current state."""


@dataclass
class PlotJob:
    id: str
    name: str
    svg: str
    options: PlotOptions
    project: str | None = None  # the project whose plot settings the options carry
    dips: int | None = None  # paint dips of a reload plot (None: an ordinary plot)
    estimate: Estimate | None = None
    runs: int = 0
    plot_time_s: float = 0.0  # time spent plotting in finished runs
    run_started: float | None = None  # monotonic start of the current run
    max_travel_mm: float = 0.0
    resume_svg: str | None = None
    resume_position_mm: float | None = None
    last_result: PlotResult | None = None

    def travel_mm(self, live: float | None) -> float:
        return max(self.max_travel_mm, live or 0.0)

    def to_dict(self, live_travel: float | None) -> dict[str, Any]:
        travel = self.travel_mm(live_travel)
        elapsed = self.plot_time_s
        if self.run_started is not None:
            elapsed += time.monotonic() - self.run_started
        progress = remaining = None
        if self.estimate and self.estimate.total_mm > 0:
            progress = min(1.0, travel / self.estimate.total_mm)
            remaining = max(0.0, self.estimate.time_s * (1.0 - progress))
        return {
            "id": self.id,
            "name": self.name,
            "runs": self.runs,
            "estimate": None
            if self.estimate is None
            else {
                "time_s": round(self.estimate.time_s, 1),
                "total_mm": round(self.estimate.total_mm, 1),
                "pendown_mm": round(self.estimate.pendown_mm, 1),
                "pen_lifts": self.estimate.pen_lifts,
            },
            "travel_mm": round(travel, 1),
            "progress": None if progress is None else round(progress, 4),
            "elapsed_s": round(elapsed, 1),
            "remaining_s": None if remaining is None else round(remaining, 1),
            "resume_position_mm": self.resume_position_mm,
            "project": self.project,
            "settings": self.options.pen_settings(),
            "dips": self.dips,
        }


class PlotManager:
    def __init__(
        self, backend: PlotterBackend, options: PlotOptions, *, sample_interval_s: float = 0.25
    ) -> None:
        self.backend = backend
        self.options = options
        self.sample_interval_s = sample_interval_s
        self._lock = threading.RLock()
        self._state = PlotState.IDLE
        self._job: PlotJob | None = None
        self._last_job: PlotJob | None = None
        self._error: str | None = None
        self._worker: threading.Thread | None = None
        self._position: tuple[float, float] | None = None  # the carriage, mm from home
        self._origin: tuple[float, float] | None = None  # where a plot starts, mm from home

    # --- queries ------------------------------------------------------------------------

    @property
    def state(self) -> PlotState:
        return self._state

    @property
    def is_plotting(self) -> bool:
        return self._state in (PlotState.PLOTTING, PlotState.PAUSING)

    @property
    def position(self) -> tuple[float, float] | None:
        """The carriage's position in mm from home, when it is known."""
        return self._position

    @property
    def origin(self) -> tuple[float, float] | None:
        """Where the next plot starts, in mm from home, when it is known."""
        return self._origin

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            live = self.backend.travel_mm() if self.is_plotting else None
            job = self._job
            if job is not None and live is not None:
                job.max_travel_mm = job.travel_mm(live)
            last = self._last_job
            return {
                "backend": self.backend.name,
                "state": self._state.value,
                "error": self._error,
                "job": None if job is None else job.to_dict(live),
                "last_job": None if last is None else self._summary(last),
                "position": _xy(self._position),
                "origin": _xy(self._origin),
            }

    @staticmethod
    def _summary(job: PlotJob) -> dict[str, Any]:
        result = job.last_result
        return {
            "id": job.id,
            "name": job.name,
            "code": None if result is None else int(result.code),
            "message": None if result is None else result.code.message,
            "plot_time_s": round(job.plot_time_s, 1),
        }

    def estimate(self, svg: str, options: PlotOptions | None = None) -> Estimate:
        return self.backend.estimate(svg, options or self.options)

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the current run to end; True if it ended (for tests and shutdown)."""
        worker = self._worker
        if worker is None:
            return True
        worker.join(timeout)
        return not worker.is_alive()

    # --- commands -----------------------------------------------------------------------

    def start(
        self,
        svg: str,
        name: str = "untitled",
        options: PlotOptions | None = None,
        project: str | None = None,
        dips: int | None = None,
    ) -> PlotJob:
        """Start a plot; `options` (e.g. with project plot settings) default to the machine's."""
        with self._lock:
            if self._state not in (PlotState.IDLE, PlotState.ERROR):
                raise InvalidState(f"cannot start a plot while {self._state.value}")
            job = PlotJob(
                id=uuid.uuid4().hex[:8],
                name=name,
                svg=svg,
                options=options or self.options,
                project=project,
                dips=dips,
            )
            self._job = job
            self._error = None
            self._launch(job, resume=False)
            return job

    def pause(self) -> None:
        with self._lock:
            if self._state is not PlotState.PLOTTING:
                raise InvalidState(f"cannot pause while {self._state.value}")
            self._state = PlotState.PAUSING
            self.backend.request_pause()

    def resume(self) -> None:
        with self._lock:
            if self._state is not PlotState.PAUSED or self._job is None:
                raise InvalidState(f"cannot resume while {self._state.value}")
            self._launch(self._job, resume=True)

    def cancel(self) -> None:
        """Discard a paused or failed job."""
        with self._lock:
            if self._state not in (PlotState.PAUSED, PlotState.ERROR):
                raise InvalidState(f"cannot cancel while {self._state.value}")
            if self._job is not None:
                self._last_job = self._job
            self._job = None
            self._error = None
            self._state = PlotState.IDLE

    def manual(
        self,
        command: ManualCommand,
        distance_mm: float | None = None,
        options: PlotOptions | None = None,
    ) -> PlotCode:
        with self._lock:
            if self.is_plotting:
                raise InvalidState(f"cannot run {command.value} while {self._state.value}")
        code = self.backend.manual(command, options or self.options, distance_mm)
        with self._lock:
            self._track(command, distance_mm, code)
        return code

    def _track(self, command: ManualCommand, distance_mm: float | None, code: PlotCode) -> None:
        """Follow the carriage and the plot origin through a manual command."""
        if code is not PlotCode.OK:
            if command in _MOVES:
                self._position = None  # it may have moved part of the way
            return
        match command:
            case ManualCommand.WALK_HOME:
                self._position = self._origin = (0.0, 0.0)
            case ManualCommand.WALK_X | ManualCommand.WALK_Y:
                d = distance_mm or 0.0
                dx, dy = (d, 0.0) if command is ManualCommand.WALK_X else (0.0, d)
                self._position = _moved(self._position, dx, dy)
                self._origin = _moved(self._origin, dx, dy)
            case ManualCommand.DISABLE_MOTORS:
                self._position = self._origin = None

    # --- worker -------------------------------------------------------------------------

    def _launch(self, job: PlotJob, *, resume: bool) -> None:
        self._state = PlotState.PLOTTING
        self._position = None  # moving
        job.runs += 1
        job.run_started = time.monotonic()
        self._worker = threading.Thread(
            target=self._run, args=(job, resume), name=f"plot-{job.id}", daemon=True
        )
        self._worker.start()

    def _run(self, job: PlotJob, resume: bool) -> None:
        done = threading.Event()
        sampler = threading.Thread(target=self._sample, args=(job, done), daemon=True)
        sampler.start()
        result: PlotResult | None = None
        error: str | None = None
        try:
            if job.estimate is None:
                job.estimate = self.backend.estimate(job.svg, job.options)
            svg = job.resume_svg if resume and job.resume_svg else job.svg
            result = self.backend.plot(svg, job.options, resume=resume)
        except Exception as exc:
            logger.exception("plot %s failed", job.id)
            error = f"{type(exc).__name__}: {exc}"
        finally:
            done.set()
            sampler.join()
        self._finish(job, result, error)

    def _sample(self, job: PlotJob, done: threading.Event) -> None:
        while not done.wait(self.sample_interval_s):
            live = self.backend.travel_mm()
            with self._lock:
                job.max_travel_mm = job.travel_mm(live)
                pausing = self._state is PlotState.PAUSING
            if pausing:
                # Repeat the request: one sent before the backend started plotting
                # (e.g. while estimating) would otherwise be lost.
                self.backend.request_pause()

    def _finish(self, job: PlotJob, result: PlotResult | None, error: str | None) -> None:
        resume_position = None
        if result is not None and result.code.is_pause and result.output_svg:
            try:
                resume_position = self.backend.resume_position_mm(result.output_svg)
            except Exception:
                logger.exception("could not read resume position")
        with self._lock:
            # A plot that ends normally returns to its origin; otherwise it stops anywhere.
            ok = result is not None and result.code is PlotCode.OK
            self._position = self._origin if ok else None
            if job.run_started is not None:
                job.plot_time_s += time.monotonic() - job.run_started
            job.run_started = None
            job.last_result = result
            if result is None:
                self._state, self._error = PlotState.ERROR, error
            elif result.code is PlotCode.OK:
                if job.estimate is not None:
                    job.max_travel_mm = job.estimate.total_mm
                self._last_job, self._job = job, None
                self._state = PlotState.IDLE
            elif result.code.is_pause and result.output_svg:
                job.resume_svg = result.output_svg
                job.resume_position_mm = resume_position
                self._state = PlotState.PAUSED
            else:
                self._state, self._error = PlotState.ERROR, result.code.message
        logger.info("plot %s: %s", job.id, self._state.value)
