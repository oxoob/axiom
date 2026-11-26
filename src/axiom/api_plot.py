"""Plot control API: check, start, pause, resume, cancel, manual controls, live events.

With a project whose tools have a capacity, the check and the plot use the reload plan
(`axiom.reload`): the artwork compiled into a plot that visits the special areas. The
special areas are taught here too, from the carriage position the plot manager follows."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from axiom.plotter import InvalidState, ManualCommand, PlotCode, PlotManager, PlotOptions
from axiom.plotter.models import ModelInfo, model_info
from axiom.projects import ProjectStore
from axiom.projects.models import Project, ProjectUpdate, SpecialArea
from axiom.reload import ReloadError, ReloadPlan, needs_reload, plan_reload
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


class AreaRequest(BaseModel):
    project: str = Field(min_length=1, max_length=60)
    area: str = Field(min_length=1, max_length=60)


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


def _store(request: Request) -> ProjectStore:
    return request.app.state.projects


def _origin_problem(manager: PlotManager) -> str | None:
    """A reload plot needs the plot origin at home, where the areas were taught from."""
    origin = manager.origin
    if origin is None:
        return "Go home before a reload plot, so the special areas are where they were taught."
    if abs(origin[0]) > 0.01 or abs(origin[1]) > 0.01:
        return (
            f"The plot would start at {origin[0]:.1f}, {origin[1]:.1f} mm from home (jogging "
            "moves where a plot starts): go home first, so the special areas line up."
        )
    return None


def _origin_warning(manager: PlotManager) -> str | None:
    origin = manager.origin
    if origin is not None and (abs(origin[0]) > 0.01 or abs(origin[1]) > 0.01):
        return (
            f"The plot starts at {origin[0]:.1f}, {origin[1]:.1f} mm from home, where jogging "
            "moved it; go home to start at home."
        )
    return None


def reload_plan(
    request: Request,
    manager: PlotManager,
    machine: ModelInfo,
    svg: str,
    project: str | None,
    options: PlotOptions,
) -> ReloadPlan | None:
    """The reload plan when the project reloads paint; None for an ordinary plot."""
    if project is None:
        return None
    spec = _store(request).get(project)
    if not needs_reload(spec):
        return None
    try:
        plan = plan_reload(svg, spec, options, machine)
    except ReloadError as exc:
        return ReloadPlan(svg=None, problems=[f"The reload plan failed: {exc}"])
    if (problem := _origin_problem(manager)) is not None:
        plan.problems.append(problem)
    return plan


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
    estimate = plan = None
    if result.ok:
        plan = reload_plan(request, manager, machine, body.svg, body.project, options)
        if plan is None and (warning := _origin_warning(manager)) is not None:
            result.warnings.append(warning)
    if result.ok and (plan is None or plan.ok):
        try:
            est = manager.estimate(plan.svg if plan and plan.svg else body.svg, options)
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
        "reload": None if plan is None else plan.to_dict(),
    }


@router.post("/plot")
def start(
    body: PlotRequest, request: Request, manager: Manager, machine: Machine
) -> dict[str, Any]:
    options = plot_options(request, manager, body.project)
    result = check_svg(body.svg, machine)
    if not result.ok:
        raise HTTPException(status_code=422, detail={"check": result.to_dict()})
    plan = reload_plan(request, manager, machine, body.svg, body.project, options)
    if plan is not None and not (plan.ok and plan.svg):
        raise HTTPException(status_code=422, detail={"reload": plan.to_dict()})
    manager.start(
        plan.svg if plan and plan.svg else body.svg,
        name=body.name,
        options=options,
        project=body.project,
        dips=None if plan is None else plan.dips,
    )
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


# --- special areas: teach, go to, dip ----------------------------------------------------


def _area(project: Project, name: str) -> tuple[int, SpecialArea]:
    for index, area in enumerate(project.special_areas):
        if area.name == name:
            return index, area
    raise HTTPException(status_code=404, detail=f'no special area named "{name}"')


@router.post("/plotter/areas/teach")
def teach_area(body: AreaRequest, request: Request, manager: Manager) -> dict[str, Any]:
    """Store the carriage's position as the special area's position."""
    store = _store(request)
    project = store.get(body.project)
    index, area = _area(project, body.area)
    position = manager.position
    if manager.is_plotting:
        raise InvalidState("cannot teach a position while plotting")
    if position is None:
        raise InvalidState("the carriage position is unknown: go home first, then jog to the area")
    areas = list(project.special_areas)
    areas[index] = area.model_copy(
        update={"x_mm": round(position[0], 2), "y_mm": round(position[1], 2)}
    )
    updated = store.update(body.project, ProjectUpdate(special_areas=areas))
    return {"special_areas": [a.model_dump() for a in updated.special_areas]}


@router.post("/plotter/areas/goto")
def goto_area(body: AreaRequest, request: Request, manager: Manager) -> dict[str, Any]:
    """Raise the pen and move the carriage to the special area."""
    _index, area = _area(_store(request).get(body.project), body.area)
    if area.x_mm is None or area.y_mm is None:
        raise InvalidState(f'"{area.name}" has no position yet')
    position = manager.position
    if position is None:
        raise InvalidState("the carriage position is unknown: go home first")
    options = plot_options(request, manager, body.project)
    raised = manager.manual(ManualCommand.RAISE_PEN, None, options)
    if raised is not PlotCode.OK:  # never move with the brush possibly down
        return {"code": int(raised), "message": raised.message, "plotter": manager.snapshot()}
    for command, distance in (
        (ManualCommand.WALK_X, area.x_mm - position[0]),
        (ManualCommand.WALK_Y, area.y_mm - position[1]),
    ):
        if abs(distance) >= 0.01:
            code = manager.manual(command, round(distance, 3), options)
            if code is not PlotCode.OK:
                return {"code": int(code), "message": code.message, "plotter": manager.snapshot()}
    return {"code": 0, "message": "ok", "plotter": manager.snapshot()}


@router.post("/plotter/areas/dip")
def dip_area(body: AreaRequest, request: Request, manager: Manager) -> dict[str, Any]:
    """Lower the pen to the special area's dip depth (to try the depth out)."""
    _index, area = _area(_store(request).get(body.project), body.area)
    options = plot_options(request, manager, body.project)
    if area.dip_depth is not None:
        options = options.with_settings({"pen_pos_down": area.dip_depth})
    code = manager.manual(ManualCommand.LOWER_PEN, None, options)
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
