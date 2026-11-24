"""Application configuration.

Configuration lives in ``$AXIOM_HOME/config.yaml``; ``AXIOM_HOME`` defaults to ``~/axiom-data``.
The data directory sits outside the code checkout, so deploys never touch projects or settings.
Every setting has a default, so a missing or partial config file is fine.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_HOME = Path("~/axiom-data")
DEFAULT_PORT = 8904
CONFIG_FILENAME = "config.yaml"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerSettings(_Section):
    # Localhost only: the GUI is reached from the MacBook through an SSH tunnel.
    host: str = "127.0.0.1"
    port: int = Field(default=DEFAULT_PORT, ge=1, le=65535)


class AxiDrawSettings(_Section):
    # pyaxidraw `model` option (axicli 3.9.6), determines travel limits:
    # 1 = AxiDraw V2 or V3 (default), 2 = V3/A3 or SE/A3, 3 = V3 XLX, 4 = MiniKit,
    # 5 = SE/A1, 6 = SE/A2.
    model: int = Field(default=1, ge=1, le=6)
    # pyaxidraw `penlift` option: 1 = default for the model, 2 = standard servo,
    # 3 = narrow-band brushless servo.
    penlift: int = Field(default=1, ge=1, le=3)
    port: str | None = None  # USB serial port or AxiDraw name; None = first plotter found


class Settings(_Section):
    home: Path = DEFAULT_HOME
    server: ServerSettings = ServerSettings()
    axidraw: AxiDrawSettings = AxiDrawSettings()

    @property
    def config_file(self) -> Path:
        return self.home / CONFIG_FILENAME

    @property
    def projects_dir(self) -> Path:
        return self.home / "projects"


def axiom_home() -> Path:
    return Path(os.environ.get("AXIOM_HOME", str(DEFAULT_HOME))).expanduser()


def load_settings(home: Path | None = None) -> Settings:
    """Load settings from ``<home>/config.yaml``, falling back to defaults."""
    home = (home or axiom_home()).expanduser()
    data: dict[str, Any] = {}
    config_file = home / CONFIG_FILENAME
    if config_file.exists():
        loaded = yaml.safe_load(config_file.read_text()) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"{config_file}: expected a mapping at the top level")
        data = loaded
    data.pop("home", None)  # the home directory is never read from the file itself
    return Settings(home=home, **data)


def ensure_dirs(settings: Settings) -> None:
    settings.home.mkdir(parents=True, exist_ok=True)
    settings.projects_dir.mkdir(exist_ok=True)
