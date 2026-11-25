"""Paint reloading (phase 4): compile an artwork into a plot that visits the special areas.

A tool with a capacity (mm of drawing per dip) is reloaded from its layer's paint well. The
NextDraw library has no dipping, but its layer names can set the pen-down height per layer
(`+h`), so a reload plot is compiled into an ordinary plot SVG, in plot order:

    [!] water → rag → paint → stretch 1 → paint → stretch 2 → … (per reload layer)

Each visit to a special area is a layer of its own, lowered to the area's dip depth, with a
short motion there (a circle in paint, a swirl in water, a wipe across the rag). Pause,
resume, progress and the estimate then work as for any plot.

The artwork's geometry comes from the library's own plot digest (flattened, rotated for a
portrait page, reordered by the project's setting), so stretches are measured on exactly
what the plotter draws. Every compiled layer keeps that order (`+g4`). The compiled SVG has
the machine's travel as its page, so special areas beside the paper are inside it; artwork
and areas share one frame: millimetres from home, x along the long side.

Reloads happen at path ends: before a path that would run past the capacity, the brush is
reloaded. A path longer than the capacity is split mid-stroke, every capacity length.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any
from xml.sax.saxutils import quoteattr

from lxml import etree

from axiom.plotter.base import PlotOptions
from axiom.plotter.models import ModelInfo
from axiom.projects.models import Project, SpecialArea, Tool

INCH_MM = 25.4
EPSILON_MM = 1e-6
EDGE_MARGIN_MM = 5.0  # an area closer to the edge of travel than this gets a warning
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
SVG_NS = "http://www.w3.org/2000/svg"
DIGEST_ROOT = "__digest-root__"  # the digest's layer for paths outside any layer

Point = tuple[float, float]
Line = list[Point]

_LABEL_RE = re.compile(r"^(!?)(\d*)(.*)$", re.S)
_PROPS_RE = re.compile(r"^((?:\+[hsdmg]\d+)*)(.*)$", re.I | re.S)  # layer properties, text
_REORDER_RE = re.compile(r"\+g\d+", re.I)
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)


class ReloadError(Exception):
    """The artwork could not be read for a reload plan."""


# --- stretches --------------------------------------------------------------------------


def path_length(points: Sequence[Point]) -> float:
    return sum(math.dist(a, b) for a, b in pairwise(points))


def _split(line: Line, capacity: float) -> list[Line]:
    """Cut a line every `capacity` of length."""
    chunks: list[Line] = []
    chunk, used = [line[0]], 0.0
    for a, b in pairwise(line):
        seg = math.dist(a, b)
        while seg > 0 and used + seg > capacity + EPSILON_MM:
            t = (capacity - used) / seg
            cut = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            chunk.append(cut)
            chunks.append(chunk)
            chunk, used = [cut], 0.0
            seg -= seg * t
            a = cut
        chunk.append(b)
        used += seg
    if len(chunk) > 1 and path_length(chunk) > EPSILON_MM:
        chunks.append(chunk)
    return chunks


def stretches(lines: Sequence[Line], capacity: float) -> list[list[tuple[int, Line]]]:
    """Group a layer's lines (in plot order) into stretches, each drawn on one dip.

    Each item is (index of the source line, points): a line longer than the capacity is
    split, so several items can come from one line."""
    result: list[list[tuple[int, Line]]] = []
    current: list[tuple[int, Line]] = []
    used = 0.0
    for index, line in enumerate(lines):
        if len(line) < 2:
            continue
        length = path_length(line)
        if current and used + length > capacity + EPSILON_MM:
            result.append(current)
            current, used = [], 0.0
        if length <= capacity + EPSILON_MM:
            current.append((index, line))
            used += length
            continue
        chunks = _split(line, capacity)  # current is empty here: a long line starts fresh
        for chunk in chunks[:-1]:
            result.append([(index, chunk)])
        current, used = [(index, chunks[-1])], path_length(chunks[-1])
    if current:
        result.append(current)
    return result


# --- the artwork, as the plotter draws it -----------------------------------------------


@dataclass
class DigestLayer:
    label: str  # the library's composed layer name, e.g. "!2+s20" (text dropped)
    number: int  # layer number (1 when the layer has none, as in the preview)
    pause: bool
    lines: list[Line]


def read_digest(svg: str, options: PlotOptions) -> tuple[float, float, list[DigestLayer]]:
    """The artwork's page (mm, after any auto-rotation) and its layers in plot order."""
    from nextdraw import NextDraw

    nd = NextDraw(user_message_fun=lambda _text: None)
    nd.plot_setup(svg)
    nd.options.model = options.model
    nd.options.preview = True
    nd.options.rendering = False
    nd.options.digest = 2  # the plot digest only: no plot, no preview
    if options.reordering is not None:
        nd.options.reordering = options.reordering
    output = nd.plot_run(True)
    if not output:
        raise ReloadError("the plotter library could not read the SVG")
    try:
        root = etree.fromstring(output.encode(), _PARSER)
    except etree.XMLSyntaxError as exc:
        raise ReloadError(f"the plot digest is not readable: {exc}") from None
    width = _inches(root.get("width"))
    height = _inches(root.get("height"))
    layers: list[DigestLayer] = []
    for group in root.iter(f"{{{SVG_NS}}}g"):
        if group.get(f"{{{INKSCAPE_NS}}}groupmode") != "layer":
            continue
        label = group.get(f"{{{INKSCAPE_NS}}}label") or ""
        lines = [
            _points(polyline.get("points") or "")
            for polyline in group.iter(f"{{{SVG_NS}}}polyline")
        ]
        lines = [line for line in lines if len(line) > 1]
        if not lines:
            continue
        if label == DIGEST_ROOT:
            label = ""
        pause, number, _rest = _label_parts(label)
        layers.append(DigestLayer(label, int(number) if number else 1, bool(pause), lines))
    return width, height, layers


