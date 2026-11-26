"""Project export and import.

An export is one zip file holding everything about a project:

    manifest.json     what made it: export and folder format, app versions, the plotter
                      (special area positions belong to it), the design context, a checksum
                      per file
    project/          the project folder exactly as stored (previews, reasoning, failed
                      iterations and anything an earlier import set aside included)

The app keeps changing, so an import accepts exports from older and newer versions:

- an older folder format is migrated (`MIGRATIONS`, one step per format);
- every file is loaded the way this version understands it: missing fields get their
  defaults, fields this version doesn't know are left out, values it can't use are reset;
- whatever is left out or can't be read is set aside, never dropped: it goes to
  `.import/<time>/` in the imported project (originals, unknown files, unreadable files);
- what can't be decided automatically becomes a decision for the user: damaged files, a
  newer folder format, the same project already here.

Importing is two steps: `stage` unpacks into `<home>/.imports/<id>/` and returns a report
(automatic changes and decisions); `commit` moves the project into place with the user's
decisions, or `cancel` discards it. Nothing in the import is ever run.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import time
import types
import typing
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from inspect import isclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ValidationError

from axiom.projects.models import Iteration, Message, PlotSettings, Project, now
from axiom.projects.store import (
    CONFIG_FILE,
    CONVERSATION_FILE,
    FINAL_SVG,
    GENERATOR_FILE,
    IMPORT_DIR,
    ITERATION_FILE,
    ITERATIONS_DIR,
    PREVIEW_FILE,
    PROJECT_FILE,
    REASONING_FILE,
    STORE_FORMAT,
    SVG_FILE,
    THUMBNAIL,
    ProjectError,
    ProjectNotFound,
    ProjectStore,
    _iteration_dirname,
    _write_yaml,
    slugify,
)

if TYPE_CHECKING:
    from axiom.config import Settings

logger = logging.getLogger(__name__)

EXPORT_KIND = "axiom-project"
EXPORT_VERSION = 1  # the zip wrapper: manifest.json + project/
MANIFEST = "manifest.json"
FOLDER = "project/"
MAX_UNPACKED = 1 << 30  # 1 GB
MAX_FILES = 20_000
STAGING_DIR = ".imports"
STALE_AFTER_S = 24 * 3600
_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_SKIP = {".DS_Store"}
_TOP_LEVEL = {PROJECT_FILE, CONFIG_FILE, CONVERSATION_FILE, ITERATIONS_DIR, FINAL_SVG, THUMBNAIL}
_ITERATION_FILES = {ITERATION_FILE, GENERATOR_FILE, SVG_FILE, PREVIEW_FILE, REASONING_FILE}


class ImportRefused(ProjectError):
    """The file can't be imported at all (not an export, unsafe, too large)."""


# --- migrations --------------------------------------------------------------------------

# MIGRATIONS[n] turns a format-n project folder into format n + 1, in place; it may add
# findings to the report. Add one whenever STORE_FORMAT is raised, with a sample export of
# the old format in tests/fixtures/exports/.
Migration = Callable[[Path, "ImportReport"], None]
MIGRATIONS: dict[int, Migration] = {}


# --- export ------------------------------------------------------------------------------


def _project_files(folder: Path) -> list[Path]:
    files = []
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.name in _SKIP:
            continue
        if path.name.startswith(".") and path.name.endswith(".tmp"):  # a write in progress
            continue
        files.append(path)
    return files


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_for(project: Project, settings: Settings, files: list[dict[str, Any]]) -> dict:
    from axiom import __version__
    from axiom.design.prompts import SYSTEM_PROMPT_VERSION
    from axiom.plotter.models import model_info
    from axiom.preview import RENDERER_VERSION

    machine = model_info(settings.plotter.model)
    return {
        "kind": EXPORT_KIND,
        "export_version": EXPORT_VERSION,
        "store_format": STORE_FORMAT,
        "exported": now().isoformat(),
        "app": {
            "name": "axiom",
            "version": __version__,
            "system_prompt_version": SYSTEM_PROMPT_VERSION,
            "preview_renderer": RENDERER_VERSION,
        },
        # Special area positions were taught on this plotter.
        "machine": {"plotter_model": machine.model, "plotter_name": machine.name},
        # For information only (how the project was designed); never applied on import.
        "context": {
            "persona": settings.persona.model_dump(mode="json"),
            "design": settings.design.model_dump(mode="json"),
            "llm_model": settings.llm.model,
        },
        "project": {
            "slug": project.slug,
            "title": project.title,
            "created": project.created.isoformat(),
            "updated": project.updated.isoformat(),
        },
        "files": files,
    }


