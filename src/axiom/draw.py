"""Drawing helper library for generator scripts (``from axiom.draw import *``).

Generator scripts written by the LLM use this module to build plot-ready line art; the
module writes the SVG, so units, viewBox and layer naming are always right:

- all coordinates are millimetres, origin at the top-left corner of the page, y down;
- everything is a polyline (a list of points); curves are flattened to short segments;
- lines are clipped at the page edge (the number of clipped pieces is reported);
- layers are numbered from 1 (the first, bottom layer) and written as NextDraw/Inkscape
  layers; with several layers, every layer after the first pauses for a tool change.

This module only uses the standard library: it runs inside the generator sandbox.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, cast

__all__ = [
    "Drawing",
    "Layer",
    "Point",
    "clip_polyline",
    "distance",
    "hatch_lines",
    "lerp",
    "path_length",
    "polar",
    "regular_polygon",
    "rotate",
    "scale",
    "star",
    "translate",
]

Point = tuple[float, float]

# Flattening: segment length for circles, arcs and curves (mm), and the segment count limits.
FLATTEN_MM = 0.4
MIN_SEGMENTS = 12
MAX_SEGMENTS = 4000
# Hard limits so a runaway script fails clearly instead of exhausting memory.
MAX_POINTS = 2_000_000
MAX_HATCH_LINES = 20_000


class DrawingError(Exception):
    pass


# --- geometry helpers -------------------------------------------------------------------


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def distance(p: Point, q: Point) -> float:
    return math.hypot(q[0] - p[0], q[1] - p[1])


def path_length(points: Sequence[Point]) -> float:
    return sum(distance(points[i], points[i + 1]) for i in range(len(points) - 1))


def polar(cx: float, cy: float, r: float, angle_deg: float) -> Point:
    """Point at distance r and angle (degrees, counter-clockwise from +x, y down) from (cx, cy)."""
    a = math.radians(angle_deg)
    return (cx + r * math.cos(a), cy - r * math.sin(a))


def rotate(points: Iterable[Point], angle_deg: float, origin: Point = (0.0, 0.0)) -> list[Point]:
    """Rotate counter-clockwise (as seen on the page) around origin."""
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    ox, oy = origin
    return [(ox + (x - ox) * c + (y - oy) * s, oy - (x - ox) * s + (y - oy) * c) for x, y in points]


def translate(points: Iterable[Point], dx: float, dy: float) -> list[Point]:
    return [(x + dx, y + dy) for x, y in points]


def scale(
    points: Iterable[Point], sx: float, sy: float | None = None, origin: Point = (0.0, 0.0)
) -> list[Point]:
    sy = sx if sy is None else sy
    ox, oy = origin
    return [(ox + (x - ox) * sx, oy + (y - oy) * sy) for x, y in points]


def regular_polygon(
    cx: float, cy: float, r: float, sides: int, rotation_deg: float = 90
) -> list[Point]:
    """Corner points of a regular polygon (not closed: pass it to ``Layer.polygon``)."""
    if sides < 3:
        raise DrawingError("a polygon needs at least 3 sides")
    return [polar(cx, cy, r, rotation_deg + 360 * i / sides) for i in range(sides)]


def star(
    cx: float, cy: float, r_outer: float, r_inner: float, points: int, rotation_deg: float = 90
) -> list[Point]:
    """Corner points of a star with the given number of points (not closed)."""
    if points < 2:
        raise DrawingError("a star needs at least 2 points")
    return [
        polar(cx, cy, r_outer if i % 2 == 0 else r_inner, rotation_deg + 180 * i / points)
        for i in range(2 * points)
    ]


def _segments_for(length_mm: float, segments: int | None) -> int:
    if segments is not None:
        return max(1, min(int(segments), MAX_SEGMENTS))
    return max(MIN_SEGMENTS, min(MAX_SEGMENTS, math.ceil(length_mm / FLATTEN_MM)))


def clip_polyline(
    points: Sequence[Point], x0: float, y0: float, x1: float, y1: float
) -> list[list[Point]]:
    """Clip a polyline to the rectangle [x0, x1] × [y0, y1]; returns the visible pieces."""
    pieces: list[list[Point]] = []
    current: list[Point] = []
    for i in range(len(points) - 1):
        segment = _clip_segment(points[i], points[i + 1], x0, y0, x1, y1)
        if segment is None:
            if current:
                pieces.append(current)
                current = []
            continue
        a, b = segment
        if current and current[-1] == a:
            current.append(b)
        else:
            if current:
                pieces.append(current)
            current = [a, b]
        if b != points[i + 1]:  # left the rectangle
            pieces.append(current)
            current = []
    if current:
        pieces.append(current)
    return pieces


def _clip_segment(
    p: Point, q: Point, x0: float, y0: float, x1: float, y1: float
) -> tuple[Point, Point] | None:
    """Liang-Barsky segment clipping."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    t0, t1 = 0.0, 1.0
    for edge_p, edge_q in (
        (-dx, p[0] - x0),
        (dx, x1 - p[0]),
        (-dy, p[1] - y0),
        (dy, y1 - p[1]),
    ):
        if edge_p == 0:
            if edge_q < 0:
                return None
            continue
        t = edge_q / edge_p
        if edge_p < 0:
            if t > t1:
                return None
            t0 = max(t0, t)
        else:
            if t < t0:
                return None
            t1 = min(t1, t)
    a = p if t0 == 0 else (p[0] + t0 * dx, p[1] + t0 * dy)
    b = q if t1 == 1 else (p[0] + t1 * dx, p[1] + t1 * dy)
    if a == b and p != q:
        return None
    return a, b


