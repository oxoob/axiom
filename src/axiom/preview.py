"""The artistic preview: a simulated render of a plot SVG, as the plotter would draw it.

Strokes get the real tool width and colour, on a texture for the project's surface, with a
look per tool kind (pen, marker, pencil, chalk, brush pen, brush): translucent media darken
where strokes overlap, pencil and chalk catch the surface grain, brushes have soft edges and
their paint fades as it is used and is fresh after a dip. Dips fall where the reload plan
(`axiom.reload.stretches`) puts them: at path ends, every capacity length (mm drawn per dip)
at most; in document order (a plot reordered by the project's setting may dip elsewhere).
Deterministic: the same SVG, page, surface and tools always give the same PNG.

The SVG is read as the plotter reads it: every drawable element is a stroke, whatever its
fill or stroke attributes; layers are Inkscape layers numbered from 1 (label "1 name").
Transforms are not applied (axiom.draw never writes them).
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import random
import re
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

from lxml import etree
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from axiom.projects.models import Project, Tool
from axiom.projects.store import ProjectNotFound
from axiom.reload import path_length, stretches
from axiom.svg_check import _PARSER, UNIT_MM, parse_length

if TYPE_CHECKING:
    from axiom.projects.store import ProjectStore

RENDERER_VERSION = 2  # 2: dips at path ends, as the reload plan
LONG_SIDE_PX = 1600  # the preview's long side
SUPERSAMPLE = 3  # strokes are drawn at 3× and scaled down: anti-aliasing
FLATTEN_MM = 0.25  # curve segments in path data
MAX_POINTS = 3_000_000
PER_PATH_BUDGET = 30  # page areas of per-stroke compositing; above it, one pass per layer
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
Point = tuple[float, float]

_renders = threading.Semaphore(2)  # renders are CPU and memory heavy: at most two at once


class PreviewError(Exception):
    pass


# --- media and surfaces -----------------------------------------------------------------


@dataclass(frozen=True)
class Medium:
    opacity: float  # coverage of a full stroke
    per_stroke: bool = False  # translucent: every stroke composites on its own (overlaps darken)
    soft: float = 0.0  # edge blur, as a share of the stroke width
    grain: float = 0.0  # 0..1: how much the surface texture breaks up the stroke
    fades: bool = False  # paint fades over the tool's capacity, fresh after a dip
    faded: float = 1.0  # coverage at the end of a dip
    over: bool = False  # opaque: covers what is below instead of multiplying (chalk)


MEDIA = {
    "pen": Medium(opacity=0.96, grain=0.05),
    "marker": Medium(opacity=0.6, per_stroke=True, soft=0.05),
    "pencil": Medium(opacity=0.7, soft=0.05, grain=0.8),
    "chalk": Medium(opacity=0.9, soft=0.08, grain=0.9, over=True),
    "brush pen": Medium(
        opacity=0.88, per_stroke=True, soft=0.08, grain=0.15, fades=True, faded=0.5
    ),
    "brush": Medium(opacity=0.78, per_stroke=True, soft=0.05, grain=0.35, fades=True, faded=0.25),
}


def medium_for(kind: str) -> Medium:
    kind = kind.lower()
    for words, name in (
        (("brush pen", "brushpen"), "brush pen"),
        (("brush",), "brush"),
        (("pencil", "graphite"), "pencil"),
        (("marker", "felt", "highlighter"), "marker"),
        (("chalk", "pastel", "crayon", "charcoal"), "chalk"),
    ):
        if any(w in kind for w in words):
            return MEDIA[name]
    return MEDIA["pen"]


@dataclass(frozen=True)
class Surface:
    name: str
    color: tuple[int, int, int]
    amplitude: float  # colour variation of the texture, in levels


SURFACES = {
    "paper": Surface("paper", (248, 246, 240), 5),
    "watercolour paper": Surface("watercolour paper", (247, 243, 233), 6),
    "card": Surface("card", (244, 241, 234), 3),
    "canvas": Surface("canvas", (238, 232, 218), 16),
    "wood": Surface("wood", (214, 182, 138), 30),
}


def surface_for(name: str) -> Surface:
    name = name.lower()
    for words, key in (
        (("watercolour", "watercolor", "cold press", "rough"), "watercolour paper"),
        (("canvas", "linen"), "canvas"),
        (("wood", "plywood", "mdf"), "wood"),
        (("card", "bristol", "board"), "card"),
    ):
        if any(w in name for w in words):
            return SURFACES[key]
    return SURFACES["paper"]


def _noise(rng: random.Random, size: tuple[int, int], cell: tuple[float, float]) -> Image.Image:
    """Smooth value noise ("L", around 128) with features of `cell` pixels (x, y)."""
    w, h = size
    cw = max(2, math.ceil(w / max(cell[0], 1))) + 1
    ch = max(2, math.ceil(h / max(cell[1], 1))) + 1
    small = Image.frombytes("L", (cw, ch), rng.randbytes(cw * ch))
    return small.resize(size, Image.Resampling.BICUBIC)


def surface_height(surface: Surface, size: tuple[int, int], px_per_mm: float) -> Image.Image:
    """The surface texture as a height map ("L", 0..255): its tooth, weave or grain."""
    rng = random.Random(f"{surface.name}:{size}:{px_per_mm:.4f}")  # deterministic

    def mm(a: float, b: float | None = None) -> tuple[float, float]:
        return (a * px_per_mm, (a if b is None else b) * px_per_mm)

    fine = _noise(rng, size, mm(0.12))
    if surface.name == "watercolour paper":
        height = Image.blend(_noise(rng, size, mm(0.5)), _noise(rng, size, mm(1.2)), 0.5)
        height = Image.blend(height, fine, 0.1)
    elif surface.name == "canvas":
        period = max(3.0, 0.9 * px_per_mm)
        w, h = size
        cols = bytes(int(128 + 110 * math.sin(2 * math.pi * x / period)) for x in range(w))
        rows = bytes(int(128 + 110 * math.sin(2 * math.pi * y / period)) for y in range(h))
        warp = Image.frombytes("L", (w, 1), cols).resize(size, Image.Resampling.NEAREST)
        weft = Image.frombytes("L", (1, h), rows).resize(size, Image.Resampling.NEAREST)
        height = Image.blend(Image.blend(warp, weft, 0.5), _noise(rng, size, mm(0.4)), 0.35)
    elif surface.name == "wood":
        streaks = _noise(rng, size, mm(60, 0.7))
        height = Image.blend(Image.blend(streaks, _noise(rng, size, mm(25, 4)), 0.4), fine, 0.15)
    elif surface.name == "card":
        height = fine
    else:
        height = Image.blend(fine, _noise(rng, size, mm(0.8)), 0.45)
    return ImageOps.autocontrast(height, cutoff=1)


def surface_image(surface: Surface, height: Image.Image) -> Image.Image:
    def lut(base: int) -> list[int]:
        return [
            max(0, min(255, round(base + surface.amplitude * (v - 128) / 128))) for v in range(256)
        ]

    return Image.merge("RGB", [height.point(lut(c)) for c in surface.color])


# --- reading the SVG --------------------------------------------------------------------

_CMD_RE = re.compile(r"([MmLlHhVvCcSsQqTtAaZz])([^MmLlHhVvCcSsQqTtAaZz]*)")
_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_LAYER_RE = re.compile(r"^\s*!?\s*(\d+)")
_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}


@dataclass
class Stroke:
    layer: int
    points: list[Point]  # mm, page coordinates
    color: str | None = None  # from the SVG, used when the layer has no tool
    width_mm: float | None = None


def _local(tag: object) -> str:
    return tag.split("}", 1)[1] if isinstance(tag, str) and "}" in tag else str(tag)


def _floats(text: str | None) -> list[float]:
    return [float(n) for n in _NUM_RE.findall(text or "")]


def _style(element: etree._Element) -> dict[str, str]:
    style = {k: v for k, v in element.attrib.items() if k in ("stroke", "stroke-width", "display")}
    for part in (element.get("style") or "").split(";"):
        key, _, value = part.partition(":")
        if key.strip() in ("stroke", "stroke-width", "display"):
            style[key.strip()] = value.strip()
    return style


def _cubic(p0: Point, p1: Point, p2: Point, p3: Point, scale: float) -> list[Point]:
    rough = math.dist(p0, p1) + math.dist(p1, p2) + math.dist(p2, p3)
    n = max(2, min(200, math.ceil(rough * scale / FLATTEN_MM)))
    out = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append(
            (
                u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
                u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1],
            )
        )
    return out


def _quad(p0: Point, p1: Point, p2: Point, scale: float) -> list[Point]:
    c1 = (p0[0] + 2 / 3 * (p1[0] - p0[0]), p0[1] + 2 / 3 * (p1[1] - p0[1]))
    c2 = (p2[0] + 2 / 3 * (p1[0] - p2[0]), p2[1] + 2 / 3 * (p1[1] - p2[1]))
    return _cubic(p0, c1, c2, p2, scale)


def _arc(p0: Point, args: list[float], scale: float) -> list[Point]:
    """SVG elliptical arc to points (endpoint to centre parameterisation, SVG spec F.6.5)."""
    rx, ry, rotation, large, sweep, x, y = args
    rx, ry = abs(rx), abs(ry)
    if rx == 0 or ry == 0 or (x, y) == p0:
        return [(x, y)]
    phi = math.radians(rotation)
    cos, sin = math.cos(phi), math.sin(phi)
    dx, dy = (p0[0] - x) / 2, (p0[1] - y) / 2
    x1, y1 = cos * dx + sin * dy, -sin * dx + cos * dy
    grow = x1 * x1 / (rx * rx) + y1 * y1 / (ry * ry)
    if grow > 1:
        rx, ry = rx * math.sqrt(grow), ry * math.sqrt(grow)
    num = rx * rx * ry * ry - rx * rx * y1 * y1 - ry * ry * x1 * x1
    den = rx * rx * y1 * y1 + ry * ry * x1 * x1
    factor = math.sqrt(max(0.0, num / den)) * (-1 if bool(large) == bool(sweep) else 1)
    cx1, cy1 = factor * rx * y1 / ry, -factor * ry * x1 / rx
    cx = cos * cx1 - sin * cy1 + (p0[0] + x) / 2
    cy = sin * cx1 + cos * cy1 + (p0[1] + y) / 2
    start = math.atan2((y1 - cy1) / ry, (x1 - cx1) / rx)
    delta = math.atan2((-y1 - cy1) / ry, (-x1 - cx1) / rx) - start
    if sweep and delta < 0:
        delta += math.tau
    elif not sweep and delta > 0:
        delta -= math.tau
    n = max(2, min(400, math.ceil(abs(delta) * max(rx, ry) * scale / FLATTEN_MM)))
    out = []
    for i in range(1, n + 1):
        a = start + delta * i / n
        ex, ey = rx * math.cos(a), ry * math.sin(a)
        out.append((cos * ex - sin * ey + cx, sin * ex + cos * ey + cy))
    out[-1] = (x, y)
    return out


def path_points(d: str, scale: float = 1.0) -> list[list[Point]]:
    """Path data to polylines (user units); curves and arcs flattened."""
    lines: list[list[Point]] = []
    current: list[Point] = []
    pos: Point = (0.0, 0.0)
    start: Point = (0.0, 0.0)
    last_ctrl: Point | None = None
    last_cmd = ""
    for cmd, body in _CMD_RE.findall(d):
        upper = cmd.upper()
        rel = cmd != upper
        nums = _floats(body)
        size = _ARGS[upper]
        groups = [nums[i : i + size] for i in range(0, len(nums), size)] if size else [[]]
        for index, args in enumerate(groups):
            if len(args) < size:
                break
            op = upper if not (upper == "M" and index > 0) else "L"  # extra M pairs are L
            ox, oy = pos if rel else (0.0, 0.0)
            if op == "M":
                if len(current) > 1:
                    lines.append(current)
                pos = start = (args[0] + ox, args[1] + oy)
                current = [pos]
            elif op == "Z":
                if current:
                    current.append(start)
                    lines.append(current)
                current, pos = [start], start
            else:
                if not current:
                    current = [pos]
                if op == "L":
                    pos = (args[0] + ox, args[1] + oy)
                    current.append(pos)
                elif op == "H":
                    pos = (args[0] + (pos[0] if rel else 0), pos[1])
                    current.append(pos)
                elif op == "V":
                    pos = (pos[0], args[0] + (pos[1] if rel else 0))
                    current.append(pos)
                elif op in ("C", "S"):
                    if op == "C":
                        c1 = (args[0] + ox, args[1] + oy)
                        rest = args[2:]
                    else:
                        reflect = last_ctrl if last_cmd in ("C", "S") else None
                        c1 = (2 * pos[0] - reflect[0], 2 * pos[1] - reflect[1]) if reflect else pos
                        rest = args
                    c2 = (rest[0] + ox, rest[1] + oy)
                    end = (rest[2] + ox, rest[3] + oy)
                    current.extend(_cubic(pos, c1, c2, end, scale))
                    last_ctrl, pos = c2, end
                elif op in ("Q", "T"):
                    if op == "Q":
                        c = (args[0] + ox, args[1] + oy)
                        end = (args[2] + ox, args[3] + oy)
                    else:
                        reflect = last_ctrl if last_cmd in ("Q", "T") else None
                        c = (2 * pos[0] - reflect[0], 2 * pos[1] - reflect[1]) if reflect else pos
                        end = (args[0] + ox, args[1] + oy)
                    current.extend(_quad(pos, c, end, scale))
                    last_ctrl, pos = c, end
                elif op == "A":
                    end_args = [*args[:5], args[5] + ox, args[6] + oy]
                    current.extend(_arc(pos, end_args, scale))
                    pos = (end_args[5], end_args[6])
            last_cmd = op
    if len(current) > 1:
        lines.append(current)
    return lines


def _shape_points(element: etree._Element, tag: str, scale: float) -> list[list[Point]]:
    def num(name: str) -> float:
        values = _floats(element.get(name))
        return values[0] if values else 0.0

    if tag == "path":
        return path_points(element.get("d") or "", scale)
    if tag == "line":
        return [[(num("x1"), num("y1")), (num("x2"), num("y2"))]]
    if tag in ("polyline", "polygon"):
        values = _floats(element.get("points"))
        points = list(zip(values[0::2], values[1::2], strict=False))
        if tag == "polygon" and points:
            points.append(points[0])
        return [points] if len(points) > 1 else []
    if tag == "rect":
        x, y, w, h = num("x"), num("y"), num("width"), num("height")
        return [[(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]] if w and h else []
    if tag in ("circle", "ellipse"):
        cx, cy = num("cx"), num("cy")
        rx = num("r") if tag == "circle" else num("rx")
        ry = num("r") if tag == "circle" else num("ry")
        if rx <= 0 or ry <= 0:
            return []
        n = max(16, min(720, math.ceil(math.tau * max(rx, ry) * scale / FLATTEN_MM)))
        return [
            [(cx + rx * math.cos(math.tau * i / n), cy + ry * math.sin(math.tau * i / n))
             for i in range(n + 1)]
        ]  # fmt: skip
    return []


def read_strokes(svg: str) -> tuple[float, float, list[Stroke]]:
    """The SVG's page size in mm and its strokes in plot order, in mm."""
    try:
        root = etree.fromstring(svg.encode(), _PARSER)
    except etree.XMLSyntaxError as exc:
        raise PreviewError(f"the SVG is not well-formed: {exc}") from None
    if _local(root.tag) != "svg":
        raise PreviewError("not an SVG document")
    view = _floats(root.get("viewBox"))
    width = parse_length(root.get("width") or "")
    height = parse_length(root.get("height") or "")
    if len(view) == 4 and view[2] > 0 and view[3] > 0:
        vx, vy, vw, vh = view
        width_mm = width[0] if width else vw
        height_mm = height[0] if height else vh
    elif width and height:  # no viewBox: a user unit is a CSS pixel
        width_mm, height_mm = width[0], height[0]
        vx, vy = 0.0, 0.0
        vw, vh = width_mm / UNIT_MM["px"], height_mm / UNIT_MM["px"]
    else:
        raise PreviewError("the SVG has no size")
    sx, sy = width_mm / vw, height_mm / vh
    scale = (sx + sy) / 2

    strokes: list[Stroke] = []
    count = 0

    def visit(element: etree._Element, layer: int, inherited: dict[str, str]) -> None:
        nonlocal count
        tag = _local(element.tag)
        if not isinstance(element.tag, str) or tag in ("defs", "metadata", "title", "desc"):
            return
        style = {**inherited, **_style(element)}
        if style.get("display") == "none":
            return
        if tag == "g" and element.get(f"{{{INKSCAPE_NS}}}groupmode") == "layer":
            label = element.get(f"{{{INKSCAPE_NS}}}label") or ""
            match = _LAYER_RE.match(label) or re.match(r"layer(\d+)$", element.get("id") or "")
            if match:
                layer = int(match.group(1))
        for points in _shape_points(element, tag, scale):
            mm = [((x - vx) * sx, (y - vy) * sy) for x, y in points]
            count += len(mm)
            if count > MAX_POINTS:
                raise PreviewError(f"more than {MAX_POINTS:,} points")
            width_values = _floats(style.get("stroke-width"))
            strokes.append(
                Stroke(
                    layer,
                    mm,
                    style.get("stroke") if style.get("stroke") not in (None, "none") else None,
                    width_values[0] * scale if width_values else None,
                )
            )
        for child in element:
            visit(child, layer, style)

    visit(root, 1, {})
    return width_mm, height_mm, strokes