def export_project(store: ProjectStore, slug: str, settings: Settings) -> tuple[Path, str]:
    """Write the project's export to a temporary file: (its path, the download name).

    The caller removes the file when it has been sent."""
    fd, name = tempfile.mkstemp(prefix="axiom-export-", suffix=".zip")
    os.close(fd)
    tmp = Path(name)
    try:
        with store.lock, zipfile.ZipFile(tmp, "w") as archive:  # a consistent copy
            folder = store.path(slug)
            project = store.get(slug)
            entries: list[dict[str, Any]] = []
            for path in _project_files(folder):
                rel = path.relative_to(folder).as_posix()
                data = path.read_bytes()
                entries.append({"path": rel, "size": len(data), "sha256": _sha256(data)})
                info = zipfile.ZipInfo.from_file(path, FOLDER + rel)
                info.compress_type = (
                    zipfile.ZIP_STORED if path.suffix == ".png" else zipfile.ZIP_DEFLATED
                )
                archive.writestr(info, data)
            manifest = manifest_for(project, settings, entries)
            archive.writestr(
                MANIFEST,
                json.dumps(manifest, indent=2, ensure_ascii=False),
                compress_type=zipfile.ZIP_DEFLATED,
            )
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp, f"{slug}-{now():%Y%m%d}.axiom.zip"


# --- the report --------------------------------------------------------------------------


@dataclass
class Finding:
    level: Literal["info", "warning"]
    text: str


@dataclass
class Decision:
    id: str  # "damaged", "newer", "existing"
    question: str
    options: list[dict[str, str]]  # {"value", "label"}
    default: str


@dataclass
class ImportReport:
    id: str
    filename: str
    title: str = ""
    slug: str = ""  # the project's name in the export
    target_slug: str = ""  # what it will be called here (if nothing changes before Import)
    created: str | None = None
    exported: str | None = None
    exported_by: str | None = None  # app version
    store_format: int = STORE_FORMAT
    files: int = 0
    size: int = 0
    set_aside: int = 0  # files kept in .import/
    findings: list[Finding] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)

    def info(self, text: str) -> None:
        self.findings.append(Finding("info", text))

    def warn(self, text: str) -> None:
        self.findings.append(Finding("warning", text))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ImportReport:
        data = dict(data)
        data["findings"] = [Finding(**f) for f in data.get("findings", [])]
        data["decisions"] = [Decision(**d) for d in data.get("decisions", [])]
        return cls(**data)

    def text(self) -> str:
        lines = [f"Import of {self.filename} ({self.title}), {now():%Y-%m-%d %H:%M}"]
        if self.exported_by:
            lines.append(f"Exported by axiom {self.exported_by} on {self.exported}")
        lines += [f"- {f.level}: {f.text}" for f in self.findings]
        return "\n".join(lines) + "\n"


# --- lenient loading ---------------------------------------------------------------------


def _model_of(annotation: Any) -> tuple[str, type[BaseModel]] | None:
    """("one" | "list" | "dict", model class) when a field holds models."""
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        for arg in typing.get_args(annotation):
            if arg is not type(None) and (found := _model_of(arg)):
                return found
        return None
    if origin is list:
        (arg,) = typing.get_args(annotation) or (None,)
        return ("list", arg) if isclass(arg) and issubclass(arg, BaseModel) else None
    if origin is dict:
        args = typing.get_args(annotation)
        value = args[1] if len(args) == 2 else None
        return ("dict", value) if isclass(value) and issubclass(value, BaseModel) else None
    if isclass(annotation) and issubclass(annotation, BaseModel):
        return ("one", annotation)
    return None


