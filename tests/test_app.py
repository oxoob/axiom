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
    assert body["plotter_backend"] == "nextdraw"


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


def test_plotter_snapshot_and_plotting_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conftest import wait_for

    from axiom.plotter import Estimate
    from axiom.plotter.simulated import SimulatedBackend

    monkeypatch.setenv("AXIOM_FRONTEND_DIST", str(tmp_path / "no-dist"))
    backend = SimulatedBackend(
        speed=10, estimator=lambda svg, opts: Estimate(1.0, 90.0, 100.0, 1), tick_s=0.005
    )
    app = create_app(load_settings(tmp_path / "home"), backend=backend)
    client = TestClient(app)

    snap = client.get("/api/plotter").json()
    assert snap["backend"] == "simulated"
    assert snap["state"] == "idle"
    assert client.get("/api/status").json()["plotting"] is False

    app.state.plotter.start("<svg/>", name="api-test")
    status = client.get("/api/status")
    assert status.json()["plotting"] is True
    assert '"plotting":true' in status.text  # the exact text the deploy scripts look for
    wait_for(lambda: client.get("/api/plotter").json()["state"] == "idle")
    assert client.get("/api/plotter").json()["last_job"]["name"] == "api-test"


# --- only this machine's browser tab (axiom.local_only) ---------------------------------------


def test_foreign_host_headers_are_refused(client: TestClient) -> None:
    # DNS rebinding: a page whose own domain now points at 127.0.0.1 sends its name as Host.
    response = client.get("/api/status", headers={"Host": "evil.example:8904"})
    assert response.status_code == 421
    for host in ("localhost:8904", "127.0.0.1:8904", "[::1]:8904", "LOCALHOST"):
        assert client.get("/api/status", headers={"Host": host}).status_code == 200, host


def test_cross_site_changing_requests_are_refused(client: TestClient) -> None:
    pause = "/api/plot/pause"  # a POST without a body: a "simple" cross-site request
    local = {"Host": "localhost:8904"}
    refused = [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://localhost:5173"},  # another local port is another site
        {"Sec-Fetch-Site": "cross-site"},
    ]
    for extra in refused:
        assert client.post(pause, headers={**local, **extra}).status_code == 403, extra
    # From the app's own page, or from a program (no Origin): handled by the API.
    for extra in ({"Origin": "http://localhost:8904"}, {"Sec-Fetch-Site": "same-origin"}, {}):
        assert client.post(pause, headers={**local, **extra}).status_code == 409, extra
    # Reading is not affected.
    assert client.get("/api/status", headers={**local, "Origin": "https://x.example"}).is_success


def test_local_host_names() -> None:
    from axiom.local_only import hostname, local_hosts

    assert hostname("[::1]:8904") == "::1" and hostname("Localhost:1") == "localhost"
    wildcard = local_hosts("0.0.0.0")
    assert {"localhost", "127.0.0.1", "::1"} <= wildcard and "0.0.0.0" not in wildcard
    assert "plotter-host.local" in local_hosts("127.0.0.1", ["Plotter-Host.local:8904"])
