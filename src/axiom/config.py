"""Application configuration.

Configuration lives in ``$AXIOM_HOME/config.yaml``; ``AXIOM_HOME`` defaults to ``~/axiom-data``.
The data directory sits outside the code checkout, so deploys never touch projects or settings.
Every setting has a default, so a missing or partial config file is fine.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_HOME = Path("~/axiom-data")
DEFAULT_PORT = 8904
CONFIG_FILENAME = "config.yaml"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerSettings(_Section):
    # Localhost only: the GUI is reached from the dev machine through an SSH tunnel.
    host: str = "127.0.0.1"
    port: int = Field(default=DEFAULT_PORT, ge=1, le=65535)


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


class Settings(_Section):
    home: Path = DEFAULT_HOME
    server: ServerSettings = ServerSettings()
    plotter: PlotterSettings = PlotterSettings()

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
    # AXIOM_PLOTTER_BACKEND overrides the file, e.g. `simulated` for local development.
    backend = os.environ.get("AXIOM_PLOTTER_BACKEND")
    if backend:
        plotter = data.get("plotter") or {}
        if not isinstance(plotter, dict):
            raise ValueError(f"{config_file}: 'plotter' must be a mapping")
        data["plotter"] = {**plotter, "backend": backend}
    return Settings(home=home, **data)


def ensure_dirs(settings: Settings) -> None:
    settings.home.mkdir(parents=True, exist_ok=True)
    settings.projects_dir.mkdir(exist_ok=True)