def _strip(model: type[BaseModel], data: dict, prefix: str = "") -> tuple[dict, list[str]]:
    """The data without fields the model doesn't know (at any depth), and their names."""
    clean: dict[str, Any] = {}
    unknown: list[str] = []
    for key, value in data.items():
        info = model.model_fields.get(key)
        if info is None:
            unknown.append(f"{prefix}{key}")
            continue
        nested = _model_of(info.annotation)
        if nested is not None:
            kind, sub = nested
            if kind == "one" and isinstance(value, dict):
                value, more = _strip(sub, value, f"{prefix}{key}.")
                unknown += more
            elif kind == "list" and isinstance(value, list):
                items = []
                for i, item in enumerate(value):
                    if isinstance(item, dict):
                        item, more = _strip(sub, item, f"{prefix}{key}[{i}].")
                        unknown += more
                    items.append(item)
                value = items
            elif kind == "dict" and isinstance(value, dict):
                entries = {}
                for name, item in value.items():
                    if isinstance(item, dict):
                        item, more = _strip(sub, item, f"{prefix}{key}.{name}.")
                        unknown += more
                    entries[name] = item
                value = entries
        clean[key] = value
    return clean, unknown


def _drop_at(model: type[BaseModel], data: dict, loc: tuple[Any, ...]) -> str | None:
    """Remove the value an error points at, when the model can do without it: a field with
    a default, or else the list item it is in. Returns what was removed."""
    cls: type[BaseModel] | None = model
    container: Any = data
    target: tuple[dict, str, bool] | None = None  # (dict, key, required)
    item: tuple[list, int] | None = None  # the list item the target is in
    path = ""
    i = 0
    while i < len(loc):
        part = loc[i]
        if not (isinstance(part, str) and isinstance(container, dict) and cls is not None):
            break
        info = cls.model_fields.get(part)
        if info is None or part not in container:
            break
        target = (container, part, info.is_required())
        path = f"{path}.{part}" if path else part
        value = container[part]
        nested = _model_of(info.annotation)
        i += 1
        if nested is None or i >= len(loc):
            break
        kind, sub = nested
        nxt = loc[i]
        if kind == "list" and isinstance(value, list) and isinstance(nxt, int) and nxt < len(value):
            item, container, cls = (value, nxt), value[nxt], sub
            path += f"[{nxt}]"
            i += 1
        elif kind == "one" and isinstance(value, dict):
            container, cls = value, sub
        elif kind == "dict" and isinstance(value, dict) and nxt in value:
            container, cls = value[nxt], sub
            path += f".{nxt}"
            i += 1
        else:
            break
    if target is None:
        return None
    holder, key, required = target
    if not required:
        del holder[key]
        return path
    if item is not None:
        items, index = item
        del items[index]
        return path.rsplit(".", 1)[0] if "." in path else path
    return None


@dataclass
class Loaded:
    model: BaseModel | None
    unknown: list[str]
    invalid: list[str]
    defaulted: list[str]
    error: str | None = None

    @property
    def lossy(self) -> bool:
        return bool(self.unknown or self.invalid)


def load_lenient(model: type[BaseModel], data: Any) -> Loaded:
    """Load data as this version understands it: unknown fields left out, invalid optional
    values reset to their defaults, missing fields defaulted (all reported)."""
    if not isinstance(data, dict):
        return Loaded(None, [], [], [], "expected a mapping")
    clean, unknown = _strip(model, data)
    defaulted = [
        k for k, info in model.model_fields.items() if k not in data and not info.is_required()
    ]
    invalid: list[str] = []
    for _ in range(200):
        try:
            return Loaded(model.model_validate(clean), unknown, invalid, defaulted)
        except ValidationError as exc:
            errors = exc.errors()
            dropped = [p for err in errors if (p := _drop_at(model, clean, tuple(err["loc"])))]
            if not dropped:
                first = errors[0]
                where = ".".join(str(p) for p in first["loc"]) or "value"
                return Loaded(None, unknown, invalid, defaulted, f"{where}: {first['msg']}")
            invalid += dropped
    return Loaded(None, unknown, invalid, defaulted, "too many unusable values")


