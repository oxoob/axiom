"""The artistic preview: SVG reading, media, surfaces, rendering and storage."""

import io
from datetime import datetime
from pathlib import Path
from typing import cast

import pytest
from PIL import Image

from axiom.draw import Drawing
from axiom.preview import (
    MEDIA,
    PreviewError,
    _Layer,
    _layer_pieces,
    _pieces,
    ensure_preview,
    ensure_thumbnail,
    medium_for,
    path_length,
    path_points,
    preview_key,
    read_strokes,
    render_preview,
    surface_for,
)
from axiom.projects import PageSize, Project, ProjectCreate, ProjectStore, ProjectUpdate, Tool

NOW = datetime(2026, 11, 25, 12, 0)


def project(*tools: Tool, surface: str = "paper", size: float = 100) -> Project:
    return Project(
        title="t",
        slug="t",
        size=PageSize(width_mm=size, height_mm=size),
        surface=surface,
        tools=list(tools) or [Tool()],
        created=NOW,
        updated=NOW,
    )


def drawing(*tools: Tool, size: float = 100) -> Drawing:
    return Drawing(size, size, [t.model_dump(mode="json") for t in tools or [Tool()]])


def pixel(png: bytes, x_mm: float, y_mm: float, size_mm: float = 100) -> tuple[int, ...]:
    image = Image.open(io.BytesIO(png)).convert("RGB")
    k = image.width / size_mm
    return cast(tuple[int, ...], image.getpixel((round(x_mm * k), round(y_mm * k))))


def darkness(rgb: tuple[int, ...]) -> int:
    return 765 - sum(rgb)


# --- reading -----------------------------------------------------------------------------


def test_path_points_absolute_relative_and_close() -> None:
    lines = path_points("M10 10 L20 10 h5 v5 Z m1 1 l2 0 3 0")
    assert lines[0] == [(10, 10), (20, 10), (25, 10), (25, 15), (10, 10)]
    assert lines[1] == [(11, 11), (13, 11), (16, 11)]  # extra pairs after l are lines too


def test_path_points_flattens_curves_and_arcs_to_their_end_points() -> None:
    [cubic] = path_points("M0 0 C 0 10 10 10 10 0")
    assert cubic[-1] == pytest.approx((10, 0)) and len(cubic) > 10
    [quad] = path_points("M0 0 Q 5 10 10 0 T 20 0")
    assert quad[-1] == pytest.approx((20, 0))
    [arc] = path_points("M0 0 A 5 5 0 0 1 10 0")  # half circle, bulging up (y down)
    assert arc[-1] == (10, 0)
    assert min(y for _, y in arc) == pytest.approx(-5, abs=0.05)
    assert path_length(arc) == pytest.approx(3.14159 * 5, rel=0.01)


def test_read_strokes_layers_and_units() -> None:
    d = drawing(Tool(layer=1), Tool(layer=2, color="#ff0000"))
    d.layer(1).line(10, 10, 90, 10)
    d.layer(2, name="red").circle(50, 50, 20)
    width, height, strokes = read_strokes(d.to_svg())
    assert (width, height) == (100, 100)
    assert [s.layer for s in strokes] == [1, 2]
    assert strokes[0].points == [(10, 10), (90, 10)]

    scaled = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 200 100">'
        '<g style="display:none"><path d="M0 0 L10 10"/></g>'
        '<rect x="20" y="20" width="40" height="20" stroke="#00f" stroke-width="2"/></svg>'
    )
    width, height, strokes = read_strokes(scaled)
    assert (width, height) == (100, 50)
    [rect] = strokes  # the hidden group is skipped
    assert rect.points[0] == (10, 10) and rect.points[2] == (30, 20)
    assert (rect.color, rect.width_mm) == ("#00f", 1)
    with pytest.raises(PreviewError):
        read_strokes("<svg")


def test_media_and_surfaces_by_name() -> None:
    assert medium_for("Brush pen") == MEDIA["brush pen"]
    assert medium_for("round brush") == MEDIA["brush"]
    assert medium_for("Pencil 2B") == MEDIA["pencil"]
    assert medium_for("fineliner") == MEDIA["pen"]
    assert surface_for("Watercolour paper 300 g").name == "watercolour paper"
    assert surface_for("cotton canvas").name == "canvas"
    assert surface_for("something new").name == "paper"


