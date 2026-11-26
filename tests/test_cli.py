"""The command line: `axiom config` and `axiom serve`."""

import json
from pathlib import Path

import pytest

from axiom import cli


def test_config_never_prints_the_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AXIOM_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("llm:\n  api_key: sk-secret-123\n")
    assert cli.main(["config"]) == 0
    out = capsys.readouterr().out
    assert "sk-secret-123" not in out
    assert json.loads(out)["llm"]["api_key"] == "(set)"

    assert cli.main(["config", "--path"]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "config.yaml")


def test_serve_answers_to_the_address_it_binds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AXIOM_HOME", str(tmp_path))
    monkeypatch.setenv("AXIOM_PLOTTER_BACKEND", "simulated")
    started: dict = {}
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: started.update(app=app, **kw))
    assert cli.main(["serve", "--host", "192.168.1.5", "--port", "9000"]) == 0
    assert (started["host"], started["port"]) == ("192.168.1.5", 9000)
    settings = started["app"].state.settings
    assert (settings.server.host, settings.server.port) == ("192.168.1.5", 9000)