def _general(name: str) -> str:
    return re.sub(r"\[\d+\]", "[]", name)


class _Tally:
    """Aggregates per-file changes into a few findings."""

    def __init__(self) -> None:
        self.counts: dict[tuple[str, str, tuple[str, ...]], int] = {}

    def add(self, kind: str, what: str, names: list[str]) -> None:
        if names:
            key = (kind, what, tuple(sorted({_general(n) for n in names})))
            self.counts[key] = self.counts.get(key, 0) + 1

    def report(self, report: ImportReport) -> None:
        for (kind, what, names), n in sorted(self.counts.items()):
            fields = ", ".join(names[:8]) + (", …" if len(names) > 8 else "")
            unit = "messages" if kind == CONVERSATION_FILE else "files"
            where = f"{kind}" + (f" ({n} {unit})" if n > 1 else "")
            if what == "defaulted":
                report.info(f"{where}: missing {fields} (an older export): defaults used.")
            elif what == "unknown":
                report.warn(
                    f"{where}: fields this version doesn't know were left out ({fields}); "
                    "the original is kept in .import/."
                )
            else:
                report.warn(
                    f"{where}: values this version can't use were reset ({fields}); "
                    "the original is kept in .import/."
                )


# --- staging ------------------------------------------------------------------------------


def _safe_name(name: str) -> bool:
    if not name or "\\" in name or name.startswith("/") or "\0" in name:
        return False
    parts = PurePosixPath(name).parts
    return ".." not in parts and not (parts and ":" in parts[0])


