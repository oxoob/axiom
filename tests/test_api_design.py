import os
import stat
from pathlib import Path

import pytest
import yaml
from conftest import wait_for
from fastapi.testclient import TestClient

from axiom.app import create_app
from axiom.config import load_settings
from axiom.llm import FakeClient
from axiom.plotter import Estimate, PlotOptions
from axiom.plotter.simulated import SimulatedBackend

NEW = {"title": "Rose curves", "size": {"width_mm": 210, "height_mm": 297}}


def fake_estimate(svg: str, options: PlotOptions) -> Estimate:
    return Estimate(time_s=12.0, pendown_mm=125.7, total_mm=150.0, pen_lifts=1)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


@pytest.fixture
def client(home: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("AXIOM_FRONTEND_DIST", str(home.parent / "no-dist"))
    app = create_app(
        load_settings(home),
        backend=SimulatedBackend(estimator=fake_estimate),
        llm_client=lambda s: FakeClient(delay_s=0),
    )
    return TestClient(app)


@pytest.fixture
def slug(client: TestClient) -> str:
    return client.post("/api/projects", json=NEW).json()["slug"]


def finish(client: TestClient, slug: str) -> dict:
    wait_for(lambda: client.get(f"/api/projects/{slug}/design").json()["state"] != "running", 30)
    return client.get(f"/api/projects/{slug}/design").json()


def test_design_turn(client: TestClient, slug: str) -> None:
    assert client.get(f"/api/projects/{slug}/design").json() == {"state": "idle"}
    response = client.post(f"/api/projects/{slug}/design", json={"text": "a spiral"})
    assert response.status_code == 202
    assert response.json()["state"] == "running"
    job = finish(client, slug)
    assert job["state"] == "done"
    assert job["iterations"] == [1]
    assert job["model"] == "fake-robot"
    assert "Summary" not in job["reply"] or "spiral" in job["reply"]
    project = client.get(f"/api/projects/{slug}").json()
    (iteration,) = project["iterations"]
    assert iteration["summary"] == "an Archimedean spiral"
    assert iteration["estimate"]["time_s"] == 12.0
    svg = client.get(f"/api/projects/{slug}/iterations/1/out.svg")
    assert svg.status_code == 200 and "inkscape:groupmode" in svg.text
    assert iteration["has_reasoning"] is True
    reasoning = client.get(f"/api/projects/{slug}/iterations/1/reasoning.txt")
    assert reasoning.status_code == 200
    assert reasoning.headers["content-type"].startswith("text/plain")
    assert reasoning.text == "Choosing a shape from the request."
    conversation = client.get(f"/api/projects/{slug}/conversation").json()
    assert [m["role"] for m in conversation] == ["artist", "robot"]


def test_design_parent_validation_and_missing_project(client: TestClient, slug: str) -> None:
    response = client.post(f"/api/projects/{slug}/design", json={"text": "x", "parent": 5})
    assert response.status_code == 404
    response = client.post(f"/api/projects/{slug}/design", json={"text": "x", "parent": 0})
    assert response.status_code == 422
    assert client.post("/api/projects/nope/design", json={"text": "x"}).status_code == 404
    assert client.post(f"/api/projects/{slug}/design", json={"text": ""}).status_code == 422
    no_tool = client.post(f"/api/projects/{slug}/design", json={"text": "x", "layer": 7})
    assert no_tool.status_code == 409 and "layer 7 has no tool" in no_tool.json()["detail"]
    assert (
        client.post(f"/api/projects/{slug}/design", json={"text": "x", "layer": 0}).status_code
        == 422
    )


def test_design_events_stream(client: TestClient, slug: str) -> None:
    client.post(f"/api/projects/{slug}/design", json={"text": "hexagon"})
    finish(client, slug)
    with client.stream("GET", f"/api/projects/{slug}/design/events") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        first = next(response.iter_lines())
    assert first.startswith("data: ") and '"state":"done"' in first


def test_cancel_when_idle(client: TestClient, slug: str) -> None:
    assert client.post(f"/api/projects/{slug}/design/cancel").json() == {"state": "idle"}


def test_llm_models(client: TestClient) -> None:
    # The app's client factory is used for turns; the models endpoint uses the config.
    data = client.get("/api/llm/models").json()
    assert data["backend"] == "openai"
    assert data["error"]  # nothing listening at the default URL in tests
    fake = client.post("/api/llm/models", json={"backend": "fake"}).json()
    assert fake["models"] == ["fake-robot"] and fake["error"] is None


def test_llm_models_test_uses_the_backend_in_effect(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AXIOM_LLM_BACKEND", "fake")
    client.app.state.settings = load_settings(home)  # type: ignore[attr-defined]
    data = client.post("/api/llm/models", json={"backend": "openai"}).json()
    assert data["models"] == ["fake-robot"]


def test_config_get_and_save_llm(client: TestClient, home: Path) -> None:
    config = client.get("/api/config").json()
    assert config["llm"]["api_key_set"] is False
    assert "api_key" not in config["llm"]
    assert config["persona"]["robot_name"] == "The Robot"
    assert config["plotter"]["model"] == 9

    body = {
        "base_url": "http://127.0.0.1:1905/v1",
        "model": "Qwen-test",
        "api_key": "secret-1",
        "models": {"Qwen-test": {"temperature": 0.6, "max_tokens": 30000}},
    }
    saved = client.put("/api/config/llm", json=body).json()
    assert saved["llm"]["api_key_set"] is True
    assert saved["llm"]["model"] == "Qwen-test"
    assert "secret-1" not in str(saved)
    file = home / "config.yaml"
    assert stat.S_IMODE(os.stat(file).st_mode) == 0o600
    data = yaml.safe_load(file.read_text())
    assert data["llm"]["api_key"] == "secret-1"
    assert data["llm"]["models"]["Qwen-test"]["temperature"] == 0.6
    assert load_settings(home).llm.base_url == "http://127.0.0.1:1905/v1"

    # no api_key: keep the stored one; "": remove it
    client.put("/api/config/llm", json={**body, "api_key": None})
    assert yaml.safe_load(file.read_text())["llm"]["api_key"] == "secret-1"
    client.put("/api/config/llm", json={**body, "api_key": ""})
    assert "api_key" not in yaml.safe_load(file.read_text())["llm"]

    assert client.put("/api/config/llm", json={"max_tokens": 1}).status_code == 422


def test_config_keeps_other_sections_and_env_values(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (home / "config.yaml").write_text(
        "plotter:\n  model: 10\nllm:\n  api_key: from-file\n  backend: openai\n"
    )
    monkeypatch.setenv("AXIOM_LLM_API_KEY", "from-env")
    monkeypatch.setenv("AXIOM_LLM_BACKEND", "fake")
    saved = client.put("/api/config/llm", json={"backend": "fake", "model": "m"}).json()
    assert saved["llm"]["api_key_from_env"] is True
    data = yaml.safe_load((home / "config.yaml").read_text())
    assert data["plotter"] == {"model": 10}
    assert data["llm"]["api_key"] == "from-file"  # the environment's key is not written
    assert data["llm"].get("backend", "openai") == "openai"  # nor the environment's backend


def test_config_persona_and_design(client: TestClient, home: Path) -> None:
    persona = {
        "robot_name": "The Machine",
        "robot_pronouns": "it/its",
        "artist_name": "Sam",
        "artist_pronouns": "they/them",
    }
    assert client.put("/api/config/persona", json=persona).json()["persona"] == persona
    saved = client.put("/api/config/design", json={"max_repairs": 1}).json()
    assert saved["design"]["max_repairs"] == 1
    settings = load_settings(home)
    assert settings.persona.artist_name == "Sam"
    assert settings.design.max_repairs == 1
    assert client.put("/api/config/design", json={"max_repairs": 9}).status_code == 422


EDIT = "from axiom.draw import *\n\ndef generate(d):\n    d.circle(100, 100, 40)\n"


def test_hand_edit_endpoint(client: TestClient, slug: str) -> None:
    client.post(f"/api/projects/{slug}/design", json={"text": "a spiral"})
    finish(client, slug)
    response = client.post(
        f"/api/projects/{slug}/design/edit", json={"script": EDIT, "base": 1, "summary": "a circle"}
    )
    assert response.status_code == 202
    assert response.json()["kind"] == "edit"
    job = finish(client, slug)
    assert (job["state"], job["iterations"], job["error"]) == ("done", [2], None)
    iteration = client.get(f"/api/projects/{slug}/iterations/2").json()
    assert (iteration["edited"], iteration["parent"], iteration["model"]) == (True, 1, None)
    assert client.get(f"/api/projects/{slug}/iterations/2/generator.py").text == EDIT


def test_hand_edit_endpoint_validation(client: TestClient, slug: str) -> None:
    url = f"/api/projects/{slug}/design/edit"
    assert client.post(url, json={"script": EDIT, "base": 4}).status_code == 404
    assert client.post(url, json={"script": EDIT, "base": 0}).status_code == 422
    assert client.post(url, json={"script": ""}).status_code == 422
    assert client.post(url, json={"script": "#" * 200_001}).status_code == 422
    assert client.post(url, json={"script": EDIT, "summary": "x" * 201}).status_code == 422
    assert client.post(url, json={"script": "   "}).status_code == 409
    assert client.post("/api/projects/nope/design/edit", json={"script": EDIT}).status_code == 404