def test_paint_fades_per_capacity_and_is_fresh_after_a_dip() -> None:
    brush = MEDIA["brush"]
    line = [(0.0, 0.0), (250.0, 0.0)]
    layer = _Layer((0, 0, 0), 1.0, brush, 100.0, [line])
    [pieces] = _layer_pieces(layer)
    assert sum(path_length(p) for p, _ in pieces) == pytest.approx(250)
    factors = [f for _, f in pieces]
    assert factors[0] == pytest.approx(1.0, abs=1e-3)
    dip = next(i for i in range(1, len(factors)) if factors[i] > factors[i - 1])
    assert factors[dip - 1] == pytest.approx(brush.faded, abs=0.05)  # nearly dry before the dip
    assert factors[dip] == pytest.approx(1.0, abs=1e-3)  # fresh paint
    assert list(_pieces(line, 0.0, None, brush)) == [(line, 1.0)]  # no capacity: no fading


def test_preview_dips_at_path_ends_like_the_reload_plan() -> None:
    brush = MEDIA["brush"]
    lines = [[(0.0, 0.0), (60.0, 0.0)], [(0.0, 5.0), (60.0, 5.0)]]
    first, second = _layer_pieces(_Layer((0, 0, 0), 1.0, brush, 100.0, lines))
    assert first[-1][1] < 0.7  # the first line uses up 60 % of the paint
    assert second[0][1] == pytest.approx(1.0, abs=1e-3)  # 60 + 60 > 100: a dip before it


# --- rendering ---------------------------------------------------------------------------


def test_render_is_deterministic_with_the_tool_colour() -> None:
    red = Tool(layer=1, color="#cc0000", width_mm=2)
    d = drawing(red)
    d.line(10, 50, 90, 50)
    proj = project(red)
    png = render_preview(d.to_svg(), proj)
    assert png == render_preview(d.to_svg(), proj)
    image = Image.open(io.BytesIO(png))
    assert max(image.size) == 1600
    r, g, b = pixel(png, 50, 50)
    assert r > 150 and g < 60 and b < 60
    assert darkness(pixel(png, 50, 30)) < 40  # bare paper


def test_marker_overlaps_darken_but_pen_lines_do_not() -> None:
    for kind, darker in (("marker", True), ("pen", False)):
        tool = Tool(layer=1, kind=kind, color="#3060a0", width_mm=3)
        d = drawing(tool)
        d.line(10, 50, 90, 50)
        d.line(50, 10, 50, 90)
        png = render_preview(d.to_svg(), project(tool))
        single, crossing = darkness(pixel(png, 30, 50)), darkness(pixel(png, 50, 50))
        assert (crossing > single + 30) is darker, kind


def test_brush_paint_runs_dry_along_the_stroke() -> None:
    brush = Tool(layer=1, kind="brush", color="#1d3557", width_mm=3, capacity_mm=70)
    d = drawing(brush)
    d.line(10, 50, 78, 50)  # one dip's worth
    png = render_preview(d.to_svg(), project(brush, surface="card"))
    assert darkness(pixel(png, 12, 50)) > darkness(pixel(png, 76, 50)) + 60


def test_preview_key_follows_the_tools_and_surface() -> None:
    base = project(Tool(color="#000000"))
    assert preview_key(base) == preview_key(project(Tool(color="#000000")))
    assert preview_key(base) != preview_key(project(Tool(color="#000001")))
    assert preview_key(base) != preview_key(project(Tool(color="#000000"), surface="canvas"))


# --- storage -----------------------------------------------------------------------------


def test_previews_are_rendered_on_demand_and_after_tool_changes(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects")
    store.create(ProjectCreate(title="P", size=PageSize(width_mm=100, height_mm=100)))
    d = drawing()
    d.line(10, 50, 90, 50)
    store.add_iteration("p", generator="g", svg=d.to_svg())
    with pytest.raises(Exception, match="no thumbnail"):
        ensure_thumbnail(store, "p")

    first = ensure_preview(store, "p", 1).read_bytes()
    assert store.iteration("p", 1).has_preview
    assert ensure_preview(store, "p", 1).read_bytes() == first  # up to date: kept

    store.finalize("p", 1)
    assert ensure_thumbnail(store, "p").read_bytes() == first
    store.update("p", ProjectUpdate(tools=[Tool(color="#00aa00")]))
    green = ensure_thumbnail(store, "p").read_bytes()  # re-rendered for the new tool
    assert green != first
    assert store.iteration_file("p", 1, "preview").read_bytes() == green