def _label_parts(label: str) -> tuple[str, str, str]:
    """(pause "!" or "", layer number or "", the rest) of a layer name."""
    match = _LABEL_RE.match(label)
    assert match is not None  # every part is optional
    pause, number, rest = match.groups()
    return pause, number, rest


def _inches(value: str | None) -> float:
    if not value or not value.endswith("in"):
        raise ReloadError(f"unexpected page size in the plot digest: {value!r}")
    return float(value[:-2]) * INCH_MM


def _points(text: str) -> Line:
    numbers = [float(n) for n in re.split(r"[\s,]+", text.strip()) if n]
    return [(numbers[i] * INCH_MM, numbers[i + 1] * INCH_MM) for i in range(0, len(numbers) - 1, 2)]


# --- visits to special areas ------------------------------------------------------------


def _circle(x: float, y: float, radius: float, turns: int = 1, steps: int = 24) -> Line:
    return [
        (
            x + radius * math.cos(math.tau * i / steps),
            y + radius * math.sin(math.tau * i / steps),
        )
        for i in range(steps * turns + 1)
    ]


def visit_motion(area: SpecialArea) -> Line:
    """The pen-down motion at an area: a circle in paint, a swirl in water, a rag wipe."""
    assert area.x_mm is not None and area.y_mm is not None
    x, y = area.x_mm, area.y_mm
    match area.kind:
        case "water":
            return _circle(x, y, 4.0, turns=3)
        case "rag":
            return [(x - 8, y - 2), (x + 8, y - 2), (x - 8, y + 2), (x + 8, y + 2)]
        case _:
            return _circle(x, y, 2.0)


def paint_area(tool: Tool, areas: Sequence[SpecialArea]) -> SpecialArea | None:
    """The tool's paint well: the one it names, or the project's only paint area."""
    paints = [a for a in areas if a.kind == "paint"]
    if tool.paint_area:
        return next((a for a in paints if a.name == tool.paint_area), None)
    return paints[0] if len(paints) == 1 else None


