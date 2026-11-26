"""FastAPI application: API routes plus the built Svelte frontend."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from axiom import __version__
from axiom.api_design import router as design_router
from axiom.api_plot import router as plot_router
from axiom.api_projects import imports_router
from axiom.api_projects import router as projects_router
from axiom.config import Settings, ensure_dirs, load_settings
from axiom.design import DesignBusy, DesignManager
from axiom.llm import LLMClient
from axiom.local_only import LocalOnly, local_hosts
from axiom.plotter import (
    InvalidState,
    PlotManager,
    PlotOptions,
    PlotterBackend,
    PlotterBusy,
    PlotterError,
    create_backend,
)
from axiom.projects import (
    InvalidOperation,
    IterationNotFound,
    ProjectError,
    ProjectNotFound,
    ProjectStore,
)
from axiom.projects.exchange import ProjectImports

logger = logging.getLogger(__name__)

# src/axiom/app.py -> repository root -> frontend/dist
DEFAULT_FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

FRONTEND_MISSING_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>axiom</title></head>
<body style="font-family: system-ui, sans-serif; margin: 2rem">
<h1>axiom server is running</h1>
<p>The frontend has not been built. Run <code>make build-web</code>, or use
<code>make dev-web</code> during development.</p>
</body></html>"""


def frontend_dist() -> Path:
    return Path(os.environ.get("AXIOM_FRONTEND_DIST", str(DEFAULT_FRONTEND_DIST)))


def plotter_library_version() -> str | None:
    try:
        return version("nextdraw-api")
    except PackageNotFoundError:
        return None


def create_app(
    settings: Settings | None = None,
    backend: PlotterBackend | None = None,
    llm_client: Callable[[Settings], LLMClient] | None = None,
) -> FastAPI:
    settings = settings or load_settings()
    ensure_dirs(settings)

    app = FastAPI(title="axiom", version=__version__)
    # Only this machine's browser tab may use the API (DNS rebinding, cross-site requests).
    app.add_middleware(
        LocalOnly, hosts=local_hosts(settings.server.host, settings.server.allowed_hosts)
    )
    app.state.settings = settings
    plotter = PlotManager(
        backend or create_backend(settings.plotter), PlotOptions.from_settings(settings.plotter)
    )
    app.state.plotter = plotter
    app.state.projects = ProjectStore(settings.projects_dir)
    app.state.imports = ProjectImports(settings.home, app.state.projects, settings.plotter.model)
    if removed := app.state.imports.cleanup_stale():
        logger.info("removed %d stale staged import(s)", removed)
    app.state.design = DesignManager(
        app.state.projects,
        lambda: app.state.settings,  # re-read: the configuration can change at runtime
        estimate=plotter.estimate,
        client_factory=llm_client,
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/api/status")
    def status() -> dict[str, object]:
        # `"plotting":true` is what the deploy/restart scripts check before stopping the server.
        return {
            "version": __version__,
            "plotting": plotter.is_plotting,
            "plotter_backend": plotter.backend.name,
            "plotter_library": plotter_library_version(),
            "plotter_model": settings.plotter.model,
        }

    @app.exception_handler(PlotterError)
    def plotter_error(request: Request, exc: PlotterError) -> JSONResponse:
        # Wrong state or busy plotter: 409 Conflict; other plotter errors: 400.
        status_code = 409 if isinstance(exc, InvalidState | PlotterBusy) else 400
        return JSONResponse(status_code=status_code, content={"detail": str(exc)})

    @app.exception_handler(ProjectError)
    def project_error(request: Request, exc: ProjectError) -> JSONResponse:
        if isinstance(exc, ProjectNotFound | IterationNotFound):
            status_code, detail = 404, f"not found: {exc}"
        elif isinstance(exc, InvalidOperation):
            status_code, detail = 409, str(exc)
        else:
            status_code, detail = 400, str(exc)
        return JSONResponse(status_code=status_code, content={"detail": detail})

    @app.exception_handler(DesignBusy)
    def design_busy(request: Request, exc: DesignBusy) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    app.include_router(plot_router)
    app.include_router(projects_router)
    app.include_router(imports_router)
    app.include_router(design_router)

    dist = frontend_dist()
    if (dist / "index.html").exists():
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
    else:

        @app.get("/", response_class=HTMLResponse)
        def frontend_missing() -> str:
            return FRONTEND_MISSING_HTML

    return app