def _rings(polygon: Sequence[Point] | Sequence[Sequence[Point]]) -> list[Sequence[Point]]:
    """One ring of points, or a list of rings, as a list of rings."""
    if polygon and isinstance(polygon[0][0], int | float):
        return [cast(Sequence[Point], polygon)]
    return list(cast(Sequence[Sequence[Point]], polygon))


def hatch_lines(
    polygon: Sequence[Point] | Sequence[Sequence[Point]],
    spacing: float,
    angle_deg: float = 0,
) -> list[list[Point]]:
    """Parallel hatch lines filling a polygon (even-odd rule, so inner rings are holes).

    ``polygon`` is one ring of points, or a list of rings. Lines alternate direction, so a
    plotter can draw them back and forth with short pen-up moves.
    """
    if spacing <= 0:
        raise DrawingError("hatch spacing must be positive")
    rotated = [rotate(ring, -angle_deg) for ring in _rings(polygon) if len(ring) >= 3]
    if not rotated:
        return []
    ys = [y for ring in rotated for _, y in ring]
    y_min, y_max = min(ys), max(ys)
    if (y_max - y_min) / spacing > MAX_HATCH_LINES:
        raise DrawingError(f"hatch spacing {spacing} mm gives too many lines")
    edges = [(ring[i], ring[(i + 1) % len(ring)]) for ring in rotated for i in range(len(ring))]
    lines: list[list[Point]] = []
    y = y_min + spacing / 2
    flip = False
    while y < y_max:
        xs = []
        for (ax, ay), (bx, by) in edges:
            if (ay <= y < by) or (by <= y < ay):
                xs.append(ax + (y - ay) * (bx - ax) / (by - ay))
        xs.sort()
        row = [[(xs[i], y), (xs[i + 1], y)] for i in range(0, len(xs) - 1, 2)]
        if flip:
            row = [[b, a] for a, b in reversed(row)]
        lines.extend(row)
        flip = not flip
        y += spacing
    return [rotate(line, angle_deg) for line in lines]


# --- drawing ----------------------------------------------------------------------------


def _fmt(value: float) -> str:
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


