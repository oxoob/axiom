"""Data models for stored projects (validated with pydantic, stored as YAML / JSONL)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

FORMAT_VERSION = 1  # the project folder's format (STORE_FORMAT in the store)
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def now() -> datetime:
    return datetime.now().astimezone().replace(microsecond=0)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PageSize(_Model):
    width_mm: float = Field(gt=0, le=2000)
    height_mm: float = Field(gt=0, le=2000)


class Tool(_Model):
    """A drawing tool used for one layer (layer 1 is the first, bottom layer)."""

    layer: int = Field(default=1, ge=1, le=1000)
    kind: str = Field(default="pen", min_length=1, max_length=40)  # pen, pencil, brush, ...
    name: str = Field(default="", max_length=100)  # e.g. "Micron 0.3"
    width_mm: float = Field(default=0.5, gt=0, le=50)
    color: str = "#000000"
    # Drawing distance per dip, for paint/ink tools that are reloaded from a special area.
    capacity_mm: float | None = Field(default=None, gt=0)
    # The paint area (by name) it reloads from; None: the project's only paint area.
    paint_area: str | None = Field(default=None, min_length=1, max_length=60)

    @field_validator("color")
    @classmethod
    def _color(cls, value: str) -> str:
        if not COLOR_RE.match(value):
            raise ValueError("color must be #rrggbb")
        return value.lower()


class SpecialArea(_Model):
    """A place the tool returns to: paint well, water, rag.

    The position is in mm from the plotter's home, x along its long side (taught by jogging
    the plotter there); the same frame as the artwork, whose top-left corner is at home."""

    name: str = Field(min_length=1, max_length=60)
    kind: Literal["paint", "water", "rag", "other"] = "paint"
    x_mm: float | None = Field(default=None, ge=-1000, le=2000)
    y_mm: float | None = Field(default=None, ge=-1000, le=2000)
    dip_depth: int | None = Field(default=None, ge=0, le=100)  # pen-down height when dipping


def _unique_names(areas: list[SpecialArea] | None) -> list[SpecialArea] | None:
    """Tools name their paint area, so area names are unique in a project."""
    names = [area.name for area in areas or []]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"special area names must be unique: {', '.join(duplicates)}")
    return areas


class ProjectCreate(_Model):
    title: str = Field(min_length=1, max_length=120)
    size: PageSize
    surface: str = Field(default="paper", min_length=1, max_length=40)  # paper, canvas, ...
    tools: list[Tool] = Field(default_factory=lambda: [Tool()], min_length=1, max_length=50)
    special_areas: list[SpecialArea] = Field(default_factory=list, max_length=50)
    notes: str = Field(default="", max_length=10_000)

    _areas = field_validator("special_areas")(_unique_names)


class ProjectUpdate(_Model):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    size: PageSize | None = None
    surface: str | None = Field(default=None, min_length=1, max_length=40)
    tools: list[Tool] | None = Field(default=None, min_length=1, max_length=50)
    special_areas: list[SpecialArea] | None = Field(default=None, max_length=50)
    notes: str | None = Field(default=None, max_length=10_000)

    _areas = field_validator("special_areas")(_unique_names)


class Project(ProjectCreate):
    """Contents of project.yaml."""

    format: int = FORMAT_VERSION
    slug: str
    created: datetime
    updated: datetime
    final_iteration: int | None = None
    finalized: datetime | None = None
    # Archived by hand at this time; every change clears it (the project is active again).
    archived_at: datetime | None = None


class ProjectSummary(_Model):
    slug: str
    title: str
    created: datetime
    updated: datetime
    size: PageSize
    iterations: int
    latest_svg_iteration: int | None  # newest iteration with an SVG (for a cover image)
    final_iteration: int | None
    has_final: bool
    has_thumbnail: bool
    archived: bool = False  # unchanged for longer than the archive cutoff


class PlotSettings(_Model):
    """Contents of config.yaml: per-project plot settings; None = machine default."""

    speed_pendown: int | None = Field(default=None, ge=1, le=100)
    speed_penup: int | None = Field(default=None, ge=1, le=100)
    pen_pos_up: int | None = Field(default=None, ge=0, le=100)
    pen_pos_down: int | None = Field(default=None, ge=0, le=100)
    reordering: int | None = Field(default=None, ge=0, le=4)  # NextDraw plot optimization


class Message(_Model):
    """One line of conversation.jsonl."""

    id: int  # 1, 2, 3, ... per project
    time: datetime
    role: Literal["artist", "robot", "system"]
    text: str = Field(max_length=200_000)
    iteration: int | None = None  # iteration this message produced or refers to
    model: str | None = None  # LLM model that wrote a robot message
    layer: int | None = None  # an artist request for one layer only (None: all layers)


class Iteration(_Model):
    """Contents of iterations/NNN/iteration.yaml."""

    number: int
    parent: int | None = None  # iteration this one was based on (None for a fresh start)
    created: datetime
    summary: str = ""  # short description of what changed
    prompt: str | None = None  # The Robot's request that would make this iteration from scratch
    message: int | None = None  # conversation message that produced this iteration
    # error: the generator failed, or its SVG failed the plotter check (the SVG is then kept)
    status: Literal["ok", "error"] = "ok"
    error: str | None = None
    check: dict[str, Any] | None = None  # SVG check result at creation time
    estimate: dict[str, Any] | None = None  # plot estimate at creation time
    has_svg: bool = False
    has_preview: bool = False
    preview_key: str | None = None  # what the preview was rendered from (page, tools)
    has_reasoning: bool = False  # reasoning.txt: the LLM's thinking for this attempt
    model: str | None = None  # LLM model that wrote the generator
    edited: bool = False  # the generator was written or edited by hand, not by the LLM
    stats: dict[str, Any] | None = None  # drawing statistics from the generator run