# --- rendering --------------------------------------------------------------------------


def preview_key(project: Project) -> str:
    """Changes whenever something the preview depends on changes (page, surface, tools)."""
    data = {
        "renderer": RENDERER_VERSION,
        "long_side": LONG_SIDE_PX,
        "size": project.size.model_dump(mode="json"),
        "surface": project.surface,
        "tools": [
            [t.layer, t.kind, t.width_mm, t.color, t.capacity_mm]
            for t in sorted(project.tools, key=lambda t: t.layer)
        ],
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def _rgb(color: str | None) -> tuple[int, int, int]:
    if color and re.fullmatch(r"#[0-9a-fA-F]{3}", color):
        color = "#" + "".join(c * 2 for c in color[1:])
    if color and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        return (int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16))
    return (17, 17, 17)


def _pieces(
    points: list[Point], drawn: float, capacity: float | None, medium: Medium
) -> Iterator[tuple[list[Point], float]]:
    """Split a stroke where its paint fades: (points, coverage factor) pieces.

    `drawn` is the distance the tool has drawn since its last dip (at most the capacity)."""
    if not (medium.fades and capacity):
        yield points, 1.0
        return
    step = max(1.0, capacity / 48)

    def factor(distance: float) -> float:
        phase = min(1.0, distance / capacity)
        return 1 - (1 - medium.faded) * phase**0.8

    piece = [points[0]]
    piece_start = position = drawn
    for a, b in pairwise(points):
        seg = math.dist(a, b)
        while seg > 0 and position + seg >= piece_start + step:
            t = (piece_start + step - position) / seg
            cut = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            piece.append(cut)
            yield piece, factor(piece_start)
            piece_start += step
            position += seg * t
            seg -= seg * t
            a, piece = cut, [cut]
        piece.append(b)
        position += seg
    if len(piece) > 1:
        yield piece, factor(piece_start)


