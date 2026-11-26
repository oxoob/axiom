"""Paint reloading: stretches, the compiled reload plot, position tracking and teaching."""

import math
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import wait_for
from fastapi.testclient import TestClient

from axiom.app import create_app
from axiom.config import load_settings
from axiom.draw import Drawing
from axiom.plotter import Estimate, ManualCommand, PlotManager, PlotOptions
from axiom.plotter.models import model_info
from axiom.plotter.nextdraw_backend import NextDrawBackend, without_layer_pauses
from axiom.plotter.simulated import SimulatedBackend
from axiom.projects.models import PageSize, Project, SpecialArea, Tool
from axiom.reload import path_length, plan_reload, read_digest, stretches

MACHINE = model_info(9)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def line(x0: float, x1: float, y: float = 0.0) -> list[tuple[float, float]]:
    return [(x0, y), (x1, y)]


def lengths(groups: list[list[tuple[int, list[tuple[float, float]]]]]) -> list[list[float]]:
    return [[round(path_length(points), 6) for _i, points in group] for group in groups]


# --- stretches --------------------------------------------------------------------------


def test_reloads_happen_at_path_ends() -> None:
    lines = [line(0, 30), line(0, 40), line(0, 50), line(0, 20)]
    groups = stretches(lines, 100)
    assert lengths(groups) == [[30, 40], [50, 20]]  # 30+40+50 > 100: reload before the third
    assert [[i for i, _ in group] for group in groups] == [[0, 1], [2, 3]]


def test_a_path_longer_than_the_capacity_is_split_and_starts_fresh() -> None:
    groups = stretches([line(0, 30), line(0, 250), line(0, 10)], 100)
    assert lengths(groups) == [[30], [100], [100], [50, 10]]
    assert [[i for i, _ in group] for group in groups] == [[0], [1], [1], [1, 2]]
    first, second = groups[1][0][1], groups[2][0][1]
    assert first[-1] == second[0] == pytest.approx((100, 0))  # split mid-stroke, continuous


def test_exactly_full_stretches_need_no_extra_dip() -> None:
    assert lengths(stretches([line(0, 50), line(0, 50), line(0, 100)], 100)) == [
        [50, 50],
        [100],
    ]
    assert stretches([[(0.0, 0.0)]], 100) == []  # a single point draws nothing


# --- the compiled plot -------------------------------------------------------------------


def artwork(width: float = 200, height: float = 100) -> str:
    d = Drawing(width, height, [{"layer": 1, "color": "#2244aa"}, {"layer": 2}])
    for i in range(6):
        d.line(10, 10 + 10 * i, 90, 10 + 10 * i)  # 6 × 80 mm in layer 1
    d.layer(2).line(10, 90, 60, 90)  # 50 mm in layer 2, a pen
    return d.to_svg()


def project(
    *,
    areas: list[SpecialArea] | None = None,
    capacity: float | None = 200,
    paint_area: str | None = None,
    width: float = 200,
    height: float = 100,
) -> Project:
    if areas is None:
        areas = [
            SpecialArea(name="Blue", kind="paint", x_mm=300, y_mm=40, dip_depth=20),
            SpecialArea(name="Water", kind="water", x_mm=300, y_mm=120),
            SpecialArea(name="Rag", kind="rag", x_mm=300, y_mm=200, dip_depth=35),
        ]
    return Project(
        slug="p",
        title="P",
        size=PageSize(width_mm=width, height_mm=height),
        created=NOW,
        updated=NOW,
        tools=[
            Tool(layer=1, kind="brush", capacity_mm=capacity, paint_area=paint_area),
            Tool(layer=2, kind="pen"),
        ],
        special_areas=areas,
    )


def labels(svg: str) -> list[str]:
    return re.findall(r'inkscape:label="([^"]+)"', svg)


def test_reload_plot_rinses_then_dips_before_each_stretch() -> None:
    plan = plan_reload(artwork(), project(), PlotOptions(), MACHINE)
    assert plan.ok and plan.svg is not None and plan.dips == 3  # 6 × 80 mm, 200 mm per dip
    names = labels(plan.svg)
    assert names[:4] == ["1+g4 water Water", "1+h35+g4 rag Rag", "1+h20+g4 paint Blue", names[3]]
    assert names[3].startswith("1+g4") and names[3].endswith("stretch 1")
    assert [n for n in names if "paint" in n] == ["1+h20+g4 paint Blue"] * 3
    assert names[-1].startswith("!2+g4")  # the pen layer keeps its tool-change pause
    layer = plan.to_dict()["layers"][0]
    assert (layer["dips"], layer["area"], layer["rinsed"], layer["drawn_mm"]) == (
        3,
        "Blue",
        True,
        480.0,
    )
    assert 'width="430.022mm" height="296.926mm"' in plan.svg  # the travel is the page


