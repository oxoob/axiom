"""Application configuration.

Configuration lives in ``$AXIOM_HOME/config.yaml``; ``AXIOM_HOME`` defaults to ``~/axiom-data``.
The data directory sits outside the code checkout, so deploys never touch projects or settings.
Every setting has a default, so a missing or partial config file is fine.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_HOME = Path("~/axiom-data")
DEFAULT_PORT = 8904
# Tokens a thinking budget must leave of max_tokens for the answer itself (script and text).
ANSWER_RESERVE_TOKENS = 2_000
CONFIG_FILENAME = "config.yaml"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerSettings(_Section):
    # Localhost only: the GUI is reached from the dev machine through an SSH tunnel.
    host: str = "127.0.0.1"
    port: int = Field(default=DEFAULT_PORT, ge=1, le=65535)
    # Host names the server answers to besides localhost, 127.0.0.1 and ::1 (e.g. when the
    # GUI is opened by machine name); other Host headers are refused (axiom.local_only).
    allowed_hosts: list[str] = Field(default_factory=list)


class PlotterSettings(_Section):
    # "nextdraw" drives the real plotter; "simulated" needs no hardware (development, demos).
    backend: Literal["nextdraw", "simulated"] = "nextdraw"
    # Simulated plots run this many times faster than the estimated real plot time.
    simulation_speed: float = Field(default=1.0, gt=0)
    # NextDraw API `model` option (nextdraw-api 1.7.5), determines travel limits:
    # 1 = AxiDraw V2/V3/SE A4, 2 = AxiDraw V3/A3 or SE/A3, 3 = AxiDraw V3 XLX,
    # 4 = AxiDraw MiniKit, 5 = AxiDraw SE/A1, 6 = AxiDraw SE/A2, 7 = AxiDraw V3/B6,
    # 8 = NextDraw 8511, 9 = NextDraw 1117, 10 = NextDraw 2234.
    model: int = Field(default=9, ge=1, le=10)
    # `penlift` option: 1 or 2 = default for the model, 3 = narrow-band brushless servo.
    penlift: int = Field(default=1, ge=1, le=3)
    # Automatic homing (NextDraw models); False = start each session at the Home corner by hand.
    homing: bool = True
    port: str | None = None  # USB serial port or machine nickname; None = first plotter found


class ModelSettings(_Section):
    """Per-model request settings; None = use the LLM section's value or the server default."""

    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=256, le=200_000)
    thinking_budget: int | None = Field(default=None, ge=0, le=200_000)
    # Extra fields sent with every request for this model, for server-specific options,
    # e.g. {"chat_template_kwargs": {"enable_thinking": false}}.
    extra: dict[str, Any] = Field(default_factory=dict)


class LLMSettings(_Section):
    # "openai" = any OpenAI-compatible server (oMLX, Ollama, LM Studio, llama.cpp, cloud APIs);
    # "fake" = built-in canned answers, for tests and demos without a model.
    backend: Literal["openai", "fake"] = "openai"
    base_url: str = "http://127.0.0.1:8000/v1"
    # Sent as a bearer token; the environment variable AXIOM_LLM_API_KEY overrides it.
    api_key: str | None = None
    # Default model; None = the first model the server lists. The Design Area can pick another.
    model: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int = Field(default=16_000, ge=256, le=200_000)
    # Tokens of thinking before the model must write its answer, sent as the request field
    # `thinking_budget` (oMLX); None = not sent (servers that don't know it may refuse it).
    thinking_budget: int | None = Field(default=None, ge=0, le=200_000)
    timeout_s: float = Field(default=600, gt=0)  # per request; local models can be slow
    models: dict[str, ModelSettings] = Field(default_factory=dict)

    def for_model(self, model: str) -> ModelSettings:
        """Effective settings for one model: its own entry, falling back to this section."""
        own = self.models.get(model, ModelSettings())
        return ModelSettings(
            temperature=own.temperature if own.temperature is not None else self.temperature,
            max_tokens=own.max_tokens or self.max_tokens,
            thinking_budget=(
                own.thinking_budget if own.thinking_budget is not None else self.thinking_budget
            ),
            extra=own.extra,
        )

    @model_validator(mode="after")
    def _budgets_leave_room(self) -> LLMSettings:
        """A thinking budget must leave max tokens room for the answer, for every model."""
        for name in [None, *self.models]:
            effective = self.for_model(name or "")  # "" = no entry: the section's values
            budget, limit = effective.thinking_budget, effective.max_tokens or self.max_tokens
            if budget is not None and budget > limit - ANSWER_RESERVE_TOKENS:
                where = f" for {name}" if name else ""
                raise ValueError(
                    f"thinking budget {budget:,}{where} leaves too little of max tokens "
                    f"{limit:,} for the answer: keep it at most {limit - ANSWER_RESERVE_TOKENS:,}"
                )
        return self