def _layer_pieces(layer: _Layer) -> list[list[tuple[list[Point], float]]]:
    """Each stroke's pieces with their coverage, the paint fresh after every dip."""
    if not (layer.medium.fades and layer.capacity):
        return [[(points, 1.0)] for points in layer.strokes]
    per_stroke: list[list[tuple[list[Point], float]]] = [[] for _ in layer.strokes]
    for stretch in stretches(layer.strokes, layer.capacity):
        drawn = 0.0
        for index, points in stretch:
            per_stroke[index].extend(_pieces(points, drawn, layer.capacity, layer.medium))
            drawn += path_length(points)
    return per_stroke


def _draw_piece(
    draw: ImageDraw.ImageDraw, points: list[Point], width_px: float, value: float
) -> None:
    """One stroke piece on a mask: round joins and caps, thin lines as partial coverage."""
    width = max(1, round(width_px))
    fill = max(1, round(255 * value * min(1.0, width_px)))
    if len(points) == 1 or all(p == points[0] for p in points):
        r = max(width_px / 2, 0.5)
        x, y = points[0]
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)
        return
    draw.line(points, fill=fill, width=width, joint="curve" if width > 2 else None)
    if width > 2:
        r = width_px / 2
        for x, y in (points[0], points[-1]):
            draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)