class Layer:
    """One numbered layer, drawn with one tool. Create layers with ``Drawing.layer(n)``."""

    def __init__(
        self, drawing: Drawing, number: int, name: str, color: str, width_mm: float
    ) -> None:
        self.drawing = drawing
        self.number = number
        self.name = name
        self.color = color
        self.width_mm = width_mm
        self.paths: list[list[Point]] = []

    # basic shapes

    def polyline(self, points: Iterable[Point], closed: bool = False) -> Layer:
        pts = [(float(x), float(y)) for x, y in points]
        if closed and len(pts) > 2 and pts[0] != pts[-1]:
            pts.append(pts[0])
        if len(pts) < 2:
            return self
        for value in (v for p in pts for v in p):
            if not math.isfinite(value):
                raise DrawingError("a point is not a finite number (nan or inf)")
        self.drawing._add(self, pts)
        return self

    def polygon(self, points: Iterable[Point]) -> Layer:
        return self.polyline(points, closed=True)

    def line(self, x1: float, y1: float, x2: float, y2: float) -> Layer:
        return self.polyline([(x1, y1), (x2, y2)])

    def rect(self, x: float, y: float, width: float, height: float) -> Layer:
        return self.polygon([(x, y), (x + width, y), (x + width, y + height), (x, y + height)])

    def circle(self, cx: float, cy: float, r: float, segments: int | None = None) -> Layer:
        return self.ellipse(cx, cy, r, r, segments=segments)

    def ellipse(
        self,
        cx: float,
        cy: float,
        rx: float,
        ry: float,
        rotation_deg: float = 0,
        segments: int | None = None,
    ) -> Layer:
        n = _segments_for(2 * math.pi * max(abs(rx), abs(ry)), segments)
        pts = [
            (cx + rx * math.cos(2 * math.pi * i / n), cy + ry * math.sin(2 * math.pi * i / n))
            for i in range(n)
        ]
        if rotation_deg:
            pts = rotate(pts, rotation_deg, (cx, cy))
        return self.polygon(pts)

    def arc(
        self,
        cx: float,
        cy: float,
        r: float,
        start_deg: float,
        end_deg: float,
        segments: int | None = None,
    ) -> Layer:
        """Arc from start to end angle (degrees, counter-clockwise from +x as seen on the page)."""
        sweep = end_deg - start_deg
        n = _segments_for(abs(math.radians(sweep)) * abs(r), segments)
        return self.polyline(polar(cx, cy, r, start_deg + sweep * i / n) for i in range(n + 1))

    def curve(
        self,
        f: Callable[[float], Point],
        t0: float,
        t1: float,
        steps: int = 1000,
        closed: bool = False,
    ) -> Layer:
        """Parametric curve: f(t) -> (x, y) for t from t0 to t1, in ``steps`` segments."""
        steps = max(1, min(int(steps), MAX_SEGMENTS * 25))
        return self.polyline(
            (f(t0 + (t1 - t0) * i / steps) for i in range(steps + 1)), closed=closed
        )

    def bezier(
        self, p0: Point, p1: Point, p2: Point, p3: Point, segments: int | None = None
    ) -> Layer:
        """Cubic Bézier curve from p0 to p3 with control points p1 and p2."""
        n = _segments_for(distance(p0, p1) + distance(p1, p2) + distance(p2, p3), segments)

        def point(t: float) -> Point:
            u = 1 - t
            return (
                u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
                u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1],
            )

        return self.polyline(point(i / n) for i in range(n + 1))

    def hatch(
        self,
        polygon: Sequence[Point] | Sequence[Sequence[Point]],
        spacing: float,
        angle_deg: float = 0,
        cross: bool = False,
        outline: bool = False,
    ) -> Layer:
        """Fill a polygon with hatch lines (``cross`` adds a second set at +90°)."""
        for line in hatch_lines(polygon, spacing, angle_deg):
            self.polyline(line)
        if cross:
            for line in hatch_lines(polygon, spacing, angle_deg + 90):
                self.polyline(line)
        if outline:
            for ring in _rings(polygon):
                self.polygon(ring)
        return self


