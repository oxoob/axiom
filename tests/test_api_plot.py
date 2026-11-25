import asyncio
import json
from pathlib import Path

import pytest
from conftest import wait_for
from fastapi.testclient import TestClient

from axiom.api_plot import snapshot_events
from axiom.app import create_app
from axiom.config import load_settings
from axiom.plotter import Estimate, PlotManager, PlotOptions
from axiom.plotter.simulated import SimulatedBackend

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="50mm" height="50mm" viewBox="0 0 50 50">'
    '<circle cx="25" cy="25" r="20" fill="none" stroke="black"/></svg>'
)
TOO_BIG = SVG.replace('width="50mm" height="50mm"', 'width="600mm" height="600mm"')


def fake_estimate(svg: str, options: PlotOptions) -> Estimate:
    return Estimate(time_s=2.0, pendown_mm=900.0, total_mm=1000.0, pen_lifts=1)


@pytest.fixture
def backend() -> SimulatedBackend:
    return SimulatedBackend(speed=4, estimator=fake_estimate, tick_s=0.005, resume_skip_s=0.05)


@pytest.fixture
def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: SimulatedBackend
) -> TestClient:
    monkeypatch.setenv("AXIOM_FRONTEND_DIST", str(tmp_path / "no-dist"))
    app = create_app(load_settings(tmp_path / "home"), backend=backend)
    app.state.plotter.sample_interval_s = 0.01
    return TestClient(app)


def state(client: TestClient) -> str:
    return client.get("/api/plotter").json()["state"]


def test_machine(client: TestClient) -> None:
    body = client.get("/api/machine").json()
    assert body["model"] == 9
    assert "1117" in body["name"]
    assert body["travel_x_mm"] == pytest.approx(430.0, abs=0.1)


def test_check_ok_includes_estimate(client: TestClient) -> None:
    body = client.post("/api/plot/check", json={"svg": SVG, "name": "c"}).json()
    assert body["check"]["ok"] is True
    assert body["check"]["width_mm"] == 50.0
    assert body["estimate"]["total_mm"] == 1000.0


def test_check_too_big_has_no_estimate(client: TestClient) -> None:
    body = client.post("/api/plot/check", json={"svg": TOO_BIG}).json()
    assert body["check"]["ok"] is False
    assert body["estimate"] is None


def test_start_rejects_invalid_svg(client: TestClient) -> None:
    response = client.post("/api/plot", json={"svg": TOO_BIG})
    assert response.status_code == 422
    assert "does not fit" in response.json()["detail"]["check"]["errors"][0]
    assert state(client) == "idle"


def test_request_validation(client: TestClient) -> None:
    assert client.post("/api/plot", json={"svg": ""}).status_code == 422
    bad_command = {"command": "fly"}
    assert client.post("/api/plotter/manual", json=bad_command).status_code == 422
    too_far = {"command": "walk_mmx", "distance_mm": 1000}
    assert client.post("/api/plotter/manual", json=too_far).status_code == 422


def test_full_plot_lifecycle(client: TestClient) -> None:
    started = client.post("/api/plot", json={"svg": SVG, "name": "rings"})
    assert started.status_code == 200
    assert started.json()["state"] == "plotting"
    assert client.get("/api/status").json()["plotting"] is True

    # Conflicting requests while plotting -> 409
    assert client.post("/api/plot", json={"svg": SVG}).status_code == 409
    assert client.post("/api/plot/resume").status_code == 409
    raise_pen = client.post("/api/plotter/manual", json={"command": "raise_pen"})
    assert raise_pen.status_code == 409

    wait_for(lambda: (client.get("/api/plotter").json()["job"] or {}).get("progress", 0) > 0.2)
    assert client.post("/api/plot/pause").json()["state"] in ("pausing", "paused")
    wait_for(lambda: state(client) == "paused")
    job = client.get("/api/plotter").json()["job"]
    assert job["resume_position_mm"] > 0

    assert client.post("/api/plot/resume").json()["state"] == "plotting"
    wait_for(lambda: state(client) == "idle")
    last = client.get("/api/plotter").json()["last_job"]
    assert (last["name"], last["code"]) == ("rings", 0)