@dataclass
class _Layer:
    color: tuple[int, int, int]
    width_mm: float
    medium: Medium
    capacity: float | None
    strokes: list[list[Point]]


def _layers(strokes: list[Stroke], tools: dict[int, Tool]) -> list[_Layer]:
    layers: dict[int, _Layer] = {}
    for stroke in strokes:
        layer = layers.get(stroke.layer)
        if layer is None:
            tool = tools.get(stroke.layer)
            layer = layers[stroke.layer] = (
                _Layer(_rgb(tool.color), tool.width_mm, medium_for(tool.kind), tool.capacity_mm, [])
                if tool
                else _Layer(_rgb(stroke.color), stroke.width_mm or 0.5, MEDIA["pen"], None, [])
            )
        layer.strokes.append(stroke.points)
    return [layers[n] for n in sorted(layers)]  # layer 1 first (bottom)


class _Canvas:
    def __init__(self, page: Image.Image, grain_source: Image.Image, scale: float) -> None:
        self.page = page
        self.grain_source = grain_source
        self.scale = scale  # px per mm (output)

    def mask(
        self,
        layer: _Layer,
        strokes: Iterable[tuple[list[Point], float]],
        box: tuple[int, int, int, int],
    ) -> Image.Image:
        """Coverage ("L", output size of `box`) of stroke pieces with their factors."""
        x0, y0, x1, y1 = box
        ss = SUPERSAMPLE
        big = Image.new("L", ((x1 - x0) * ss, (y1 - y0) * ss), 0)
        draw = ImageDraw.Draw(big)
        k = self.scale * ss
        width_px = layer.width_mm * k
        for points, value in strokes:
            px = [(x * k - x0 * ss, y * k - y0 * ss) for x, y in points]
            _draw_piece(draw, px, width_px, value)
        mask = big.reduce(ss)
        medium = layer.medium
        blur = medium.soft * layer.width_mm * self.scale
        if blur >= 0.3:
            mask = mask.filter(ImageFilter.GaussianBlur(blur))
        if medium.grain:
            g = medium.grain
            grain = self.grain_source.crop(box).point(
                [round(255 * (1 - g * (1 - v / 255))) for v in range(256)]
            )
            mask = ImageChops.multiply(mask, grain)
        if medium.opacity < 1:
            mask = mask.point([round(v * medium.opacity) for v in range(256)])
        return mask

    def apply(self, layer: _Layer, mask: Image.Image, box: tuple[int, int, int, int]) -> None:
        region = self.page.crop(box)
        ink = Image.new("RGB", region.size, layer.color)
        if layer.medium.over:
            region = Image.composite(ink, region, mask)
        else:
            region = ImageChops.multiply(
                region, Image.composite(ink, Image.new("RGB", region.size, "white"), mask)
            )
        self.page.paste(region, box[:2])


