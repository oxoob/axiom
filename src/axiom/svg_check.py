"""Pre-plot checks for an SVG: well-formed, physical size, fits the plotter, plottable content."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from lxml import etree

from axiom.plotter.models import INCH_MM, ModelInfo

SVG_NS = "http://www.w3.org/2000/svg"

# Length units in mm; a unitless length is a CSS pixel (1/96 in).
UNIT_MM = {
    "mm": 1.0,
    "cm": 10.0,
    "q": 0.25,
    "in": INCH_MM,
    "pt": INCH_MM / 72,
    "pc": INCH_MM / 6,
    "px": INCH_MM / 96,
    "": INCH_MM / 96,
}
_LENGTH_RE = re.compile(r"^\s*([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*([a-zA-Z%]*)\s*$")

DRAWABLE = {"path", "line", "polyline", "polygon", "rect", "circle", "ellipse"}

_PARSER = etree.XMLParser(
    resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, remove_comments=True
)


@dataclass
class SvgCheck:
    width_mm: float | None = None
    height_mm: float | None = None
    shapes: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "width_mm": None if self.width_mm is None else round(self.width_mm, 2),
            "height_mm": None if self.height_mm is None else round(self.height_mm, 2),
            "shapes": self.shapes,
            "errors": self.errors,
            "warnings": self.warnings,
        }


def parse_length(value: str) -> tuple[float, str] | None:
    """Parse an SVG length into (mm, unit); None for percentages or garbage."""
    match = _LENGTH_RE.match(value)
    if not match:
        return None
    unit = match.group(2).lower()
    if unit not in UNIT_MM:
        return None
    return float(match.group(1)) * UNIT_MM[unit], unit


def _local(tag: object) -> str:
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def check_svg(text: str, machine: ModelInfo) -> SvgCheck:
    result = SvgCheck()
    try:
        root = etree.fromstring(text.encode(), parser=_PARSER)
    except etree.XMLSyntaxError as exc:
        result.errors.append(f"not a well-formed SVG file: {exc}")
        return result
    if _local(root.tag) != "svg":
        result.errors.append("the root element is not <svg>")
        return result

    _check_size(root, machine, result)

    counts: dict[str, int] = {}
    for element in root.iter():
        name = _local(element.tag)
        counts[name] = counts.get(name, 0) + 1
    result.shapes = sum(counts.get(name, 0) for name in DRAWABLE)
    if result.shapes == 0:
        result.errors.append("nothing to draw: no paths or shapes found")
    if counts.get("text"):
        result.warnings.append(
            f"{counts['text']} text element(s): text is not plotted unless converted to paths "
            "or single-stroke (Hershey) text"
        )
    if counts.get("image"):
        result.warnings.append(f"{counts['image']} embedded image(s) will not be plotted")
    return result


def _check_size(root: etree._Element, machine: ModelInfo, result: SvgCheck) -> None:
    width_attr, height_attr = root.get("width"), root.get("height")
    if width_attr is None or height_attr is None:
        view_box = (root.get("viewBox") or "").replace(",", " ").split()
        if len(view_box) != 4:
            result.errors.append("no width/height and no viewBox: the size is unknown")
            return
        width_attr, height_attr = view_box[2], view_box[3]
        result.warnings.append(
            "no width/height: size taken from the viewBox in px (96 px per inch); "
            "set width/height in mm for exact physical size"
        )
    width, height = parse_length(width_attr), parse_length(height_attr)
    if width is None or height is None:
        result.errors.append(
            "width/height must be absolute lengths (e.g. 210mm), "
            f"not {width_attr!r}/{height_attr!r}"
        )
        return
    result.width_mm, result.height_mm = width[0], height[0]
    if {width[1], height[1]} & {"", "px"} and not result.warnings:
        result.warnings.append(
            "width/height in px: assumed 96 px per inch; use mm for exact physical size"
        )
    elif root.get("viewBox") is None and not {width[1], height[1]} & {"", "px"}:
        # Without a viewBox, coordinates are CSS px (0.26 mm) even when width is in mm.
        result.warnings.append(
            f"no viewBox: drawing coordinates are in px (1/96 in), not {width[1]}; add "
            f'viewBox="0 0 {result.width_mm:g} {result.height_mm:g}" to draw in mm'
        )
    if not machine.fits(result.width_mm, result.height_mm):
        result.errors.append(
            f"page {result.width_mm:.0f} × {result.height_mm:.0f} mm does not fit the "
            f"{machine.name} travel of {machine.travel_x_mm:.0f} × {machine.travel_y_mm:.0f} mm"
        )
