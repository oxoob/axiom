"""Plot control API: check, start, pause, resume, cancel, manual controls, live events."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from axiom.plotter import ManualCommand, PlotManager, PlotOptions
from axiom.plotter.models import ModelInfo, model_info
from axiom.projects import ProjectStore
from axiom.svg_check import check_svg

logger = logging.getLogger(__name__)

MAX_SVG_CHARS = 20_000_000
KEEPALIVE_S = 15.0

router = APIRouter(prefix="/api")


def get_manager(request: Request) -> PlotManager:
    return request.app.state.plotter


def get_machine(request: Request) -> ModelInfo:
    return model_info(request.app.state.settings.plotter.model)


Manager = Annotated[PlotManager, Depends(get_manager)]
Machine = Annotated[ModelInfo, Depends(get_machine)]


# A project slug: its plot settings (pen heights, speeds, reordering) apply.
ProjectSlug = Annotated[str | None, Field(default=None, max_length=60)]


class PlotRequest(BaseModel):
    svg: str = Field(min_length=1, max_length=MAX_SVG_CHARS)
    name: str = Field(default="untitled", min_length=1, max_length=200)
    project: ProjectSlug = None


class ManualRequest(BaseModel):
    command: ManualCommand
    distance_mm: float | None = Field(default=None, ge=-500, le=500)
    project: ProjectSlug = None


def plot_options(request: Request, manager: PlotManager, project: str | None) -> PlotOptions:
    """The machine's options, with the project's plot settings when a project is given."""
    if project is None:
        return manager.options
    store: ProjectStore = request.app.state.projects
    return manager.options.with_settings(store.plot_settings(project).model_dump())


def machine_dict(machine: ModelInfo) -> dict[str, Any]:
    return {
        "model": machine.model,
        "name": machine.name,
        "travel_x_mm": round(machine.travel_x_mm, 1),
        "travel_y_mm": round(machine.travel_y_mm, 1),
    }


@router.get("/machine")
def machine(machine: Machine) -> dict[str, Any]:
    return machine_dict(machine)


@router.post("/plot/check")
def check(
    body: PlotRequest, request: Request, manager: Manager, machine: Machine
) -> dict[str, Any]:
    """Validate an SVG and estimate the plot (with the project's settings), without plotting."""
    options = plot_options(request, manager, body.project)
    result = check_svg(body.svg, machine)
    estimate = None
    if result.ok:
        try:
            est = manager.estimate(body.svg, options)
            estimate = {
                "time_s": round(est.time_s, 1),
                "total_mm": round(est.total_mm, 1),
                "pendown_mm": round(est.pendown_mm, 1),
                "pen_lifts": est.pen_lifts,
            }
        except Exception as exc:
            logger.exception("estimate failed")
            result.errors.append(f"the plot preview failed: {exc}")
    return {
        "check": result.to_dict(),
        "estimate": estimate,
        "machine": machine_dict(machine),
        "settings": options.pen_settings(),
    }


@router.post("/plot")
def start(
    body: PlotRequest, request: Request, manager: Manager, machine: Machine
) -> dict[str, Any]:
    options = plot_options(request, manager, body.project)
    result = check_svg(body.svg, machine)
    if not result.ok:
        raise HTTPException(status_code=422, detail={"check": result.to_dict()})
    manager.start(body.svg, name=body.name, options=options, project=body.project)
    return manager.snapshot()


@router.post("/plot/pause")
def pause(manager: Manager) -> dict[str, Any]:
    manager.pause()
    return manager.snapshot()


@router.post("/plot/resume")
def resume(manager: Manager) -> dict[str, Any]:
    manager.resume()
    return manager.snapshot()


@router.post("/plot/cancel")
def cancel(manager: Manager) -> dict[str, Any]:
    manager.cancel()
    return manager.snapshot()


@router.get("/plotter")
def plotter_state(manager: Manager) -> dict[str, Any]:
    return manager.snapshot()


@router.post("/plotter/manual")
def manual(body: ManualRequest, request: Request, manager: Manager) -> dict[str, Any]:
    """Manual control; with a project, pen up/down use its pen heights."""
    options = plot_options(request, manager, body.project)
    code = manager.manual(body.command, body.distance_mm, options)
    return {"code": int(code), "message": code.message, "plotter": manager.snapshot()}


async def snapshot_events(
    manager: PlotManager,
    is_disconnected: Callable[[], Awaitable[bool]],
    *,
    interval_s: float = 0.5,
    idle_interval_s: float = 1.0,
    keepalive_s: float = KEEPALIVE_S,
) -> AsyncIterator[str]:
    """Server-sent events: the manager snapshot whenever it changes, plus keepalives."""
    last: str | None = None
    quiet = 0.0
    while not await is_disconnected():
        data = json.dumps(manager.snapshot(), separators=(",", ":"))
        if data != last:
            last, quiet = data, 0.0
            yield f"data: {data}\n\n"
        elif quiet >= keepalive_s:
            quiet = 0.0
            yield ": keepalive\n\n"
        wait = interval_s if manager.is_plotting else idle_interval_s
        quiet += wait
        await asyncio.sleep(wait)


@router.get("/plotter/events")
async def events(request: Request, manager: Manager) -> StreamingResponse:
    return StreamingResponse(
        snapshot_events(manager, request.is_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
