from pathlib import Path

import pytest
from pydantic import ValidationError

from axiom.config import DEFAULT_PORT, load_settings


def test_defaults_without_config_file(tmp_path: Path) -> None:
    settings = load_settings(tmp_path)
    assert settings.home == tmp_path
    assert settings.server.host == "127.0.0.1"
    assert settings.server.port == DEFAULT_PORT
    assert settings.plotter.model == 9
    assert settings.projects_dir == tmp_path / "projects"


def test_partial_config_file_overrides_defaults(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("server:\n  port: 9000\nplotter:\n  model: 2\n")
    settings = load_settings(tmp_path)
    assert settings.server.port == 9000
    assert settings.server.host == "127.0.0.1"
    assert settings.plotter.model == 2


def test_home_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AXIOM_HOME", str(tmp_path))
    assert load_settings().home == tmp_path


def test_unknown_keys_are_rejected(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("server:\n  prot: 9000\n")
    with pytest.raises(ValidationError):
        load_settings(tmp_path)


def test_invalid_model_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("plotter:\n  model: 11\n")
    with pytest.raises(ValidationError):
        load_settings(tmp_path)


def test_example_config_is_valid(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    (tmp_path / "config.yaml").write_text(example.read_text())
    load_settings(tmp_path)


def test_plotter_backend_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings(tmp_path).plotter.backend == "nextdraw"
    (tmp_path / "config.yaml").write_text("plotter:\n  model: 10\n")
    monkeypatch.setenv("AXIOM_PLOTTER_BACKEND", "simulated")
    settings = load_settings(tmp_path)
    assert settings.plotter.backend == "simulated"
    assert settings.plotter.model == 10  # other plotter settings from the file are kept
    monkeypatch.setenv("AXIOM_PLOTTER_BACKEND", "bogus")
    with pytest.raises(ValidationError):
        load_settings(tmp_path)
