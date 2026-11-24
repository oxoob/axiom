import math

import pytest
from lxml import etree

from axiom.draw import (
    Drawing,
    DrawingError,
    clip_polyline,
    hatch_lines,
    path_length,
    polar,
    regular_polygon,
    rotate,
    star,
)
from axiom.plotter.models import model_info
from axiom.svg_check import check_svg

INKSCAPE = "{http://www.inkscape.org/namespaces/inkscape}"
TOOLS = [
    {"layer": 1, "name": "Micron 0.3", "color": "#112233", "width_mm": 0.3},
    {"layer": 2, "kind": "brush", "color": "#ff0000", "width_mm": 2},
]


def parse(svg: str) -> etree._Element:
    return etree.fromstring(svg.encode())


def test_svg_has_physical_size_viewbox_and_passes_the_check() -> None:
    d = Drawing(210, 297, TOOLS)
    d.circle(105, 148.5, 50)
    svg = d.to_svg()
    root = parse(svg)
    assert root.get("width") == "210mm"
    assert root.get("height") == "297mm"
    assert root.get("viewBox") == "0 0 210 297"
    result = check_svg(svg, model_info(9))
    assert result.ok and not result.warnings
    assert result.width_mm == 210


def test_layers_are_numbered_with_tools_and_pause_after_the_first() -> None:
    d = Drawing(100, 100, TOOLS)
    d.layer(2).line(10, 10, 90, 90)
    d.layer(1).line(10, 90, 90, 10)
    d.layer(3)  # empty layers are left out
    groups = parse(d.to_svg()).findall("{http://www.w3.org/2000/svg}g")
    assert [g.get(f"{INKSCAPE}label") for g in groups] == ["1 Micron 0.3", "!2 brush"]
    assert [g.get("stroke") for g in groups] == ["#112233", "#ff0000"]
    assert groups[1].get("stroke-width") == "2"
    assert all(g.get(f"{INKSCAPE}groupmode") == "layer" for g in groups)
    no_pause = Drawing(100, 100, TOOLS, pause_between_layers=False)
    no_pause.layer(1).line(0, 0, 1, 1)
    no_pause.layer(2).line(0, 0, 1, 1)
    assert "!2" not in no_pause.to_svg()


def test_layer_numbers_start_at_one() -> None:
    with pytest.raises(DrawingError):
        Drawing(100, 100).layer(0)


def test_circle_is_closed_and_flattened_finely() -> None:
    d = Drawing(100, 100)
    d.circle(50, 50, 20)
    (path,) = d.layer(1).paths
    assert path[0] == path[-1]
    assert path_length(path) == pytest.approx(2 * math.pi * 20, rel=1e-3)
    assert all(math.dist(p, (50, 50)) == pytest.approx(20) for p in path)


def test_clipping_at_the_page_edge() -> None:
    d = Drawing(100, 100)
    d.line(-50, 50, 150, 50)
    assert d.layer(1).paths == [[(0.0, 50.0), (100.0, 50.0)]]
    assert d.clipped == 1
    d.line(200, 200, 300, 300)  # entirely outside: nothing drawn
    assert len(d.layer(1).paths) == 1
    assert d.stats()["clipped"] == 2


def test_clip_polyline_splits_into_pieces() -> None:
    pieces = clip_polyline([(5, 5), (15, 5), (15, 8), (5, 8)], 0, 0, 10, 10)
    assert pieces == [[(5, 5), (10.0, 5.0)], [(10.0, 8.0), (5, 8)]]


def test_non_finite_points_are_refused() -> None:
    with pytest.raises(DrawingError, match="finite"):
        Drawing(100, 100).line(0, 0, math.nan, 1)


def test_hatching_fills_a_square_and_respects_holes() -> None:
    square = [(0, 0), (10, 0), (10, 10), (0, 10)]
    lines = hatch_lines(square, 1)
    assert len(lines) == 10
    assert all(path_length(line) == pytest.approx(10) for line in lines)
    assert lines[0][0][0] < lines[0][1][0] and lines[1][0][0] > lines[1][1][0]  # alternating
    hole = [(4, 4), (6, 4), (6, 6), (4, 6)]
    with_hole = hatch_lines([square, hole], 1)
    assert sum(path_length(line) for line in with_hole) == pytest.approx(100 - 4)
    diagonal = hatch_lines(square, 1, angle_deg=45)
    assert diagonal and all(
        0 - 1e-9 <= x <= 10 + 1e-9 and 0 - 1e-9 <= y <= 10 + 1e-9
        for line in diagonal
        for x, y in line
    )
    with pytest.raises(DrawingError):
        hatch_lines(square, 0)


def test_layer_hatch_with_cross_and_outline() -> None:
    d = Drawing(100, 100)
    d.hatch([(10, 10), (30, 10), (30, 30), (10, 30)], 2, cross=True, outline=True)
    assert len(d.layer(1).paths) == 10 + 10 + 1


def test_helpers() -> None:
    assert polar(0, 0, 10, 90) == pytest.approx((0, -10))  # y down: 90° points up
    assert rotate([(10, 0)], 90) == [pytest.approx((0, -10))]
    hexagon = regular_polygon(0, 0, 10, 6)
    assert len(hexagon) == 6 and hexagon[0] == pytest.approx((0, -10))
    assert len(star(0, 0, 10, 5, 5)) == 10


def test_curve_arc_bezier_and_rect() -> None:
    d = Drawing(200, 200)
    d.curve(lambda t: (100 + 50 * math.cos(t), 100 + 50 * math.sin(t)), 0, math.pi, steps=100)
    d.arc(100, 100, 30, 0, 180)
    d.bezier((10, 10), (50, 10), (50, 50), (90, 50))
    d.rect(10, 10, 20, 30)
    paths = d.layer(1).paths
    assert len(paths[0]) == 101
    assert path_length(paths[1]) == pytest.approx(math.pi * 30, rel=1e-3)
    assert paths[2][0] == (10, 10) and paths[2][-1] == pytest.approx((90, 50))
    assert path_length(paths[3]) == pytest.approx(100)


def test_point_limit() -> None:
    d = Drawing(100, 100)
    with pytest.raises(DrawingError, match="points"):
        for _ in range(1000):
            d.curve(lambda t: (t * 100, 50), 0, 1, steps=10_000)