def _first(areas: Sequence[SpecialArea], kind: str) -> SpecialArea | None:
    return next((a for a in areas if a.kind == kind), None)


# --- the plan ---------------------------------------------------------------------------


@dataclass
class LayerPlan:
    layer: int
    tool: str  # the tool's description, e.g. "brush Kolinsky 6"
    capacity_mm: float | None
    area: str | None  # its paint well
    drawn_mm: float
    dips: int = 0  # paint dips (one per stretch)
    rinsed: bool = False  # water and/or rag before the first dip

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "tool": self.tool,
            "capacity_mm": self.capacity_mm,
            "area": self.area,
            "drawn_mm": round(self.drawn_mm, 1),
            "dips": self.dips,
            "rinsed": self.rinsed,
        }


@dataclass
class ReloadPlan:
    svg: str | None  # the compiled plot; None when there are problems
    layers: list[LayerPlan] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # block the plot
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems and self.svg is not None

    @property
    def dips(self) -> int:
        return sum(layer.dips for layer in self.layers)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "dips": self.dips,
            "layers": [layer.to_dict() for layer in self.layers if layer.capacity_mm],
            "problems": self.problems,
            "warnings": self.warnings,
        }


def needs_reload(project: Project) -> bool:
    """True when a tool has a capacity: its plots reload paint."""
    return any(tool.capacity_mm for tool in project.tools)


def _tool_name(tool: Tool) -> str:
    return " ".join(part for part in (tool.kind, tool.name) if part)


def _area_problems(area: SpecialArea, machine: ModelInfo) -> tuple[list[str], list[str]]:
    if area.x_mm is None or area.y_mm is None:
        return [f'"{area.name}" has no position yet: teach it on the Plot Dashboard.'], []
    x, y = area.x_mm, area.y_mm
    if not (0 <= x <= machine.travel_x_mm and 0 <= y <= machine.travel_y_mm):
        return [
            f'"{area.name}" at {x:.1f}, {y:.1f} mm is outside the plotter\'s travel '
            f"({machine.travel_x_mm:.0f} × {machine.travel_y_mm:.0f} mm)."
        ], []
    near = min(x, y, machine.travel_x_mm - x, machine.travel_y_mm - y)
    if near < EDGE_MARGIN_MM:
        return [], [
            f'"{area.name}" is {near:.1f} mm from the edge of travel: its motion may be cut off.'
        ]
    return [], []


class _Writer:
    """Builds the compiled SVG's layers."""

    def __init__(self) -> None:
        self.parts: list[str] = []

    def layer(self, label: str, lines: Sequence[Line]) -> None:
        polylines = "".join(
            f'<polyline points="{" ".join(f"{x:.3f},{y:.3f}" for x, y in line)}"/>'
            for line in lines
        )
        self.parts.append(
            f'<g inkscape:groupmode="layer" inkscape:label={quoteattr(label)}>{polylines}</g>'
        )

    def svg(self, width_mm: float, height_mm: float) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="{SVG_NS}" xmlns:inkscape="{INKSCAPE_NS}" '
            f'width="{width_mm:.3f}mm" height="{height_mm:.3f}mm" '
            f'viewBox="0 0 {width_mm:.3f} {height_mm:.3f}" '
            'fill="none" stroke="#000" stroke-width="0.5">\n' + "\n".join(self.parts) + "\n</svg>\n"
        )


def _props(label: str, *, pause: bool) -> str:
    """A digest label for a compiled layer: its pause only if asked, its order kept."""
    _pause, number, rest = _label_parts(label)
    match = _PROPS_RE.match(rest)
    assert match is not None
    props, text = match.groups()
    props = _REORDER_RE.sub("", props)
    return f"{'!' if pause else ''}{number or 1}{props}+g4{text}"


