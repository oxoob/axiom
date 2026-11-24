from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from axiom import __version__
from axiom.app import create_app
from axiom.config import load_settings


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    # Point the frontend at an empty dir so tests don't depend on a frontend build.
    monkeypatch.setenv("AXIOM_FRONTEND_DIST", str(tmp_path / "no-dist"))
    return TestClient(create_app(load_settings(tmp_path / "home")))


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_status(client: TestClient) -> None:
    body = client.get("/api/status").json()
    assert body["plotting"] is False
    assert body["plotter_library"] == "1.7.5"
    assert body["plotter_model"] == 9


def test_creates_data_dirs(tmp_path: Path, client: TestClient) -> None:
    assert (tmp_path / "home" / "projects").is_dir()


def test_frontend_placeholder_when_not_built(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "frontend has not been built" in response.text


def test_serves_built_frontend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>axiom-frontend</html>")
    monkeypatch.setenv("AXIOM_FRONTEND_DIST", str(dist))
    client = TestClient(create_app(load_settings(tmp_path / "home")))
    assert "axiom-frontend" in client.get("/").text
    assert client.get("/health").status_code == 200  # API routes still win over static files
