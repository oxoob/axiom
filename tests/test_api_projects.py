from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from axiom.app import create_app
from axiom.config import load_settings
from axiom.plotter import Estimate, PlotOptions
from axiom.plotter.simulated import SimulatedBackend

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="50mm" height="50mm" viewBox="0 0 50 50">'
    '<circle cx="25" cy="25" r="20" fill="none" stroke="black"/></svg>'
)
NEW = {"title": "Rose curves", "size": {"width_mm": 210, "height_mm": 297}}


def fake_estimate(svg: str, options: PlotOptions) -> Estimate:
    return Estimate(time_s=12.0, pendown_mm=125.7, total_mm=150.0, pen_lifts=1)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("AXIOM_FRONTEND_DIST", str(tmp_path / "no-dist"))
    backend = SimulatedBackend(estimator=fake_estimate)
    return TestClient(create_app(load_settings(tmp_path / "home"), backend=backend))


@pytest.fixture
def slug(client: TestClient) -> str:
    response = client.post("/api/projects", json=NEW)
    assert response.status_code == 201
    return response.json()["slug"]


def test_create_list_get(client: TestClient, slug: str) -> None:
    assert slug == "rose-curves"
    listed = client.get("/api/projects").json()
    assert [p["slug"] for p in listed] == ["rose-curves"]
    assert listed[0]["iterations"] == 0
    project = client.get(f"/api/projects/{slug}").json()
    assert project["title"] == "Rose curves"
    assert project["tools"][0]["kind"] == "pen"
    assert project["iterations"] == []
    assert project["plot_settings"]["pen_pos_down"] is None
    assert project["has_final"] is False


def test_create_validation(client: TestClient) -> None:
    too_big = {**NEW, "size": {"width_mm": 600, "height_mm": 300}}
    response = client.post("/api/projects", json=too_big)
    assert response.status_code == 422
    assert "does not fit" in response.json()["detail"]
    assert client.post("/api/projects", json={"title": ""}).status_code == 422
    bad_color = {**NEW, "tools": [{"color": "blue"}]}
    assert client.post("/api/projects", json=bad_color).status_code == 422


def test_update(client: TestClient, slug: str) -> None:
    response = client.patch(f"/api/projects/{slug}", json={"title": "Roses", "surface": "canvas"})
    assert response.json()["title"] == "Roses"
    assert response.json()["surface"] == "canvas"
    too_big = {"size": {"width_mm": 1000, "height_mm": 10}}
    assert client.patch(f"/api/projects/{slug}", json=too_big).status_code == 422


def test_not_found(client: TestClient) -> None:
    assert client.get("/api/projects/missing").status_code == 404
    assert client.get("/api/projects/..%2F..%2Fetc").status_code == 404
    assert client.get("/api/projects/.trash").status_code == 404


def test_plot_settings(client: TestClient, slug: str) -> None:
    url = f"/api/projects/{slug}/plot-settings"
    assert client.put(url, json={"pen_pos_down": 30}).json()["pen_pos_down"] == 30
    assert client.get(url).json()["pen_pos_down"] == 30
    assert client.put(url, json={"pen_pos_up": 150}).status_code == 422


def test_conversation(client: TestClient, slug: str) -> None:
    url = f"/api/projects/{slug}/conversation"
    created = client.post(url, json={"role": "artist", "text": "Draw a rose."})
    assert created.status_code == 201
    assert created.json()["id"] == 1
    assert client.post(url, json={"role": "robot", "text": "x", "iteration": 3}).status_code == 404
    assert client.post(url, json={"role": "nobody", "text": "x"}).status_code == 422
    assert [m["text"] for m in client.get(url).json()] == ["Draw a rose."]


def test_iterations_and_files(client: TestClient, slug: str) -> None:
    url = f"/api/projects/{slug}/iterations"
    first = client.post(url, json={"generator": "print('rose')", "svg": SVG, "summary": "rose"})
    assert first.status_code == 201
    body = first.json()
    assert (body["number"], body["parent"], body["status"]) == (1, None, "ok")
    assert body["check"]["ok"] is True
    assert body["estimate"]["time_s"] == 12.0

    big = SVG.replace('width="50mm" height="50mm"', 'width="900mm" height="900mm"')
    second = client.post(url, json={"generator": "g", "svg": big}).json()
    assert second["parent"] == 1
    assert second["check"]["ok"] is False
    assert second["estimate"] is None

    failed = client.post(url, json={"generator": "1/0", "error": "ZeroDivisionError"}).json()
    assert failed["status"] == "error"
    assert client.post(url, json={"generator": "g"}).status_code == 422
    assert client.post(url, json={"generator": "g", "svg": SVG, "parent": 42}).status_code == 404

    svg = client.get(f"{url}/1/out.svg")
    assert svg.status_code == 200
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert "default-src 'none'" in svg.headers["content-security-policy"]
    assert svg.text == SVG
    generator = client.get(f"{url}/1/generator.py")
    assert generator.headers["content-type"].startswith("text/plain")
    assert generator.text == "print('rose')"
    preview = client.get(f"{url}/1/preview.png")  # rendered on first request
    assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")
    assert preview.headers["cache-control"] == "no-cache"
    assert client.get(url + "/1").json()["has_preview"] is True
    small = client.get(f"{url}/1/preview.png", params={"width": 64})
    assert small.content.startswith(b"\x89PNG") and len(small.content) < len(preview.content)
    assert client.get(f"{url}/1/preview.png", params={"width": 8}).status_code == 422
    assert client.get(f"{url}/3/preview.png").status_code == 404  # failed: no SVG
    assert client.get(f"{url}/3/out.svg").status_code == 404
    assert [i["number"] for i in client.get(url).json()] == [1, 2, 3]


def test_finalize_and_delete(client: TestClient, slug: str) -> None:
    client.post(f"/api/projects/{slug}/iterations", json={"generator": "g", "svg": SVG})
    client.post(f"/api/projects/{slug}/iterations", json={"generator": "1/0", "error": "boom"})
    assert client.get(f"/api/projects/{slug}/final.svg").status_code == 404

    final = client.post(f"/api/projects/{slug}/finalize", json={"iteration": 1}).json()
    assert final["final_iteration"] == 1
    assert final["has_final"] is True
    assert client.get(f"/api/projects/{slug}/final.svg").text == SVG
    thumbnail = client.get(f"/api/projects/{slug}/thumbnail.png")  # the final's preview
    assert thumbnail.status_code == 200 and thumbnail.content.startswith(b"\x89PNG")
    assert client.get(f"/api/projects/{slug}").json()["has_thumbnail"] is True
    undone = client.delete(f"/api/projects/{slug}/finalize").json()
    assert (undone["final_iteration"], undone["has_final"], undone["has_thumbnail"]) == (
        None,
        False,
        False,
    )
    assert client.get(f"/api/projects/{slug}/final.svg").status_code == 404
    finalize_failed = client.post(f"/api/projects/{slug}/finalize", json={"iteration": 2})
    assert finalize_failed.status_code == 409

    assert client.delete(f"/api/projects/{slug}").json() == {
        "deleted": slug,
        "recoverable": True,
    }
    assert client.get(f"/api/projects/{slug}").status_code == 404
    assert client.get("/api/projects").json() == []