def _box(
    points: list[Point], pad: float, scale: float, size: tuple[int, int]
) -> tuple[int, int, int, int] | None:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0 = max(0, math.floor(min(xs) * scale - pad))
    y0 = max(0, math.floor(min(ys) * scale - pad))
    x1 = min(size[0], math.ceil(max(xs) * scale + pad))
    y1 = min(size[1], math.ceil(max(ys) * scale + pad))
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def render_preview(svg: str, project: Project, long_side_px: int = LONG_SIDE_PX) -> bytes:
    """The preview PNG of a plot SVG on the project's page, surface and tools."""
    _, _, strokes = read_strokes(svg)
    width_mm, height_mm = project.size.width_mm, project.size.height_mm
    scale = long_side_px / max(width_mm, height_mm)
    size = (max(1, round(width_mm * scale)), max(1, round(height_mm * scale)))
    with _renders:
        surface = surface_for(project.surface)
        height = surface_height(surface, size, scale)
        fine = _noise(random.Random("grain"), size, (0.1 * scale, 0.1 * scale))
        canvas = _Canvas(surface_image(surface, height), Image.blend(height, fine, 0.5), scale)
        page_box = (0, 0, *size)
        for layer in _layers(strokes, {t.layer: t for t in project.tools}):
            pad = layer.width_mm * scale * (1 + 3 * layer.medium.soft) + 2
            pieces: list[tuple[list[Point], float]] = []
            per_stroke: list[list[tuple[list[Point], float]]] = []
            for parts in _layer_pieces(layer):
                pieces.extend(parts)
                per_stroke.append(parts)
            boxes = [_box(points, pad, scale, size) for points in layer.strokes]
            area = sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes if b)
            if layer.medium.per_stroke and area <= PER_PATH_BUDGET * size[0] * size[1]:
                for box, parts in zip(boxes, per_stroke, strict=True):
                    if box:
                        canvas.apply(layer, canvas.mask(layer, parts, box), box)
            else:
                canvas.apply(layer, canvas.mask(layer, pieces, page_box), page_box)
        out = io.BytesIO()
        canvas.page.save(out, "PNG", compress_level=6)
    return out.getvalue()