class PersonaSettings(_Section):
    """How the LLM refers to itself and to the user."""

    robot_name: str = Field(default="The Robot", min_length=1, max_length=60)
    robot_pronouns: str = Field(default="it/its", min_length=1, max_length=30)
    artist_name: str = Field(default="The Artist", min_length=1, max_length=60)
    artist_pronouns: str = Field(default="he/him", min_length=1, max_length=30)


class DesignSettings(_Section):
    # Automatic repair attempts after a generator fails or its SVG fails the check; after
    # that The Robot reports the problem and waits for The Artist.
    max_repairs: int = Field(default=2, ge=0, le=5)
    # Limits for one generator run in the sandbox.
    generator_timeout_s: float = Field(default=30, gt=0, le=600)
    generator_memory_mb: int = Field(default=1024, ge=64, le=16_384)
    # macOS sandbox-exec around the generator (no network, no writes, no home folder): the
    # security boundary for LLM-written code; the Python-level checks in the child are a
    # second layer, not a boundary. required = refuse to run without it (the default: fails
    # closed); auto = use it when available; off = never (only for debugging).
    os_sandbox: Literal["auto", "required", "off"] = "required"
    # Conversation messages sent to the LLM as history (the newest ones).
    history_messages: int = Field(default=24, ge=2, le=500)


class ProjectsSettings(_Section):
    # Projects unchanged for this many days are archived: hidden until the archive is browsed.
    archive_after_days: int = Field(default=30, ge=1, le=3650)


class Settings(_Section):
    home: Path = DEFAULT_HOME
    server: ServerSettings = ServerSettings()
    plotter: PlotterSettings = PlotterSettings()
    llm: LLMSettings = LLMSettings()
    persona: PersonaSettings = PersonaSettings()
    design: DesignSettings = DesignSettings()
    projects: ProjectsSettings = ProjectsSettings()

    @property
    def config_file(self) -> Path:
        return self.home / CONFIG_FILENAME

    @property
    def projects_dir(self) -> Path:
        return self.home / "projects"


def axiom_home() -> Path:
    return Path(os.environ.get("AXIOM_HOME", str(DEFAULT_HOME))).expanduser()


def read_config(config_file: Path) -> dict[str, Any]:
    if not config_file.exists():
        return {}
    loaded = yaml.safe_load(config_file.read_text()) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"{config_file}: expected a mapping at the top level")
    return loaded


def _override(data: dict[str, Any], section: str, key: str, env: str, config_file: Path) -> None:
    value = os.environ.get(env)
    if not value:
        return
    current = data.get(section) or {}
    if not isinstance(current, dict):
        raise ValueError(f"{config_file}: {section!r} must be a mapping")
    data[section] = {**current, key: value}


def load_settings(home: Path | None = None) -> Settings:
    """Load settings from ``<home>/config.yaml``, falling back to defaults."""
    home = (home or axiom_home()).expanduser()
    config_file = home / CONFIG_FILENAME
    data = read_config(config_file)
    data.pop("home", None)  # the home directory is never read from the file itself
    # Environment overrides, e.g. AXIOM_PLOTTER_BACKEND=simulated for local development.
    _override(data, "plotter", "backend", "AXIOM_PLOTTER_BACKEND", config_file)
    _override(data, "llm", "backend", "AXIOM_LLM_BACKEND", config_file)
    _override(data, "llm", "api_key", "AXIOM_LLM_API_KEY", config_file)
    return Settings(home=home, **data)


SAVABLE_SECTIONS = ("llm", "persona", "design")


def save_section(home: Path, section: str, values: BaseModel) -> None:
    """Replace one section of ``<home>/config.yaml``; the other sections are kept as they are.

    The file is rewritten, so comments in it are lost. Values that only come from the
    environment (AXIOM_LLM_API_KEY, ...) are the caller's business: pass what should be stored.
    """
    if section not in SAVABLE_SECTIONS:
        raise ValueError(f"section {section!r} cannot be saved")
    config_file = home / CONFIG_FILENAME
    data = read_config(config_file)
    data[section] = values.model_dump(mode="json", exclude_defaults=True)
    if not data[section]:
        del data[section]
    Settings(home=home, **data)  # never write a file that would not load
    home.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    fd, tmp = tempfile.mkstemp(dir=home, prefix=f".{CONFIG_FILENAME}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        os.chmod(tmp, 0o600)  # may hold an API key
        os.replace(tmp, config_file)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def ensure_dirs(settings: Settings) -> None:
    settings.home.mkdir(parents=True, exist_ok=True)
    settings.projects_dir.mkdir(exist_ok=True)
