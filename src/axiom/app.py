"""FastAPI application: API routes plus the built Svelte frontend."""

from __future__ import annotations

import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from axiom import __version__
from axiom.config import Settings, ensure_dirs, load_settings
from axiom.plotter import PlotManager, PlotOptions, PlotterBackend, create_backend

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


def create_app(settings: Settings | None = None, backend: PlotterBackend | None = None) -> FastAPI:
    settings = settings or load_settings()
    ensure_dirs(settings)

    app = FastAPI(title="axiom", version=__version__)
    app.state.settings = settings
    plotter = PlotManager(
        backend or create_backend(settings.plotter), PlotOptions.from_settings(settings.plotter)
    )
    app.state.plotter = plotter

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

    @app.get("/api/plotter")
    def plotter_state() -> dict[str, object]:
        return plotter.snapshot()

    dist = frontend_dist()
    if (dist / "index.html").exists():
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
    else:

        @app.get("/", response_class=HTMLResponse)
        def frontend_missing() -> str:
            return FRONTEND_MISSING_HTML

    return app