def _is_link(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


class ProjectImports:
    """Staged imports under `<home>/.imports/<id>/`: upload.zip, project/, aside/, report."""

    def __init__(self, home: Path, store: ProjectStore, plotter_model: int) -> None:
        self.dir = home / STAGING_DIR
        self.store = store
        self.plotter_model = plotter_model

    # housekeeping

    def _stage_dir(self, import_id: str) -> Path:
        path = self.dir / import_id
        if not _ID_RE.match(import_id) or not path.is_dir():
            raise ProjectNotFound(f"import {import_id}")
        return path

    def new_upload(self) -> tuple[str, Path]:
        import_id = uuid.uuid4().hex[:12]
        path = self.dir / import_id
        path.mkdir(parents=True)
        return import_id, path / "upload.zip"

    def cancel(self, import_id: str) -> None:
        shutil.rmtree(self._stage_dir(import_id), ignore_errors=True)

    def cleanup_stale(self) -> int:
        """Remove staged imports older than a day; returns how many."""
        if not self.dir.is_dir():
            return 0
        removed = 0
        for path in self.dir.iterdir():
            if path.is_dir() and time.time() - path.stat().st_mtime > STALE_AFTER_S:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        return removed

    def report(self, import_id: str) -> ImportReport:
        data = json.loads((self._stage_dir(import_id) / "report.json").read_text())
        return ImportReport.from_dict(data)

    # step 1: unpack, migrate, load, report

    def stage(self, import_id: str, filename: str) -> ImportReport:
        """Unpack an uploaded export and report what importing it would do."""
        base = self._stage_dir(import_id)
        try:
            report = self._stage(base, import_id, filename)
        except BaseException:
            shutil.rmtree(base, ignore_errors=True)
            raise
        (base / "report.json").write_text(json.dumps(report.to_dict(), ensure_ascii=False))
        (base / "upload.zip").unlink(missing_ok=True)
        return report

    def _stage(self, base: Path, import_id: str, filename: str) -> ImportReport:
        report = ImportReport(id=import_id, filename=filename)
        try:
            archive = zipfile.ZipFile(base / "upload.zip")
        except (zipfile.BadZipFile, OSError):
            raise ImportRefused("this is not a zip file") from None
        with archive:
            manifest, prefix = self._unpack(archive, base, report)
        folder, aside = base / "project", base / "aside"
        fmt = self._check(manifest, folder, report)
        self._migrate(fmt, folder, report)
        project = _Normalizer(folder, aside, report).run()
        self._machine(manifest, project, folder, report)
        self._identity(project, report)
        report.set_aside = sum(1 for p in aside.rglob("*") if p.is_file()) if aside.is_dir() else 0
        if not prefix:
            report.info("No manifest: a project folder zipped by hand.")
        return report

    def _unpack(
        self, archive: zipfile.ZipFile, base: Path, report: ImportReport
    ) -> tuple[dict[str, Any], str]:
        infos = [i for i in archive.infolist() if not i.is_dir()]
        for info in infos:
            if not _safe_name(info.filename) or _is_link(info):
                raise ImportRefused(f"unsafe entry in the zip: {info.filename!r}")
        if len(infos) > MAX_FILES:
            raise ImportRefused(f"more than {MAX_FILES:,} files")
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise ImportRefused("more than 1 GB unpacked")
        infos = [
            i
            for i in infos
            if not i.filename.startswith("__MACOSX/")
            and PurePosixPath(i.filename).name not in _SKIP
        ]
        names = {i.filename for i in infos}

        manifest: dict[str, Any] = {}
        prefix = ""
        if MANIFEST in names:
            try:
                manifest = json.loads(archive.read(MANIFEST))
            except (ValueError, UnicodeDecodeError):
                raise ImportRefused("manifest.json can't be read") from None
            if not isinstance(manifest, dict) or manifest.get("kind") != EXPORT_KIND:
                raise ImportRefused("not an axiom project export")
            prefix = FOLDER
            if FOLDER + PROJECT_FILE not in names:
                raise ImportRefused("the export has no project.yaml")
        else:
            found = sorted(
                (n for n in names if PurePosixPath(n).name == PROJECT_FILE),
                key=lambda n: n.count("/"),
            )
            if not found:
                raise ImportRefused("not an axiom project export (no project.yaml)")
            parent = PurePosixPath(found[0]).parent.as_posix()
            prefix = "" if parent == "." else parent + "/"

        folder, aside = base / "project", base / "aside"
        total = 0
        for info in infos:
            if info.filename == MANIFEST and prefix == FOLDER:
                continue
            if info.filename.startswith(prefix):
                dest = folder / info.filename[len(prefix) :]
            else:  # outside the project folder: something a newer exporter added
                dest = aside / "unknown" / "_export" / info.filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, dest.open("wb") as out:
                while chunk := src.read(1 << 20):
                    total += len(chunk)
                    if total > MAX_UNPACKED:
                        raise ImportRefused("more than 1 GB unpacked")
                    out.write(chunk)
        report.files = sum(1 for p in folder.rglob("*") if p.is_file())
        report.size = total
        if aside.is_dir():
            report.warn("The export holds files outside the project; kept in .import/.")
        return (manifest if prefix == FOLDER else {}), (prefix if manifest else "")

    def _check(self, manifest: dict[str, Any], folder: Path, report: ImportReport) -> int:
        """Checksums and versions; returns the folder's format."""
        app = manifest.get("app") if isinstance(manifest.get("app"), dict) else {}
        report.exported = manifest.get("exported")
        report.exported_by = app.get("version") if app else None
        version = manifest.get("export_version", EXPORT_VERSION)
        if isinstance(version, int) and version > EXPORT_VERSION:
            report.info(f"Made by a newer exporter (version {version}); read as version 1.")

        damaged, missing = [], []
        for entry in manifest.get("files") or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                continue
            path = folder / entry["path"]
            if not _safe_name(entry["path"]) or not path.is_file():
                missing.append(entry["path"])
            elif entry.get("sha256") and _sha256(path.read_bytes()) != entry["sha256"]:
                damaged.append(entry["path"])
        if missing:
            report.warn(f"Listed in the manifest but missing: {_listing(missing)}.")
        if damaged:
            report.decisions.append(
                Decision(
                    "damaged",
                    f"{len(damaged)} file(s) differ from what was exported (damaged or edited "
                    f"since): {_listing(damaged)}.",
                    [
                        {"value": "import", "label": "Import them as they are"},
                        {"value": "cancel", "label": "Cancel the import"},
                    ],
                    "cancel",
                )
            )

        fmt = manifest.get("store_format")
        if fmt is None:
            try:
                fmt = (yaml.safe_load((folder / PROJECT_FILE).read_text()) or {}).get("format")
            except (yaml.YAMLError, OSError, AttributeError):
                fmt = None
        if not isinstance(fmt, int) or fmt < 1:
            report.warn("The export doesn't say its format; read as the current one.")
            fmt = STORE_FORMAT
        report.store_format = fmt
        if fmt > STORE_FORMAT:
            by = f" ({report.exported_by})" if report.exported_by else ""
            report.decisions.append(
                Decision(
                    "newer",
                    f"This project was exported by a newer axiom{by}: folder format {fmt}, "
                    f"this version reads up to {STORE_FORMAT}. Import what this version "
                    "understands? Everything else is kept in .import/ in the project.",
                    [
                        {"value": "import", "label": "Import what this version understands"},
                        {"value": "cancel", "label": "Cancel and update axiom first"},
                    ],
                    "import",
                )
            )
        return fmt

    def _migrate(self, fmt: int, folder: Path, report: ImportReport) -> None:
        if fmt >= STORE_FORMAT:
            return
        for version in range(fmt, STORE_FORMAT):
            MIGRATIONS[version](folder, report)
        report.info(f"Converted from folder format {fmt} to {STORE_FORMAT}.")

    def _machine(
        self, manifest: dict[str, Any], project: Project, folder: Path, report: ImportReport
    ) -> None:
        taught = [a for a in project.special_areas if a.x_mm is not None or a.y_mm is not None]
        if not taught:
            return
        found = manifest.get("machine")
        machine: dict[str, Any] = found if isinstance(found, dict) else {}
        model = machine.get("plotter_model")
        if isinstance(model, int) and model != self.plotter_model:
            old = "; ".join(f"{a.name} {a.x_mm}, {a.y_mm} mm" for a in taught)
            for area in project.special_areas:
                area.x_mm = area.y_mm = None
            _write_yaml(folder / PROJECT_FILE, project)
            report.warn(
                f"Taught on another plotter ({machine.get('plotter_name') or model}): special "
                f"area positions cleared, teach them again (they were: {old})."
            )
        else:
            report.info(
                "Special area positions are kept: check them with Go to before a reload plot."
            )

    def _identity(self, project: Project, report: ImportReport) -> None:
        report.title = project.title
        report.slug = project.slug
        report.created = project.created.isoformat()
        try:
            existing = self.store.get(project.slug)
        except (ProjectError, ValidationError, yaml.YAMLError):
            existing = None
        if existing is None:
            report.target_slug = project.slug
            return
        report.target_slug = self._free_slug(project.slug)
        if existing.created == project.created:
            report.decisions.append(
                Decision(
                    "existing",
                    f'"{existing.title}" is already here (the same project, created '
                    f"{existing.created:%Y-%m-%d %H:%M}, last changed "
                    f"{existing.updated:%Y-%m-%d %H:%M}). Keep both, or replace the one here?",
                    [
                        {
                            "value": "keep_both",
                            "label": f"Keep both (import as {report.target_slug})",
                        },
                        {
                            "value": "replace",
                            "label": "Replace the one here (it moves to the trash)",
                        },
                    ],
                    "keep_both",
                )
            )
        else:
            report.info(
                f"Another project is called {project.slug} here: this one is imported as "
                f"{report.target_slug}."
            )

    def _free_slug(self, base: str) -> str:
        for n in range(2, 1000):
            slug = f"{base[:46]}-{n}"
            if not (self.store.root / slug).exists():
                return slug
        return base

    # step 2: move into place

    def commit(self, import_id: str, decisions: dict[str, str]) -> Project | None:
        """Import the staged project with the user's decisions; None when one cancels."""
        base = self._stage_dir(import_id)
        report = self.report(import_id)
        chosen: dict[str, str] = {}
        for decision in report.decisions:
            value = decisions.get(decision.id, decision.default)
            if value not in {o["value"] for o in decision.options}:
                raise ProjectError(f"{decision.id}: {value!r} is not one of the options")
            chosen[decision.id] = value
        if "cancel" in chosen.values():
            self.cancel(import_id)
            return None

        folder, aside = base / "project", base / "aside"
        project = Project.model_validate(yaml.safe_load((folder / PROJECT_FILE).read_text()))
        store = self.store
        with store.lock:
            if chosen.get("existing") == "replace":
                try:
                    current = store.get(project.slug)
                    if current.created == project.created:
                        store.delete(project.slug)
                except ProjectNotFound:
                    pass
            slug, target = store.claim_slug(project.slug)
            target.rmdir()
            shutil.move(str(folder), str(target))
            stamp = now()
            set_aside = ""
            if aside.is_dir() and any(aside.iterdir()):
                kept = target / IMPORT_DIR / f"{stamp:%Y%m%d-%H%M%S}"
                kept.parent.mkdir(exist_ok=True)
                shutil.move(str(aside), str(kept))
                (kept / "README.txt").write_text(report.text())
                set_aside = f"; {report.set_aside} item(s) set aside in {IMPORT_DIR}/{kept.name}"
            project.slug = slug
            project.updated = stamp
            project.archived_at = None  # an imported project is active
            _write_yaml(target / PROJECT_FILE, project)
            source = (
                f"exported by axiom {report.exported_by} on {report.exported[:10]}"
                if report.exported_by and report.exported
                else "no manifest"
            )
            store.add_message(
                slug,
                "system",
                f"Imported from {report.filename} ({source}): {len(report.findings)} note(s) "
                f"in the import report{set_aside}.",
            )
        shutil.rmtree(base, ignore_errors=True)
        return store.get(slug)


def _listing(items: list[str], limit: int = 6) -> str:
    shown = ", ".join(items[:limit])
    return shown + (f" and {len(items) - limit} more" if len(items) > limit else "")


class _Normalizer:
    """Rewrites a staged project folder the way this version understands it; whatever it
    leaves out goes to `aside/` (original/, unknown/, unreadable/)."""

    def __init__(self, folder: Path, aside: Path, report: ImportReport) -> None:
        self.folder = folder
        self.aside = aside
        self.report = report
        self.tally = _Tally()
        self.unknown: list[str] = []

    def _set_aside(self, path: Path, kind: str, *, copy: bool = False) -> None:
        dest = self.aside / kind / path.relative_to(self.folder)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if copy:
            shutil.copy2(path, dest)
        else:
            shutil.move(str(path), str(dest))

    def _yaml(self, path: Path) -> Any:
        return yaml.safe_load(path.read_text())

    def _model_file(self, path: Path, model: type[BaseModel], kind: str) -> Loaded:
        try:
            data = self._yaml(path)
        except (yaml.YAMLError, UnicodeDecodeError) as exc:
            return Loaded(None, [], [], [], f"not readable YAML ({type(exc).__name__})")
        loaded = load_lenient(model, data)
        if loaded.model is not None:
            self.tally.add(kind, "defaulted", loaded.defaulted)
            self.tally.add(kind, "unknown", loaded.unknown)
            self.tally.add(kind, "invalid", loaded.invalid)
            if loaded.lossy:
                self._set_aside(path, "original", copy=True)
        return loaded

    def run(self) -> Project:
        folder = self.folder
        for child in sorted(folder.iterdir()):
            if child.name == IMPORT_DIR:
                continue  # an earlier import's leftovers: kept as they are
            if child.name not in _TOP_LEVEL:
                self.unknown.append(child.name)
                self._set_aside(child, "unknown")

        loaded = self._model_file(folder / PROJECT_FILE, Project, PROJECT_FILE)
        if loaded.model is None:
            raise ImportRefused(f"project.yaml can't be used: {loaded.error}")
        project = typing.cast(Project, loaded.model)
        if not re.match(r"^[a-z0-9][a-z0-9-]{0,63}$", project.slug):
            project.slug = slugify(project.title)
        project.format = STORE_FORMAT

        self._config()
        numbers = self._iterations()
        self._conversation()
        if project.final_iteration is not None and project.final_iteration not in numbers:
            self.report.warn(
                f"The final artwork's iteration #{project.final_iteration} is missing: the "
                "project is imported without a final artwork."
            )
            project.final_iteration = project.finalized = None
            for name in (FINAL_SVG, THUMBNAIL):
                if (folder / name).is_file():
                    self._set_aside(folder / name, "unknown")
        _write_yaml(folder / PROJECT_FILE, project)
        if self.unknown:
            self.report.warn(
                f"Files this version doesn't know, kept in .import/: {_listing(self.unknown)}."
            )
        self.tally.report(self.report)
        return project

    def _config(self) -> None:
        path = self.folder / CONFIG_FILE
        if not path.is_file():
            self.report.info("No plot settings in the export: machine defaults.")
            _write_yaml(path, PlotSettings())
            return
        loaded = self._model_file(path, PlotSettings, CONFIG_FILE)
        if loaded.model is None:
            self.report.warn(f"Plot settings can't be read ({loaded.error}): machine defaults.")
            self._set_aside(path, "unreadable")
            _write_yaml(path, PlotSettings())
        else:
            _write_yaml(path, loaded.model)

    def _iterations(self) -> set[int]:
        root = self.folder / ITERATIONS_DIR
        root.mkdir(exist_ok=True)
        numbers: set[int] = set()
        flags = 0
        for child in sorted(root.iterdir()):
            # Only the store's own folder names (001, 002, ...): "1" and "001" would both be
            # iteration 1.
            named = child.name.isdigit() and child.name == _iteration_dirname(int(child.name))
            if not (child.is_dir() and named):
                self.unknown.append(child.relative_to(self.folder).as_posix())
                self._set_aside(child, "unknown")
                continue
            path = child / ITERATION_FILE
            if not path.is_file():
                self.report.warn(f"Iteration folder {child.name} is incomplete: kept in .import/.")
                self._set_aside(child, "unreadable")
                continue
            loaded = self._model_file(path, Iteration, ITERATION_FILE)
            if loaded.model is None:
                self.report.warn(
                    f"Iteration {child.name} can't be read ({loaded.error}): kept in .import/."
                )
                self._set_aside(child, "unreadable")
                continue
            iteration = typing.cast(Iteration, loaded.model)
            for item in sorted(child.iterdir()):
                if item.name not in _ITERATION_FILES:
                    self.unknown.append(item.relative_to(self.folder).as_posix())
                    self._set_aside(item, "unknown")
            actual = {
                "number": int(child.name),
                "has_svg": (child / SVG_FILE).is_file(),
                "has_preview": (child / PREVIEW_FILE).is_file(),
                "has_reasoning": (child / REASONING_FILE).is_file(),
            }
            if any(getattr(iteration, k) != v for k, v in actual.items()):
                flags += 1
                for key, value in actual.items():
                    setattr(iteration, key, value)
            _write_yaml(path, iteration)
            numbers.add(iteration.number)
        if flags:
            self.report.info(f"{flags} iteration(s): file flags corrected to match the files.")
        return numbers

    def _conversation(self) -> None:
        path = self.folder / CONVERSATION_FILE
        if not path.is_file():
            path.touch()
            return
        lines: list[str] = []
        unreadable: list[str] = []
        lossy = False
        for raw in path.read_text(errors="replace").splitlines():
            if not raw.strip():
                continue
            try:
                data = json.loads(raw)
            except ValueError:
                unreadable.append(raw)
                continue
            loaded = load_lenient(Message, data)
            if loaded.model is None:
                unreadable.append(raw)
                continue
            self.tally.add(CONVERSATION_FILE, "defaulted", loaded.defaulted)
            self.tally.add(CONVERSATION_FILE, "unknown", loaded.unknown)
            self.tally.add(CONVERSATION_FILE, "invalid", loaded.invalid)
            lossy = lossy or loaded.lossy
            lines.append(loaded.model.model_dump_json())
        if lossy:
            self._set_aside(path, "original", copy=True)
        if unreadable:
            dest = self.aside / "unreadable" / CONVERSATION_FILE
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("\n".join(unreadable) + "\n")
            self.report.warn(
                f"{len(unreadable)} conversation message(s) can't be read: kept in .import/."
            )
        path.write_text("".join(line + "\n" for line in lines))