def ensure_preview(store: ProjectStore, slug: str, number: int) -> Path:
    """The iteration's preview, rendered first when it is missing or out of date."""
    project = store.get(slug)
    iteration = store.iteration(slug, number)
    key = preview_key(project)
    if iteration.has_preview and iteration.preview_key == key:
        return store.iteration_file(slug, number, "preview")
    svg = store.iteration_file(slug, number, "svg").read_text()  # IterationNotFound without
    store.set_preview(slug, number, render_preview(svg, project), key)
    return store.iteration_file(slug, number, "preview")


def ensure_thumbnail(store: ProjectStore, slug: str) -> Path:
    """The final artwork's thumbnail: the final iteration's preview, brought up to date."""
    project = store.get(slug)
    if project.final_iteration is None:
        return store.final_file(slug, "thumbnail")  # ProjectNotFound: no final artwork
    preview = ensure_preview(store, slug, project.final_iteration)
    try:
        return store.final_file(slug, "thumbnail")
    except ProjectNotFound:  # finalized before the preview existed
        store.set_preview(slug, project.final_iteration, preview.read_bytes(), preview_key(project))
        return store.final_file(slug, "thumbnail")


def scaled_png(path: Path, width: int) -> bytes:
    """A smaller copy of a preview, `width` pixels wide (for cards and lists)."""
    with Image.open(path) as image:
        if width >= image.width:
            return path.read_bytes()
        height = max(1, round(image.height * width / image.width))
        small = image.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    small.save(out, "PNG", compress_level=6)
    return out.getvalue()
