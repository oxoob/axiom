"""Projects API: projects, plot settings, conversation, iterations, the final artwork,
export and import (`axiom.projects.exchange`), and the archive."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from axiom.config import Settings
from axiom.plotter import PlotManager
from axiom.plotter.models import ModelInfo, model_info
from axiom.preview import (
    LONG_SIDE_PX,
    PreviewError,
    ensure_preview,
    ensure_thumbnail,
    scaled_png,
)
from axiom.projects import (
    PageSize,
    PlotSettings,
    ProjectCreate,
    ProjectStore,
    ProjectUpdate,
)
from axiom.projects.exchange import MAX_UNPACKED, ProjectImports, export_project
from axiom.svg_check import check_svg

logger = logging.getLogger(__name__)

MAX_TEXT = 20_000_000

# Stored SVGs may be LLM-generated: when opened directly they must not run scripts.
SVG_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
    "X-Content-Type-Options": "nosniff",
}

router = APIRouter(prefix="/api/projects")
imports_router = APIRouter(prefix="/api/imports")


def get_store(request: Request) -> ProjectStore:
    return request.app.state.projects


def get_machine(request: Request) -> ModelInfo:
    return model_info(request.app.state.settings.plotter.model)


def get_manager(request: Request) -> PlotManager:
    return request.app.state.plotter


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_imports(request: Request) -> ProjectImports:
    return request.app.state.imports


def archive_after(settings: Settings) -> timedelta:
    return timedelta(days=settings.projects.archive_after_days)


Store = Annotated[ProjectStore, Depends(get_store)]
AppSettings = Annotated[Settings, Depends(get_settings)]
Imports = Annotated[ProjectImports, Depends(get_imports)]
Machine = Annotated[ModelInfo, Depends(get_machine)]
Manager = Annotated[PlotManager, Depends(get_manager)]


class MessageCreate(BaseModel):
    role: Literal["artist", "robot", "system"]
    text: str = Field(min_length=1, max_length=200_000)
    iteration: int | None = Field(default=None, ge=1)


class IterationCreate(BaseModel):
    generator: str = Field(max_length=MAX_TEXT)
    svg: str | None = Field(default=None, max_length=MAX_TEXT)
    error: str | None = Field(default=None, max_length=100_000)
    # "latest" = based on the newest iteration; null = a fresh start; or an iteration number.
    parent: int | Literal["latest"] | None = "latest"
    summary: str = Field(default="", max_length=2_000)
    message: int | None = Field(default=None, ge=1)


class FinalizeRequest(BaseModel):
    iteration: int = Field(ge=1)


def _check_size(size: PageSize | None, machine: ModelInfo) -> None:
    if size is not None and not machine.fits(size.width_mm, size.height_mm):
        raise HTTPException(
            status_code=422,
            detail=(
                f"page {size.width_mm:.0f} × {size.height_mm:.0f} mm does not fit the "
                f"{machine.name} travel of {machine.travel_x_mm:.0f} × "
                f"{machine.travel_y_mm:.0f} mm"
            ),
        )


# Previews change when a project's tools or surface change: browsers revalidate (ETag).
PreviewWidth = Annotated[int | None, Query(ge=32, le=LONG_SIDE_PX)]
PREVIEW_HEADERS = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"}


def _png(make: Callable[[], Path], width: int | None) -> Response:
    try:
        path = make()
    except PreviewError as exc:
        raise HTTPException(422, f"no preview: {exc}") from None
    if width is not None:
        return Response(scaled_png(path, width), media_type="image/png", headers=PREVIEW_HEADERS)
    return FileResponse(path, media_type="image/png", headers=PREVIEW_HEADERS)


def _file(path: Path, media_type: str) -> FileResponse:
    headers = (
        SVG_HEADERS if media_type == "image/svg+xml" else {"X-Content-Type-Options": "nosniff"}
    )
    return FileResponse(path, media_type=media_type, headers=headers)


# --- projects ---------------------------------------------------------------------------


@router.get("")
def list_projects(store: Store, settings: AppSettings) -> list[dict[str, Any]]:
    """All projects; `archived`: archived by hand, or unchanged for longer than the cutoff."""
    return [s.model_dump(mode="json") for s in store.list_projects(archive_after(settings))]


@router.post("", status_code=201)
def create_project(body: ProjectCreate, store: Store, machine: Machine) -> dict[str, Any]:
    _check_size(body.size, machine)
    project = store.create(body)
    return store.to_json(project.slug)


@router.get("/{slug}")
def get_project(slug: str, store: Store, settings: AppSettings) -> dict[str, Any]:
    return {**store.to_json(slug), "archived": store.is_archived(slug, archive_after(settings))}


@router.post("/{slug}/archive")
def archive_project(slug: str, store: Store, settings: AppSettings) -> dict[str, Any]:
    """Archive the project now; its next change (or Bring back) makes it active again."""
    store.archive(slug)
    return get_project(slug, store, settings)


@router.post("/{slug}/bring-back")
def bring_back(slug: str, store: Store, settings: AppSettings) -> dict[str, Any]:
    """Mark an archived project as changed now: it is active again."""
    store.touch(slug)
    return get_project(slug, store, settings)


@router.get("/{slug}/export")
def export(slug: str, store: Store, settings: AppSettings) -> FileResponse:
    """Download everything about the project as one .axiom.zip file."""
    path, filename = export_project(store, slug, settings)
    return FileResponse(
        path,
        media_type="application/zip",
        filename=filename,
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


@router.patch("/{slug}")
def update_project(
    slug: str, body: ProjectUpdate, store: Store, machine: Machine
) -> dict[str, Any]:
    _check_size(body.size, machine)
    store.update(slug, body)
    return store.to_json(slug)


@router.delete("/{slug}")
def delete_project(slug: str, store: Store) -> dict[str, Any]:
    store.delete(slug)
    return {"deleted": slug, "recoverable": True}


@router.get("/{slug}/plot-settings")
def get_plot_settings(slug: str, store: Store) -> dict[str, Any]:
    return store.plot_settings(slug).model_dump(mode="json")


@router.put("/{slug}/plot-settings")
def put_plot_settings(slug: str, body: PlotSettings, store: Store) -> dict[str, Any]:
    return store.set_plot_settings(slug, body).model_dump(mode="json")


# --- conversation -----------------------------------------------------------------------


@router.get("/{slug}/conversation")
def get_conversation(slug: str, store: Store) -> list[dict[str, Any]]:
    return [m.model_dump(mode="json") for m in store.conversation(slug)]


@router.post("/{slug}/conversation", status_code=201)
def add_message(slug: str, body: MessageCreate, store: Store) -> dict[str, Any]:
    return store.add_message(slug, body.role, body.text, body.iteration).model_dump(mode="json")


# --- iterations -------------------------------------------------------------------------


@router.get("/{slug}/iterations")
def list_iterations(slug: str, store: Store) -> list[dict[str, Any]]:
    return [i.model_dump(mode="json") for i in store.iterations(slug)]


@router.post("/{slug}/iterations", status_code=201)
def add_iteration(
    slug: str, body: IterationCreate, store: Store, machine: Machine, manager: Manager
) -> dict[str, Any]:
    """Store an iteration; the SVG is checked and estimated, and the results kept with it."""
    store.get(slug)  # 404 before doing any work
    if body.svg is None and not body.error:
        raise HTTPException(status_code=422, detail="an iteration needs an svg or an error")
    check = estimate = None
    if body.svg is not None:
        result = check_svg(body.svg, machine)
        check = result.to_dict()
        if result.ok:
            try:
                est = manager.estimate(body.svg)
                estimate = {
                    "time_s": round(est.time_s, 1),
                    "total_mm": round(est.total_mm, 1),
                    "pendown_mm": round(est.pendown_mm, 1),
                    "pen_lifts": est.pen_lifts,
                }
            except Exception:
                logger.exception("estimate failed for %s", slug)
    iteration = store.add_iteration(
        slug,
        generator=body.generator,
        svg=body.svg,
        parent=body.parent,
        summary=body.summary,
        message=body.message,
        error=body.error,
        check=check,
        estimate=estimate,
    )
    return iteration.model_dump(mode="json")


@router.get("/{slug}/iterations/{number}")
def get_iteration(slug: str, number: int, store: Store) -> dict[str, Any]:
    return store.iteration(slug, number).model_dump(mode="json")


@router.get("/{slug}/iterations/{number}/out.svg")
def iteration_svg(slug: str, number: int, store: Store) -> FileResponse:
    return _file(store.iteration_file(slug, number, "svg"), "image/svg+xml")


@router.get("/{slug}/iterations/{number}/generator.py")
def iteration_generator(slug: str, number: int, store: Store) -> FileResponse:
    return _file(store.iteration_file(slug, number, "generator"), "text/plain; charset=utf-8")


@router.get("/{slug}/iterations/{number}/reasoning.txt")
def iteration_reasoning(slug: str, number: int, store: Store) -> FileResponse:
    return _file(store.iteration_file(slug, number, "reasoning"), "text/plain; charset=utf-8")


@router.get("/{slug}/iterations/{number}/preview.png")
def iteration_preview(slug: str, number: int, store: Store, width: PreviewWidth = None) -> Response:
    """The simulated render; made (again) on first request or when the tools changed."""
    return _png(lambda: ensure_preview(store, slug, number), width)


# --- final artwork ----------------------------------------------------------------------


@router.post("/{slug}/finalize")
def finalize(slug: str, body: FinalizeRequest, store: Store) -> dict[str, Any]:
    store.finalize(slug, body.iteration)
    return store.to_json(slug)


@router.delete("/{slug}/finalize")
def unfinalize(slug: str, store: Store) -> dict[str, Any]:
    store.unfinalize(slug)
    return store.to_json(slug)


@router.get("/{slug}/final.svg")
def final_svg(slug: str, store: Store) -> FileResponse:
    return _file(store.final_file(slug, "svg"), "image/svg+xml")


@router.get("/{slug}/thumbnail.png")
def thumbnail(slug: str, store: Store, width: PreviewWidth = None) -> Response:
    return _png(lambda: ensure_thumbnail(store, slug), width)


# --- import --------------------------------------------------------------------------------


class ImportDecisions(BaseModel):
    decisions: dict[str, str] = Field(default_factory=dict)


@imports_router.post("", status_code=201)
async def upload_import(
    request: Request,
    imports: Imports,
    filename: Annotated[str, Query(min_length=1, max_length=200)] = "project.axiom.zip",
) -> dict[str, Any]:
    """Stage an export (the zip file as the request body) and report what importing it does.

    Nothing is imported yet: `POST /api/imports/{id}` does that, with the decisions."""
    import_id, path = imports.new_upload()
    size = 0
    try:
        with path.open("wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UNPACKED:
                    raise HTTPException(413, "the file is larger than 1 GB")
                out.write(chunk)
    except BaseException:
        imports.cancel(import_id)
        raise
    report = await run_in_threadpool(imports.stage, import_id, filename)
    return report.to_dict()


@imports_router.get("/{import_id}")
def get_import(import_id: str, imports: Imports) -> dict[str, Any]:
    return imports.report(import_id).to_dict()


@imports_router.post("/{import_id}")
def commit_import(import_id: str, body: ImportDecisions, imports: Imports) -> dict[str, Any]:
    """Import the staged project with these decisions (defaults for the ones left out)."""
    project = imports.commit(import_id, body.decisions)
    if project is None:
        return {"imported": False, "project": None}
    return {"imported": True, "project": project.model_dump(mode="json")}


@imports_router.delete("/{import_id}")
def cancel_import(import_id: str, imports: Imports) -> dict[str, Any]:
    imports.cancel(import_id)
    return {"cancelled": True}
