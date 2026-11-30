"""File-based project storage.

Layout (one folder per project under the projects directory):

    <slug>/
      project.yaml            metadata (Project)
      config.yaml             per-project plot settings (PlotSettings)
      conversation.jsonl      append-only conversation (Message per line)
      iterations/001/
        iteration.yaml        Iteration
        generator.py          generator script that produced the SVG
        reasoning.txt         the LLM's reasoning ("thinking") for this attempt, if any
        out.svg               plot SVG (absent if the generator failed)
        preview.png           simulated render (axiom.preview), rendered on demand
      final.svg               copy of the finalized iteration's SVG
      thumbnail.png           copy of the finalized iteration's preview
      .import/<time>/         what an import set aside (axiom.projects.exchange)
    .trash/                   deleted projects, moved here (never removed by the app)

The folder's format is `STORE_FORMAT` (stored as `format` in project.yaml). A new optional
field with a default needs no new format; anything else (a renamed or removed field, a new
meaning, a new layout) raises it and adds a migration in `axiom.projects.exchange`.

Writes go to a temporary file first and are then renamed into place, so a crash never
leaves a half-written YAML or SVG. Iteration numbers are claimed by creating the iteration
folder exclusively. One store instance per process; a lock serializes changes.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import threading
import unicodedata
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ValidationError

from axiom.projects.models import (
    FORMAT_VERSION,
    SLUG_RE,
    Iteration,
    Message,
    PlotSettings,
    Project,
    ProjectCreate,
    ProjectSummary,
    ProjectUpdate,
    now,
)

logger = logging.getLogger(__name__)

PROJECT_FILE = "project.yaml"
CONFIG_FILE = "config.yaml"
CONVERSATION_FILE = "conversation.jsonl"
ITERATIONS_DIR = "iterations"
ITERATION_FILE = "iteration.yaml"
GENERATOR_FILE = "generator.py"
SVG_FILE = "out.svg"
PREVIEW_FILE = "preview.png"
REASONING_FILE = "reasoning.txt"
FINAL_SVG = "final.svg"
THUMBNAIL = "thumbnail.png"
TRASH_DIR = ".trash"
IMPORT_DIR = ".import"  # in a project: what an import set aside
STORE_FORMAT = FORMAT_VERSION

IterationFile = Literal["generator", "svg", "preview", "reasoning"]
_ITERATION_FILES: dict[str, str] = {
    "generator": GENERATOR_FILE,
    "svg": SVG_FILE,
    "preview": PREVIEW_FILE,
    "reasoning": REASONING_FILE,
}


class ProjectError(Exception):
    pass


class ProjectNotFound(ProjectError):
    pass


class IterationNotFound(ProjectError):
    pass


class InvalidOperation(ProjectError):
    pass


# --- helpers ----------------------------------------------------------------------------


def slugify(title: str) -> str:
    text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return text[:50].rstrip("-") or "project"


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _write_yaml(path: Path, model: BaseModel) -> None:
    text = yaml.safe_dump(model.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
    _atomic_write(path, text.encode())


def _read_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise ProjectError(f"{path}: expected a mapping")
    return data


def archived(project: Project, archive_after: timedelta | None) -> bool:
    """Archived: by hand (every change clears `archived_at`), or unchanged for longer than
    `archive_after`."""
    if project.archived_at is not None:
        return True
    return archive_after is not None and project.updated < now() - archive_after


def _iteration_dirname(number: int) -> str:
    return f"{number:03d}"


# --- store ------------------------------------------------------------------------------


class ProjectStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # paths

    def _dir(self, slug: str) -> Path:
        if not SLUG_RE.match(slug):
            raise ProjectNotFound(slug)
        path = self.root / slug
        if not (path / PROJECT_FILE).is_file():
            raise ProjectNotFound(slug)
        return path

    def _iteration_dir(self, slug: str, number: int) -> Path:
        path = self._dir(slug) / ITERATIONS_DIR / _iteration_dirname(number)
        if number < 1 or not (path / ITERATION_FILE).is_file():
            raise IterationNotFound(f"{slug} iteration {number}")
        return path

    @property
    def lock(self) -> threading.RLock:
        """Held while a project changes; hold it to read a project consistently."""
        return self._lock

    def path(self, slug: str) -> Path:
        """The project's folder."""
        return self._dir(slug)

    # projects

    def list_projects(self, archive_after: timedelta | None = None) -> list[ProjectSummary]:
        """All projects, newest change first, with `archived` (see `archived`)."""
        summaries = []
        for path in sorted(self.root.iterdir()):
            if path.name.startswith(".") or not (path / PROJECT_FILE).is_file():
                continue
            try:
                project = self.get(path.name)
            except (ProjectError, ValidationError, yaml.YAMLError):
                logger.exception("skipping unreadable project %s", path.name)
                continue
            numbers = self._iteration_numbers(path)
            with_svg = [
                n
                for n in numbers
                if (path / ITERATIONS_DIR / _iteration_dirname(n) / SVG_FILE).is_file()
            ]
            summaries.append(
                ProjectSummary(
                    slug=project.slug,
                    title=project.title,
                    created=project.created,
                    updated=project.updated,
                    size=project.size,
                    iterations=len(numbers),
                    latest_svg_iteration=with_svg[-1] if with_svg else None,
                    final_iteration=project.final_iteration,
                    has_final=(path / FINAL_SVG).is_file(),
                    has_thumbnail=(path / THUMBNAIL).is_file(),
                    archived=archived(project, archive_after),
                )
            )
        return sorted(summaries, key=lambda s: s.updated, reverse=True)

    def claim_slug(self, base: str) -> tuple[str, Path]:
        """A free project name from `base` (`-2`, `-3`, ... when taken): its folder is created."""
        with self._lock:
            base = slugify(base) if not SLUG_RE.match(base) else base
            for n in range(1, 1000):
                slug = base if n == 1 else f"{base[:46]}-{n}"
                path = self.root / slug
                try:
                    path.mkdir()
                except FileExistsError:
                    continue
                return slug, path
            raise InvalidOperation(f"no free project name for {base!r}")

    def create(self, spec: ProjectCreate) -> Project:
        with self._lock:
            slug, path = self.claim_slug(slugify(spec.title))
            (path / ITERATIONS_DIR).mkdir()
            stamp = now()
            project = Project(**spec.model_dump(), slug=slug, created=stamp, updated=stamp)
            _write_yaml(path / PROJECT_FILE, project)
            _write_yaml(path / CONFIG_FILE, PlotSettings())
            (path / CONVERSATION_FILE).touch()
            return project

    def get(self, slug: str) -> Project:
        return Project.model_validate(_read_yaml(self._dir(slug) / PROJECT_FILE))

    def update(self, slug: str, changes: ProjectUpdate) -> Project:
        with self._lock:
            project = self.get(slug)
            data = project.model_dump()
            data.update(changes.model_dump(exclude_unset=True))
            data["updated"] = now()
            data["archived_at"] = None  # a change ends a hand archive
            updated = Project.model_validate(data)
            _write_yaml(self._dir(slug) / PROJECT_FILE, updated)
            return updated

    def delete(self, slug: str) -> Path:
        """Move the project into .trash/ (recoverable); returns its new location."""
        with self._lock:
            path = self._dir(slug)
            trash = self.root / TRASH_DIR
            trash.mkdir(exist_ok=True)
            target = trash / f"{slug}-{now().strftime('%Y%m%d-%H%M%S')}"
            n = 1
            while target.exists():
                n += 1
                target = trash / f"{slug}-{now().strftime('%Y%m%d-%H%M%S')}-{n}"
            path.rename(target)
            return target

    def _touch(self, slug: str) -> None:
        project = self.get(slug)
        project.updated = now()
        project.archived_at = None  # a change ends a hand archive
        _write_yaml(self._dir(slug) / PROJECT_FILE, project)

    def touch(self, slug: str) -> Project:
        """Mark the project as changed now: it is active again (also if archived by hand)."""
        with self._lock:
            project = self.get(slug)
            project.updated = now()
            project.archived_at = None
            _write_yaml(self._dir(slug) / PROJECT_FILE, project)
            return project

    def archive(self, slug: str) -> Project:
        """Archive the project by hand; its next change makes it active again."""
        with self._lock:
            project = self.get(slug)
            project.archived_at = now()
            _write_yaml(self._dir(slug) / PROJECT_FILE, project)  # `updated` stays as it is
            return project

    def is_archived(self, slug: str, archive_after: timedelta | None) -> bool:
        return archived(self.get(slug), archive_after)

    # plot settings

    def plot_settings(self, slug: str) -> PlotSettings:
        path = self._dir(slug) / CONFIG_FILE
        return PlotSettings.model_validate(_read_yaml(path)) if path.is_file() else PlotSettings()

    def set_plot_settings(self, slug: str, settings: PlotSettings) -> PlotSettings:
        with self._lock:
            _write_yaml(self._dir(slug) / CONFIG_FILE, settings)
            self._touch(slug)
            return settings

    # conversation

    def conversation(self, slug: str) -> list[Message]:
        path = self._dir(slug) / CONVERSATION_FILE
        messages = []
        if not path.is_file():
            return messages
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            if not line.strip():
                continue
            try:
                messages.append(Message.model_validate_json(line))
            except ValidationError:
                logger.warning("%s line %d: unreadable message skipped", path, number)
        return messages

    def add_message(
        self,
        slug: str,
        role: Literal["artist", "robot", "system"],
        text: str,
        iteration: int | None = None,
        model: str | None = None,
        layer: int | None = None,
    ) -> Message:
        with self._lock:
            path = self._dir(slug) / CONVERSATION_FILE
            if iteration is not None:
                self._iteration_dir(slug, iteration)
            existing = self.conversation(slug)
            message = Message(
                id=(existing[-1].id + 1) if existing else 1,
                time=now(),
                role=role,
                text=text,
                iteration=iteration,
                model=model,
                layer=layer,
            )
            with path.open("a", encoding="utf-8") as handle:
                handle.write(message.model_dump_json() + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            self._touch(slug)
            return message

    # iterations

    @staticmethod
    def _iteration_numbers(project_dir: Path) -> list[int]:
        iterations = project_dir / ITERATIONS_DIR
        if not iterations.is_dir():
            return []
        return sorted(
            int(p.name)
            for p in iterations.iterdir()
            if p.name.isdigit() and (p / ITERATION_FILE).is_file()
        )

    def iterations(self, slug: str) -> list[Iteration]:
        path = self._dir(slug)
        return [self.iteration(slug, n) for n in self._iteration_numbers(path)]

    def iteration(self, slug: str, number: int) -> Iteration:
        path = self._iteration_dir(slug, number)
        return Iteration.model_validate(_read_yaml(path / ITERATION_FILE))

    def iteration_file(self, slug: str, number: int, kind: IterationFile) -> Path:
        path = self._iteration_dir(slug, number) / _ITERATION_FILES[kind]
        if not path.is_file():
            raise IterationNotFound(f"{slug} iteration {number} has no {kind}")
        return path

    def add_iteration(
        self,
        slug: str,
        *,
        generator: str,
        svg: str | None,
        parent: int | Literal["latest"] | None = "latest",
        summary: str = "",
        prompt: str | None = None,
        message: int | None = None,
        error: str | None = None,
        check: dict[str, Any] | None = None,
        estimate: dict[str, Any] | None = None,
        preview_png: bytes | None = None,
        preview_key: str | None = None,
        reasoning: str | None = None,
        model: str | None = None,
        stats: dict[str, Any] | None = None,
        edited: bool = False,
    ) -> Iteration:
        """Store a new iteration. Pass the error when it failed (with or without an SVG)."""
        if svg is None and error is None:
            raise InvalidOperation("an iteration needs an SVG or an error")
        with self._lock:
            project_dir = self._dir(slug)
            numbers = self._iteration_numbers(project_dir)
            if parent == "latest":
                parent = numbers[-1] if numbers else None
            elif parent is not None and parent not in numbers:
                raise IterationNotFound(f"{slug} iteration {parent}")
            number = (numbers[-1] + 1) if numbers else 1
            while True:
                path = project_dir / ITERATIONS_DIR / _iteration_dirname(number)
                try:
                    path.mkdir(parents=True)
                    break
                except FileExistsError:  # leftover folder without iteration.yaml
                    number += 1
            _atomic_write(path / GENERATOR_FILE, generator.encode())
            if svg is not None:
                _atomic_write(path / SVG_FILE, svg.encode())
            if preview_png is not None:
                _atomic_write(path / PREVIEW_FILE, preview_png)
            if reasoning:
                _atomic_write(path / REASONING_FILE, reasoning.encode())
            iteration = Iteration(
                number=number,
                parent=parent,
                created=now(),
                summary=summary,
                prompt=prompt or None,
                message=message,
                status="error" if error is not None else "ok",
                error=error,
                check=check,
                estimate=estimate,
                has_svg=svg is not None,
                has_preview=preview_png is not None,
                preview_key=preview_key if preview_png is not None else None,
                has_reasoning=bool(reasoning),
                model=model,
                edited=edited,
                stats=stats,
            )
            # iteration.yaml last: an iteration exists only once it is complete.
            _write_yaml(path / ITERATION_FILE, iteration)
            self._touch(slug)
            return iteration

    def set_preview(self, slug: str, number: int, png: bytes, key: str | None = None) -> Iteration:
        """Store an iteration's preview; for the final iteration also the thumbnail."""
        with self._lock:
            path = self._iteration_dir(slug, number)
            _atomic_write(path / PREVIEW_FILE, png)
            iteration = self.iteration(slug, number)
            iteration.has_preview = True
            iteration.preview_key = key
            _write_yaml(path / ITERATION_FILE, iteration)
            if self.get(slug).final_iteration == number:
                _atomic_write(self._dir(slug) / THUMBNAIL, png)
            return iteration

    # finalize

    def finalize(self, slug: str, number: int) -> Project:
        """Make an iteration the final artwork: final.svg and thumbnail.png are copied."""
        with self._lock:
            project_dir = self._dir(slug)
            iteration = self.iteration(slug, number)
            if iteration.status != "ok" or not iteration.has_svg:
                raise InvalidOperation(f"iteration {number} has no SVG to finalize")
            source = self._iteration_dir(slug, number)
            shutil.copyfile(source / SVG_FILE, project_dir / f".{FINAL_SVG}.tmp")
            os.replace(project_dir / f".{FINAL_SVG}.tmp", project_dir / FINAL_SVG)
            if (source / PREVIEW_FILE).is_file():
                shutil.copyfile(source / PREVIEW_FILE, project_dir / f".{THUMBNAIL}.tmp")
                os.replace(project_dir / f".{THUMBNAIL}.tmp", project_dir / THUMBNAIL)
            else:
                (project_dir / THUMBNAIL).unlink(missing_ok=True)
            project = self.get(slug)
            project.final_iteration = number
            project.finalized = project.updated = now()
            project.archived_at = None
            _write_yaml(project_dir / PROJECT_FILE, project)
            return project

    def unfinalize(self, slug: str) -> Project:
        """No final artwork any more: final.svg and thumbnail.png go, iterations stay."""
        with self._lock:
            project_dir = self._dir(slug)
            (project_dir / FINAL_SVG).unlink(missing_ok=True)
            (project_dir / THUMBNAIL).unlink(missing_ok=True)
            project = self.get(slug)
            project.final_iteration = project.finalized = None
            project.updated = now()
            project.archived_at = None
            _write_yaml(project_dir / PROJECT_FILE, project)
            return project

    def final_file(self, slug: str, kind: Literal["svg", "thumbnail"]) -> Path:
        path = self._dir(slug) / (FINAL_SVG if kind == "svg" else THUMBNAIL)
        if not path.is_file():
            raise ProjectNotFound(f"{slug} has no {kind}")
        return path

    def message_lines(self, slug: str) -> int:
        """Number of stored conversation messages (cheap count for summaries)."""
        return len(self.conversation(slug))

    def to_json(self, slug: str) -> dict[str, Any]:
        """Everything about a project except file contents, for the API."""
        project = self.get(slug)
        return {
            **project.model_dump(mode="json"),
            "plot_settings": self.plot_settings(slug).model_dump(mode="json"),
            "iterations": [i.model_dump(mode="json") for i in self.iterations(slug)],
            "messages": self.message_lines(slug),
            "has_final": (self._dir(slug) / FINAL_SVG).is_file(),
            "has_thumbnail": (self._dir(slug) / THUMBNAIL).is_file(),
        }