def _visit_label(number: int, area: SpecialArea, *, pause: bool) -> str:
    depth = f"+h{area.dip_depth}" if area.dip_depth is not None else ""
    return f"{'!' if pause else ''}{number}{depth}+g4 {area.kind} {area.name}"


def plan_reload(svg: str, project: Project, options: PlotOptions, machine: ModelInfo) -> ReloadPlan:
    """Compile the artwork into a plot with reloads from the project's special areas."""
    plan = ReloadPlan(svg=None)
    if machine.travel_y_mm > machine.travel_x_mm:
        plan.problems.append("Reload plots need a plotter whose x travel is the longer side.")
        return plan
    tools = {tool.layer: tool for tool in project.tools}
    areas = project.special_areas
    page_w, page_h, layers = read_digest(svg, options)

    reload_layers = {
        layer.number
        for layer in layers
        if (tool := tools.get(layer.number)) is not None and tool.capacity_mm
    }
    used_areas: list[SpecialArea] = []
    for number in sorted(reload_layers):
        tool = tools[number]
        well = paint_area(tool, areas)
        if well is None:
            plan.problems.append(
                f"Layer {number} ({_tool_name(tool)}) has a capacity but no paint well: "
                + (
                    f'there is no paint area named "{tool.paint_area}".'
                    if tool.paint_area
                    else "choose one for its tool on the project page."
                )
            )
        elif well not in used_areas:
            used_areas.append(well)
    water, rag = _first(areas, "water"), _first(areas, "rag")
    if reload_layers:
        missing = [kind for kind, area in (("water", water), ("rag", rag)) if area is None]
        if missing:
            plan.warnings.append(
                f"No {' or '.join(missing)} area: the brush is not "
                + ("rinsed" if "water" in missing else "blotted")
                + " before each colour."
            )
        used_areas += [area for area in (water, rag) if area is not None]
    for area in used_areas:
        problems, warnings = _area_problems(area, machine)
        plan.problems += problems
        plan.warnings += warnings
        if (
            area.x_mm is not None
            and area.y_mm is not None
            and 0 <= area.x_mm <= page_w
            and 0 <= area.y_mm <= page_h
        ):
            plan.warnings.append(f'"{area.name}" lies on the artwork\'s page.')
    if plan.problems:
        return plan

    out = _Writer()
    seen: set[int] = set()
    for layer in layers:
        tool = tools.get(layer.number)
        first_of_layer = layer.number not in seen
        seen.add(layer.number)
        drawn = sum(path_length(line) for line in layer.lines)
        if layer.number not in reload_layers or tool is None or not tool.capacity_mm:
            out.layer(_props(layer.label, pause=layer.pause), layer.lines)
            if tool is not None and first_of_layer:
                plan.layers.append(LayerPlan(layer.number, _tool_name(tool), None, None, drawn))
            continue
        well = paint_area(tool, areas)
        assert well is not None
        entry = next((p for p in plan.layers if p.layer == layer.number), None)
        if entry is None:
            entry = LayerPlan(layer.number, _tool_name(tool), tool.capacity_mm, well.name, 0.0)
            plan.layers.append(entry)
        entry.drawn_mm += drawn
        pause = layer.pause
        if first_of_layer:
            for rinse in (water, rag):
                if rinse is not None:
                    out.layer(_visit_label(layer.number, rinse, pause=pause), [visit_motion(rinse)])
                    pause = False
                    entry.rinsed = True
        for i, stretch in enumerate(stretches(layer.lines, tool.capacity_mm), start=1):
            out.layer(_visit_label(layer.number, well, pause=pause), [visit_motion(well)])
            pause = False
            entry.dips += 1
            label = _props(layer.label, pause=False) + f" stretch {i}"
            out.layer(label, [points for _index, points in stretch])
    # The page is the travel, rounded down so it never exceeds it.
    plan.svg = out.svg(
        math.floor(machine.travel_x_mm * 1000) / 1000,
        math.floor(machine.travel_y_mm * 1000) / 1000,
    )
    return plan