class Drawing:
    """A page of line art. Generator scripts receive one in ``generate(d)``.

    ``d.width`` and ``d.height`` are the page size in mm; ``d.center`` is its middle.
    Layer numbers and their tools come from the project; ``d.layer(1)`` is the first layer.
    """

    def __init__(
        self,
        width: float,
        height: float,
        tools: Sequence[Mapping[str, Any]] = (),
        pause_between_layers: bool = True,
    ) -> None:
        if width <= 0 or height <= 0:
            raise DrawingError("the page needs a positive width and height")
        self.width = float(width)
        self.height = float(height)
        self.pause_between_layers = pause_between_layers
        self._tools = {int(t.get("layer", 1)): t for t in tools}
        self.layers: dict[int, Layer] = {}
        self.clipped = 0  # paths cut at the page edge
        self.points = 0

    @property
    def center(self) -> Point:
        return (self.width / 2, self.height / 2)

    def layer(self, number: int = 1, name: str | None = None) -> Layer:
        """The layer with this number (created on first use); layer 1 is drawn first."""
        number = int(number)
        if number < 1:
            raise DrawingError("layer numbers start at 1")
        if number not in self.layers:
            tool = self._tools.get(number, {})
            label = name or str(tool.get("name") or tool.get("kind") or "")
            self.layers[number] = Layer(
                self,
                number,
                label,
                str(tool.get("color", "#000000")),
                float(tool.get("width_mm", 0.5)),
            )
        elif name:
            self.layers[number].name = name
        return self.layers[number]

    # shortcuts that draw on layer 1

    def polyline(self, points: Iterable[Point], closed: bool = False) -> Layer:
        return self.layer(1).polyline(points, closed)

    def polygon(self, points: Iterable[Point]) -> Layer:
        return self.layer(1).polygon(points)

    def line(self, x1: float, y1: float, x2: float, y2: float) -> Layer:
        return self.layer(1).line(x1, y1, x2, y2)

    def rect(self, x: float, y: float, width: float, height: float) -> Layer:
        return self.layer(1).rect(x, y, width, height)

    def circle(self, cx: float, cy: float, r: float, segments: int | None = None) -> Layer:
        return self.layer(1).circle(cx, cy, r, segments)

    def ellipse(self, *args: Any, **kwargs: Any) -> Layer:
        return self.layer(1).ellipse(*args, **kwargs)

    def arc(self, *args: Any, **kwargs: Any) -> Layer:
        return self.layer(1).arc(*args, **kwargs)

    def curve(self, *args: Any, **kwargs: Any) -> Layer:
        return self.layer(1).curve(*args, **kwargs)

    def bezier(self, *args: Any, **kwargs: Any) -> Layer:
        return self.layer(1).bezier(*args, **kwargs)

    def hatch(self, *args: Any, **kwargs: Any) -> Layer:
        return self.layer(1).hatch(*args, **kwargs)

    def _add(self, layer: Layer, points: list[Point]) -> None:
        inside = all(0 <= x <= self.width and 0 <= y <= self.height for x, y in points)
        pieces = [points] if inside else clip_polyline(points, 0, 0, self.width, self.height)
        if not inside:
            self.clipped += 1
        for piece in pieces:
            self.points += len(piece)
            if self.points > MAX_POINTS:
                raise DrawingError(f"more than {MAX_POINTS} points: simplify the drawing")
            layer.paths.append(piece)

    # output

    def stats(self) -> dict[str, object]:
        layers = []
        for number in sorted(self.layers):
            layer = self.layers[number]
            layers.append(
                {
                    "layer": number,
                    "name": layer.name,
                    "paths": len(layer.paths),
                    "length_mm": round(sum(path_length(p) for p in layer.paths), 1),
                }
            )
        return {
            "layers": layers,
            "paths": sum(len(self.layers[n].paths) for n in self.layers),
            "points": self.points,
            "clipped": self.clipped,
        }

    def to_svg(self) -> str:
        w, h = _fmt(self.width), _fmt(self.height)
        out = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<svg xmlns="http://www.w3.org/2000/svg" '
            'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
            f'width="{w}mm" height="{h}mm" viewBox="0 0 {w} {h}">',
        ]
        first = True
        for number in sorted(self.layers):
            layer = self.layers[number]
            if not layer.paths:
                continue
            # NextDraw layer control: the name starts with the layer number; "!" pauses first.
            pause = "!" if self.pause_between_layers and not first else ""
            label = _escape(f"{pause}{number} {layer.name}".strip())
            out.append(
                f'<g inkscape:groupmode="layer" id="layer{number}" inkscape:label="{label}" '
                f'fill="none" stroke="{_escape(layer.color)}" '
                f'stroke-width="{_fmt(layer.width_mm)}" '
                'stroke-linecap="round" stroke-linejoin="round">'
            )
            for path in layer.paths:
                d = "M" + " L".join(f"{_fmt(x)} {_fmt(y)}" for x, y in path)
                out.append(f'<path d="{d}"/>')
            out.append("</g>")
            first = False
        out.append("</svg>")
        return "\n".join(out) + "\n"
