"""Backend for Bantam Tools NextDraw plotters, using the `nextdraw` Python library.

Library-internal access (live progress via `plot_status.stats`) is confined to
`_live_travel_mm`; it was verified with nextdraw-api 1.7.5.
"""

from __future__ import annotations

import logging
import re
import threading
import time

from nextdraw import NextDraw

from axiom.plotter.base import (
    Estimate,
    ManualCommand,
    PlotCode,
    PlotOptions,
    PlotResult,
    PlotterBusy,
    PlotterError,
)

logger = logging.getLogger(__name__)

INCH_MM = 25.4


def _message(text: str) -> None:
    text = text.strip()
    if text:
        logger.info("nextdraw: %s", text)


def _new_nextdraw() -> NextDraw:
    return NextDraw(user_message_fun=_message)


def _apply(nd: NextDraw, options: PlotOptions) -> None:
    """Apply options; call after plot_setup() / interactive()."""
    nd.options.model = options.model
    nd.options.penlift = options.penlift
    nd.options.homing = options.homing
    if options.port is not None:
        nd.options.port = options.port
    for name in PlotOptions.PEN_FIELDS:
        value = getattr(options, name)
        if value is not None:
            setattr(nd.options, name, value)


# A layer pause ("!" before the layer name) for a tool change.
_LAYER_PAUSE_RE = re.compile(r"""(inkscape:label\s*=\s*["'])\s*!""")


def without_layer_pauses(svg: str) -> str:
    """The SVG without its layer pauses: the library's offline estimate stops at the first
    one, so it would count only the layers before the first tool change."""
    return _LAYER_PAUSE_RE.sub(r"\1", svg)


def _live_travel_mm(nd: NextDraw) -> float | None:
    try:
        stats = nd.plot_status.stats
        return INCH_MM * (stats.up_travel_inch + stats.down_travel_inch)
    except AttributeError:  # library internals changed
        return None


class NextDrawBackend:
    name = "nextdraw"

    def __init__(self) -> None:
        self._lock = threading.Lock()  # held for the duration of any hardware operation
        self._active: NextDraw | None = None

    # --- offline ------------------------------------------------------------------------

    def estimate(self, svg: str, options: PlotOptions) -> Estimate:
        nd = _new_nextdraw()
        nd.plot_setup(without_layer_pauses(svg))
        _apply(nd, options)
        nd.options.preview = True
        nd.options.rendering = False
        nd.plot_run()
        return Estimate(
            time_s=nd.time_estimate,
            pendown_mm=1000 * nd.distance_pendown,
            total_mm=1000 * nd.distance_total,
            pen_lifts=nd.pen_lifts,
        )

    def resume_position_mm(self, svg: str) -> float | None:
        nd = _new_nextdraw()
        nd.plot_setup(svg)
        nd.options.mode = "utility"
        nd.options.utility_cmd = "res_read"
        nd.plot_run()
        position = getattr(nd, "res_dist", None)
        return position if position else None

    # --- hardware -----------------------------------------------------------------------

    def plot(self, svg: str, options: PlotOptions, *, resume: bool = False) -> PlotResult:
        if not self._lock.acquire(blocking=False):
            raise PlotterBusy("a plot or command is already running")
        try:
            nd = _new_nextdraw()
            nd.plot_setup(svg)
            _apply(nd, options)
            if resume:
                nd.options.mode = "res_plot"
            self._active = nd
            started = time.monotonic()
            output = nd.plot_run(True)
            return PlotResult(
                code=PlotCode.from_value(nd.errors.code),
                output_svg=output,
                elapsed_s=time.monotonic() - started,
                pendown_mm=1000 * nd.distance_pendown,
                total_mm=1000 * nd.distance_total,
            )
        finally:
            self._active = None
            self._lock.release()

    def request_pause(self) -> None:
        nd = self._active
        if nd is not None and nd.software_initiated_pause_event is not None:
            nd.transmit_pause_request()

    def travel_mm(self) -> float | None:
        nd = self._active
        return None if nd is None else _live_travel_mm(nd)

    def manual(
        self, command: ManualCommand, options: PlotOptions, distance_mm: float | None = None
    ) -> PlotCode:
        if command.needs_distance and distance_mm is None:
            raise PlotterError(f"{command.value} needs a distance")
        if not self._lock.acquire(blocking=False):
            raise PlotterBusy("a plot or command is already running")
        try:
            nd = _new_nextdraw()
            nd.plot_setup()
            _apply(nd, options)
            nd.options.mode = "utility"
            nd.options.utility_cmd = command.value
            if distance_mm is not None:
                nd.options.dist = distance_mm
            nd.plot_run()
            return PlotCode.from_value(nd.errors.code)
        finally:
            self._lock.release()