def test_reload_plot_estimates_with_every_visit_drawn() -> None:
    svg = artwork()
    plan = plan_reload(svg, project(), PlotOptions(), MACHINE)
    assert plan.svg is not None
    backend = NextDrawBackend()
    art = backend.estimate(svg, PlotOptions())
    compiled = backend.estimate(plan.svg, PlotOptions())
    assert art.pendown_mm == pytest.approx(480 + 50, abs=1)  # both layers, past the pause
    paint = 3 * math.tau * 2  # three dips: a 2 mm circle each
    water = 3 * math.tau * 4  # one rinse: three 4 mm circles
    rag = 2 * 16 + math.hypot(16, 4)  # one wipe: across, back diagonally, across
    assert compiled.pendown_mm == pytest.approx(art.pendown_mm + paint + water + rag, abs=2)
    assert compiled.time_s > art.time_s


def test_portrait_artwork_is_rotated_like_the_plotter_does() -> None:
    d = Drawing(100, 200)
    d.line(10, 20, 30, 20)
    width, height, layers = read_digest(d.to_svg(), PlotOptions())
    assert (width, height) == pytest.approx((200, 100), abs=0.01)
    flat = [c for point in layers[0].lines[0] for c in point]
    assert flat == pytest.approx([20, 90, 20, 70], abs=0.01)  # x = y, y = width - x


def test_problems_block_the_plot() -> None:
    untaught = [SpecialArea(name="Blue", kind="paint")]
    plan = plan_reload(artwork(), project(areas=untaught), PlotOptions(), MACHINE)
    assert not plan.ok and plan.svg is None
    assert any("no position yet" in p for p in plan.problems)
    assert any("No water or rag" in w for w in plan.warnings)

    two = [SpecialArea(name=n, kind="paint", x_mm=300, y_mm=50) for n in ("Blue", "Red")]
    plan = plan_reload(artwork(), project(areas=two), PlotOptions(), MACHINE)
    assert any("choose one" in p for p in plan.problems)
    plan = plan_reload(artwork(), project(areas=two, paint_area="Green"), PlotOptions(), MACHINE)
    assert any('no paint area named "Green"' in p for p in plan.problems)
    plan = plan_reload(artwork(), project(areas=two, paint_area="Red"), PlotOptions(), MACHINE)
    assert plan.ok and plan.layers[0].area == "Red"

    outside = [SpecialArea(name="Blue", kind="paint", x_mm=500, y_mm=50)]
    plan = plan_reload(artwork(), project(areas=outside), PlotOptions(), MACHINE)
    assert any("outside the plotter's travel" in p for p in plan.problems)

    on_page = [SpecialArea(name="Blue", kind="paint", x_mm=50, y_mm=50)]
    plan = plan_reload(artwork(), project(areas=on_page), PlotOptions(), MACHINE)
    assert plan.ok and any("lies on the artwork" in w for w in plan.warnings)


def test_layer_pauses_do_not_cut_the_estimate_short() -> None:
    svg = artwork()
    assert 'inkscape:label="!2' in svg
    assert 'inkscape:label="!' not in without_layer_pauses(svg)


# --- position tracking -------------------------------------------------------------------


def fake_estimate(svg: str, options: PlotOptions) -> Estimate:
    return Estimate(time_s=0.2, pendown_mm=90.0, total_mm=100.0, pen_lifts=1)


def test_manager_follows_the_carriage_and_the_plot_origin() -> None:
    backend = SimulatedBackend(speed=20, estimator=fake_estimate, tick_s=0.005)
    manager = PlotManager(backend, PlotOptions())
    assert manager.position is None and manager.origin is None
    manager.manual(ManualCommand.WALK_X, 10)
    assert manager.position is None  # unknown until homed
    manager.manual(ManualCommand.WALK_HOME)
    manager.manual(ManualCommand.WALK_X, 120)
    manager.manual(ManualCommand.WALK_Y, 30.5)
    manager.manual(ManualCommand.RAISE_PEN)
    assert manager.position == manager.origin == (120, 30.5)
    assert manager.snapshot()["position"] == {"x_mm": 120, "y_mm": 30.5}
    manager.start("<svg/>")
    assert manager.wait(5)
    assert manager.position == (120, 30.5)  # back at the (moved) origin
    manager.manual(ManualCommand.DISABLE_MOTORS)
    assert manager.position is None and manager.origin is None


# --- the API: check, plot, teach, go to, dip -------------------------------------------------


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, SimulatedBackend]:
    backend = SimulatedBackend(speed=50, estimator=fake_estimate, tick_s=0.005)
    monkeypatch.setenv("AXIOM_FRONTEND_DIST", str(tmp_path / "no-dist"))
    app = create_app(load_settings(tmp_path / "home"), backend=backend)
    app.state.plotter.sample_interval_s = 0.01
    return TestClient(app), backend


