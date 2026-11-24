import pytest

from axiom.plotter.models import model_info
from axiom.svg_check import check_svg, parse_length

NEXTDRAW_1117 = model_info(9)


def svg(attrs: str, body: str = '<circle cx="10" cy="10" r="5"/>') -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}>{body}</svg>'


def test_model_info_for_nextdraw_1117() -> None:
    assert "1117" in NEXTDRAW_1117.name
    assert NEXTDRAW_1117.travel_x_mm == pytest.approx(430.0, abs=0.1)
    assert NEXTDRAW_1117.travel_y_mm == pytest.approx(297.0, abs=0.1)
    with pytest.raises(ValueError):
        model_info(11)


@pytest.mark.parametrize(
    ("value", "mm"),
    [
        ("210mm", 210.0),
        ("21cm", 210.0),
        ("1in", 25.4),
        ("96px", 25.4),
        ("96", 25.4),
        ("72pt", 25.4),
        ("6pc", 25.4),
        ("4q", 1.0),
        (" 1.5e2mm ", 150.0),
    ],
)
def test_parse_length(value: str, mm: float) -> None:
    parsed = parse_length(value)
    assert parsed is not None
    assert parsed[0] == pytest.approx(mm)


@pytest.mark.parametrize("value", ["100%", "abc", "12furlongs", ""])
def test_parse_length_rejects(value: str) -> None:
    assert parse_length(value) is None


def test_a4_in_mm_is_ok() -> None:
    result = check_svg(svg('width="210mm" height="297mm" viewBox="0 0 210 297"'), NEXTDRAW_1117)
    assert result.ok
    assert (result.width_mm, result.height_mm) == (210.0, 297.0)
    assert result.shapes == 1
    assert result.warnings == []


def test_a3_fits_in_either_orientation() -> None:
    assert check_svg(svg('width="420mm" height="297mm"'), NEXTDRAW_1117).ok
    assert check_svg(svg('width="297mm" height="420mm"'), NEXTDRAW_1117).ok


def test_too_large_is_an_error() -> None:
    result = check_svg(svg('width="500mm" height="300mm"'), NEXTDRAW_1117)
    assert not result.ok
    assert "does not fit" in result.errors[0]


def test_px_size_is_a_warning() -> None:
    result = check_svg(svg('width="800" height="600"'), NEXTDRAW_1117)
    assert result.ok
    assert result.width_mm == pytest.approx(800 * 25.4 / 96)
    assert any("96 px per inch" in w for w in result.warnings)


def test_viewbox_only_is_a_warning() -> None:
    result = check_svg(svg('viewBox="0 0 400 300"'), NEXTDRAW_1117)
    assert result.ok
    assert any("viewBox" in w for w in result.warnings)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("<svg", "well-formed"),
        ("<html/>", "not <svg>"),
        (svg(""), "size is unknown"),
        (svg('width="100%" height="100%"'), "absolute lengths"),
        (svg('width="10mm" height="10mm"', "<g/>"), "nothing to draw"),
    ],
)
def test_errors(text: str, message: str) -> None:
    result = check_svg(text, NEXTDRAW_1117)
    assert not result.ok
    assert message in result.errors[0]


def test_text_and_images_are_warnings() -> None:
    body = '<path d="M0 0L10 10"/><text>hi</text><image href="x.png"/>'
    result = check_svg(svg('width="10mm" height="10mm" viewBox="0 0 10 10"', body), NEXTDRAW_1117)
    assert result.ok
    assert len(result.warnings) == 2


def test_entities_are_not_expanded() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa">'
        '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm">'
        "<text>&b;</text><path d='M0 0L1 1'/></svg>"
    )
    result = check_svg(bomb, NEXTDRAW_1117)
    assert result.ok


def test_mm_size_without_viewbox_warns_about_px_coordinates() -> None:
    result = check_svg(svg('width="100mm" height="80mm"'), NEXTDRAW_1117)
    assert result.ok
    assert any('viewBox="0 0 100 80"' in w for w in result.warnings)
    with_viewbox = check_svg(svg('width="100mm" height="80mm" viewBox="0 0 100 80"'), NEXTDRAW_1117)
    assert with_viewbox.warnings == []