def test_cancel_paused_plot(client: TestClient) -> None:
    client.post("/api/plot", json={"svg": SVG})
    client.post("/api/plot/pause")
    wait_for(lambda: state(client) == "paused")
    assert client.post("/api/plot/cancel").json()["state"] == "idle"
    assert client.post("/api/plot/cancel").status_code == 409


def test_manual_commands(client: TestClient, backend: SimulatedBackend) -> None:
    response = client.post("/api/plotter/manual", json={"command": "walk_mmy", "distance_mm": 5})
    assert response.json()["code"] == 0
    assert backend.machine.y_mm == 5
    missing = client.post("/api/plotter/manual", json={"command": "walk_mmx"})
    assert missing.status_code == 400
    assert "needs a distance" in missing.json()["detail"]


def test_snapshot_events_stream(backend: SimulatedBackend) -> None:
    manager = PlotManager(backend, PlotOptions(), sample_interval_s=0.01)

    async def collect() -> list[str]:
        polls = 0

        async def disconnected() -> bool:
            nonlocal polls
            polls += 1
            return polls > 12

        out = []
        async for event in snapshot_events(
            manager, disconnected, interval_s=0.01, idle_interval_s=0.01, keepalive_s=0.05
        ):
            out.append(event)
            if len(out) == 1:
                manager.start(SVG, name="sse")
        return out

    events = asyncio.run(collect())
    manager.wait(5)
    data = [json.loads(e[len("data: ") :]) for e in events if e.startswith("data: ")]
    assert data[0]["state"] == "idle"
    assert any(d["state"] == "plotting" for d in data)
    assert all(e.endswith("\n\n") for e in events)


def test_project_plot_settings_apply_to_check_plot_and_manual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[PlotOptions] = []

    def recording_estimate(svg: str, options: PlotOptions) -> Estimate:
        seen.append(options)
        return fake_estimate(svg, options)

    backend = SimulatedBackend(speed=50, estimator=recording_estimate, tick_s=0.005)
    manual_options: list[PlotOptions] = []
    original_manual = backend.manual

    def recording_manual(command, options, distance_mm=None):  # type: ignore[no-untyped-def]
        manual_options.append(options)
        return original_manual(command, options, distance_mm)

    backend.manual = recording_manual  # type: ignore[method-assign]
    monkeypatch.setenv("AXIOM_FRONTEND_DIST", str(tmp_path / "no-dist"))
    client = TestClient(create_app(load_settings(tmp_path / "home"), backend=backend))
    slug = client.post(
        "/api/projects", json={"title": "Brush", "size": {"width_mm": 100, "height_mm": 100}}
    ).json()["slug"]
    client.put(
        f"/api/projects/{slug}/plot-settings", json={"pen_pos_down": 30, "speed_pendown": 15}
    )

    checked = client.post("/api/plot/check", json={"svg": SVG, "project": slug}).json()
    assert checked["settings"] == {"speed_pendown": 15, "pen_pos_down": 30}
    assert (seen[-1].pen_pos_down, seen[-1].speed_pendown, seen[-1].pen_pos_up) == (30, 15, None)
    plain = client.post("/api/plot/check", json={"svg": SVG}).json()
    assert plain["settings"] == {} and seen[-1].pen_pos_down is None

    client.post("/api/plotter/manual", json={"command": "lower_pen", "project": slug})
    assert manual_options[-1].pen_pos_down == 30

    job = client.post("/api/plot", json={"svg": SVG, "name": "b", "project": slug}).json()["job"]
    assert (job["project"], job["settings"]) == (slug, {"speed_pendown": 15, "pen_pos_down": 30})
    wait_for(lambda: state(client) == "idle")
    assert client.post("/api/plot/check", json={"svg": SVG, "project": "nope"}).status_code == 404


def test_plot_options_with_settings() -> None:
    base = PlotOptions(pen_pos_up=70)
    applied = base.with_settings({"pen_pos_down": 25, "pen_pos_up": None, "reordering": 2})
    assert (applied.pen_pos_up, applied.pen_pos_down, applied.reordering) == (70, 25, 2)
    assert applied.pen_settings() == {"pen_pos_up": 70, "pen_pos_down": 25, "reordering": 2}
    assert base.pen_pos_down is None  # unchanged (frozen)