def create(client: TestClient) -> str:
    body = project().model_dump(include={"title", "size", "tools", "special_areas"})
    body["special_areas"][0].update(x_mm=None, y_mm=None)  # Blue: not taught yet
    response = client.post("/api/projects", json=body)
    assert response.status_code == 201, response.text
    return response.json()["slug"]


def manual(client: TestClient, command: str, distance: float | None = None) -> None:
    body = {"command": command, "distance_mm": distance}
    assert client.post("/api/plotter/manual", json=body).json()["code"] == 0


def test_teach_then_reload_plot(setup: tuple[TestClient, SimulatedBackend]) -> None:
    client, backend = setup
    slug = create(client)
    svg = artwork()
    area = {"project": slug, "area": "Blue"}

    checked = client.post("/api/plot/check", json={"svg": svg, "project": slug}).json()
    problems = checked["reload"]["problems"]
    assert not checked["reload"]["ok"] and checked["estimate"] is None
    assert any("Blue" in p and "no position" in p for p in problems)
    assert any("Go home" in p for p in problems)
    assert client.post("/api/plot", json={"svg": svg, "project": slug}).status_code == 422

    assert client.post("/api/plotter/areas/teach", json=area).status_code == 409  # unknown
    manual(client, "walk_home")
    manual(client, "walk_mmx", 310)
    manual(client, "walk_mmy", 45)
    taught = client.post("/api/plotter/areas/teach", json=area).json()["special_areas"][0]
    assert (taught["x_mm"], taught["y_mm"]) == (310, 45)

    checked = client.post("/api/plot/check", json={"svg": svg, "project": slug}).json()
    assert any("go home first" in p for p in checked["reload"]["problems"])  # origin moved
    manual(client, "walk_home")
    checked = client.post("/api/plot/check", json={"svg": svg, "project": slug}).json()
    assert checked["reload"]["ok"] and checked["reload"]["dips"] == 3
    assert checked["estimate"] is not None

    # Go to from home: pen up, then the two walks.
    backend.machine.log.clear()
    assert client.post("/api/plotter/areas/goto", json=area).json()["code"] == 0
    assert backend.machine.log == ["raise_pen", "walk_mmx 310.0", "walk_mmy 45.0"]
    assert client.get("/api/plotter").json()["position"] == {"x_mm": 310, "y_mm": 45}
    assert client.post("/api/plotter/areas/dip", json=area).json()["code"] == 0
    assert backend.machine.pen_up is False
    assert client.post("/api/plotter/areas/goto", json={**area, "area": "Nope"}).status_code == 404

    manual(client, "walk_home")
    job = client.post("/api/plot", json={"svg": svg, "name": "w", "project": slug}).json()["job"]
    assert job["dips"] == 3
    wait_for(lambda: client.get("/api/plotter").json()["state"] == "idle")
    plotted, _resume = backend.plots[-1]
    assert "paint Blue" in plotted and plotted.count("water Water") == 1


def test_ordinary_plots_warn_when_jogging_moved_the_origin(
    setup: tuple[TestClient, SimulatedBackend],
) -> None:
    client, _backend = setup
    svg = artwork()
    manual(client, "walk_home")
    assert client.post("/api/plot/check", json={"svg": svg}).json()["reload"] is None
    manual(client, "walk_mmx", 20)
    warnings = client.post("/api/plot/check", json={"svg": svg}).json()["check"]["warnings"]
    assert any("20.0, 0.0 mm from home" in w for w in warnings)


def test_special_area_names_are_unique(setup: tuple[TestClient, SimulatedBackend]) -> None:
    client, _backend = setup
    body = {
        "title": "Twice",
        "size": {"width_mm": 100, "height_mm": 100},
        "special_areas": [{"name": "Blue"}, {"name": "Blue"}],
    }
    assert client.post("/api/projects", json=body).status_code == 422


def test_go_to_never_moves_when_the_pen_did_not_go_up(
    setup: tuple[TestClient, SimulatedBackend], monkeypatch: pytest.MonkeyPatch
) -> None:
    from axiom.plotter import PlotCode

    client, backend = setup
    slug = create(client)
    manual(client, "walk_home")
    manual(client, "walk_mmx", 310)
    client.post("/api/plotter/areas/teach", json={"project": slug, "area": "Blue"})
    manual(client, "walk_home")
    real_manual = backend.manual

    def failing_raise(command, options, distance_mm=None):  # type: ignore[no-untyped-def]
        if command.value == "raise_pen":
            return PlotCode.CONNECT_FAILED
        return real_manual(command, options, distance_mm)

    monkeypatch.setattr(backend, "manual", failing_raise)
    backend.machine.log.clear()
    result = client.post("/api/plotter/areas/goto", json={"project": slug, "area": "Blue"}).json()
    assert result["code"] == int(PlotCode.CONNECT_FAILED)
    assert backend.machine.log == []  # no walk
    assert client.get("/api/plotter").json()["position"] == {"x_mm": 0, "y_mm": 0}
