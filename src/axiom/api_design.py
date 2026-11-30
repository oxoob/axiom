"""Design API: design turns with live events, the LLM's models, and the editable config."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from axiom.config import (
    CONFIG_FILENAME,
    DesignSettings,
    LLMSettings,
    PersonaSettings,
    Settings,
    load_settings,
    read_config,
    save_section,
)
from axiom.design import DesignManager
from axiom.design.loop import MAX_SCRIPT_CHARS
from axiom.llm import LLMError, close_client, create_client

KEEPALIVE_S = 15.0

router = APIRouter(prefix="/api")


def get_design(request: Request) -> DesignManager:
    return request.app.state.design


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


Design = Annotated[DesignManager, Depends(get_design)]
CurrentSettings = Annotated[Settings, Depends(get_settings)]


# --- design turns -----------------------------------------------------------------------


class DesignRequest(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    # "latest" = the newest working iteration; null = a fresh start; or an iteration number.
    parent: int | Literal["latest"] | None = "latest"
    model: str | None = Field(default=None, max_length=300)
    # The one layer the request applies to (the others must stay as they are); null = all.
    layer: int | None = Field(default=None, ge=1, le=99)


class EditRequest(BaseModel):
    """A generator script written or edited by The Artist, run as a new iteration."""

    script: str = Field(min_length=1, max_length=MAX_SCRIPT_CHARS)
    base: int | None = Field(default=None, ge=1)  # the iteration it was edited from
    summary: str = Field(default="", max_length=200)


IDLE = {"state": "idle"}


@router.post("/projects/{slug}/design", status_code=202)
def start_turn(slug: str, body: DesignRequest, design: Design) -> dict[str, Any]:
    if isinstance(body.parent, int) and body.parent < 1:
        raise HTTPException(status_code=422, detail="parent must be an iteration number")
    return design.start(slug, body.text, body.parent, body.model, body.layer).snapshot()


@router.post("/projects/{slug}/design/edit", status_code=202)
def start_edit(slug: str, body: EditRequest, design: Design) -> dict[str, Any]:
    return design.start_edit(slug, body.script, body.base, body.summary).snapshot()


@router.get("/projects/{slug}/design")
def turn_state(slug: str, design: Design) -> dict[str, Any]:
    design.store.get(slug)
    return design.snapshot(slug) or IDLE


@router.post("/projects/{slug}/design/cancel")
def cancel_turn(slug: str, design: Design) -> dict[str, Any]:
    design.store.get(slug)
    job = design.cancel(slug)
    return job.snapshot() if job else IDLE


async def design_events(
    design: DesignManager,
    slug: str,
    is_disconnected: Callable[[], Awaitable[bool]],
    *,
    interval_s: float = 0.15,
    idle_interval_s: float = 1.0,
    keepalive_s: float = KEEPALIVE_S,
) -> AsyncIterator[str]:
    """Server-sent events: the slug's job snapshot whenever it changes, plus keepalives."""
    last: str | None = None
    quiet = 0.0
    while not await is_disconnected():
        snapshot = design.snapshot(slug) or IDLE
        data = json.dumps(snapshot, separators=(",", ":"))
        if data != last:
            last, quiet = data, 0.0
            yield f"data: {data}\n\n"
        elif quiet >= keepalive_s:
            quiet = 0.0
            yield ": keepalive\n\n"
        wait = interval_s if snapshot.get("state") == "running" else idle_interval_s
        quiet += wait
        await asyncio.sleep(wait)


@router.get("/projects/{slug}/design/events")
async def turn_events(slug: str, request: Request, design: Design) -> StreamingResponse:
    design.store.get(slug)
    return StreamingResponse(
        design_events(design, slug, request.is_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- LLM models -------------------------------------------------------------------------


class LLMUpdate(LLMSettings):
    # None = keep the stored key; "" = remove it; anything else replaces it.
    api_key: str | None = Field(default=None, max_length=2000)


def _stored_llm(settings: Settings) -> dict[str, Any]:
    llm = read_config(settings.config_file).get("llm") or {}
    return llm if isinstance(llm, dict) else {}


def _effective(update: LLMUpdate, settings: Settings) -> LLMSettings:
    """The settings to store. Values that come from the environment (AXIOM_LLM_API_KEY,
    AXIOM_LLM_BACKEND) are never written to the file: the file's own values are kept."""
    stored = _stored_llm(settings)
    values = update.model_dump(exclude={"api_key"})
    if update.api_key is None:
        values["api_key"] = stored.get("api_key") or None
    else:
        values["api_key"] = update.api_key or None
    if os.environ.get("AXIOM_LLM_BACKEND"):
        values["backend"] = stored.get("backend", LLMSettings().backend)
    return LLMSettings(**values)


def _models(llm: LLMSettings) -> dict[str, Any]:
    result: dict[str, Any] = {
        "backend": llm.backend,
        "base_url": llm.base_url,
        "default": llm.model,
        "models": [],
        "error": None,
    }
    client = create_client(llm)
    try:
        result["models"] = client.models()
    except LLMError as exc:
        result["error"] = str(exc)
    finally:
        close_client(client)
    return result


@router.get("/llm/models")
def llm_models(settings: CurrentSettings) -> dict[str, Any]:
    return _models(settings.llm)


@router.post("/llm/models")
def llm_models_for(body: LLMUpdate, settings: CurrentSettings) -> dict[str, Any]:
    """Models for unsaved settings (the "Test connection" button): the form's values, with
    the key and backend that are in effect now when the form leaves them unchanged."""
    values = body.model_dump(exclude={"api_key"})
    values["api_key"] = settings.llm.api_key if body.api_key is None else body.api_key or None
    if os.environ.get("AXIOM_LLM_BACKEND"):
        values["backend"] = settings.llm.backend
    return _models(LLMSettings(**values))


# --- configuration ----------------------------------------------------------------------


def config_json(settings: Settings) -> dict[str, Any]:
    llm = settings.llm.model_dump(mode="json", exclude={"api_key"})
    return {
        "file": str(settings.home / CONFIG_FILENAME),
        "llm": {
            **llm,
            "api_key_set": bool(settings.llm.api_key),
            "api_key_from_env": bool(os.environ.get("AXIOM_LLM_API_KEY")),
            "backend_from_env": bool(os.environ.get("AXIOM_LLM_BACKEND")),
        },
        "persona": settings.persona.model_dump(mode="json"),
        "design": settings.design.model_dump(mode="json"),
        # Read-only here: changing these needs a server restart.
        "server": settings.server.model_dump(mode="json"),
        "plotter": settings.plotter.model_dump(mode="json"),
    }


def _save(request: Request, section: str, values: BaseModel) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    save_section(settings.home, section, values)
    request.app.state.settings = load_settings(settings.home)
    return config_json(request.app.state.settings)


@router.get("/config")
def get_config(settings: CurrentSettings) -> dict[str, Any]:
    return config_json(settings)


@router.put("/config/llm")
def put_llm(body: LLMUpdate, request: Request, settings: CurrentSettings) -> dict[str, Any]:
    return _save(request, "llm", _effective(body, settings))


@router.put("/config/persona")
def put_persona(body: PersonaSettings, request: Request) -> dict[str, Any]:
    return _save(request, "persona", body)


@router.put("/config/design")
def put_design(body: DesignSettings, request: Request) -> dict[str, Any]:
    return _save(request, "design", body)
