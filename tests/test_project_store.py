from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from axiom.projects import (
    InvalidOperation,
    IterationNotFound,
    PageSize,
    PlotSettings,
    ProjectCreate,
    ProjectNotFound,
    ProjectStore,
    ProjectUpdate,
    SpecialArea,
    Tool,
    slugify,
)

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm"><path d="M0 0L5 5"/></svg>'
)


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return ProjectStore(tmp_path / "projects")


def spec(title: str = "Rose curves", **kwargs) -> ProjectCreate:
    return ProjectCreate(title=title, size=PageSize(width_mm=210, height_mm=297), **kwargs)


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("Rose curves", "rose-curves"),
        ("  Ünïcode Ćafé!! ", "unicode-cafe"),
        ("!!!", "project"),
        ("A" * 80, "a" * 50),
    ],
)
def test_slugify(title: str, slug: str) -> None:
    assert slugify(title) == slug


def test_create_writes_the_layout(store: ProjectStore) -> None:
    project = store.create(spec(notes="first try"))
    root = store.root / "rose-curves"
    assert project.slug == "rose-curves"
    for name in ("project.yaml", "config.yaml", "conversation.jsonl", "iterations"):
        assert (root / name).exists()
    data = yaml.safe_load((root / "project.yaml").read_text())
    assert list(data)[:3] == ["title", "size", "surface"]  # readable key order
    assert data["tools"] == [Tool().model_dump(mode="json")]
    assert data["notes"] == "first try"
    assert not list(root.glob(".*.tmp"))


def test_duplicate_titles_get_numbered_slugs(store: ProjectStore) -> None:
    assert store.create(spec()).slug == "rose-curves"
    assert store.create(spec()).slug == "rose-curves-2"
    assert store.create(spec()).slug == "rose-curves-3"


def test_get_and_update(store: ProjectStore) -> None:
    store.create(spec(special_areas=[SpecialArea(name="blue well")]))
    updated = store.update(
        "rose-curves",
        ProjectUpdate(title="Roses", tools=[Tool(kind="brush", color="#3355FF", capacity_mm=80)]),
    )
    again = store.get("rose-curves")
    assert again == updated
    assert again.title == "Roses"
    assert again.slug == "rose-curves"  # the folder name never changes
    assert again.tools[0].color == "#3355ff"
    assert again.special_areas[0].kind == "paint"
    with pytest.raises(ValidationError):
        ProjectUpdate.model_validate({"slug": "other"})


def test_list_sorts_by_update_and_skips_broken(store: ProjectStore) -> None:
    store.create(spec("First"))
    store.create(spec("Second"))
    store.add_message("first", "artist", "touch")  # makes "first" the most recent
    broken = store.root / "broken"
    broken.mkdir()
    (broken / "project.yaml").write_text("title: [unclosed")
    summaries = store.list_projects()
    assert [s.slug for s in summaries][:2] in (["first", "second"], ["second", "first"])
    assert {s.slug for s in summaries} == {"first", "second"}
    assert summaries[0].updated >= summaries[1].updated


def test_delete_moves_to_trash(store: ProjectStore) -> None:
    store.create(spec())
    target = store.delete("rose-curves")
    assert target.parent.name == ".trash"
    assert (target / "project.yaml").is_file()
    assert store.list_projects() == []
    with pytest.raises(ProjectNotFound):
        store.get("rose-curves")


@pytest.mark.parametrize("slug", ["..", "../projects", ".trash", "Rose", "a/b", "", "missing"])
def test_bad_or_missing_slugs(store: ProjectStore, slug: str) -> None:
    with pytest.raises(ProjectNotFound):
        store.get(slug)


def test_plot_settings(store: ProjectStore) -> None:
    store.create(spec())
    assert store.plot_settings("rose-curves") == PlotSettings()
    store.set_plot_settings("rose-curves", PlotSettings(pen_pos_down=30, speed_pendown=20))
    assert store.plot_settings("rose-curves").pen_pos_down == 30
    with pytest.raises(ValidationError):
        PlotSettings(pen_pos_up=150)


def test_conversation(store: ProjectStore) -> None:
    store.create(spec())
    first = store.add_message("rose-curves", "artist", "Draw a five-petal rose.")
    store.add_iteration("rose-curves", generator="print()", svg=SVG)
    second = store.add_message("rose-curves", "robot", "Rose with k=5.", iteration=1)
    assert (first.id, second.id) == (1, 2)
    messages = store.conversation("rose-curves")
    assert [m.role for m in messages] == ["artist", "robot"]
    assert messages[1].iteration == 1
    lines = (store.root / "rose-curves" / "conversation.jsonl").read_text().splitlines()
    assert len(lines) == 2
    with pytest.raises(IterationNotFound):
        store.add_message("rose-curves", "robot", "about nothing", iteration=9)


def test_conversation_skips_a_torn_last_line(store: ProjectStore) -> None:
    store.create(spec())
    store.add_message("rose-curves", "artist", "hello")
    with (store.root / "rose-curves" / "conversation.jsonl").open("a") as handle:
        handle.write('{"id": 2, "time": "2026-')  # crash mid-write
    assert len(store.conversation("rose-curves")) == 1
    assert store.add_message("rose-curves", "robot", "hi").id == 2


def test_iterations_numbering_and_parents(store: ProjectStore) -> None:
    store.create(spec())
    one = store.add_iteration("rose-curves", generator="g1", svg=SVG, summary="first")
    two = store.add_iteration("rose-curves", generator="g2", svg=SVG)
    branch = store.add_iteration("rose-curves", generator="g3", svg=SVG, parent=1)
    fresh = store.add_iteration("rose-curves", generator="g4", svg=SVG, parent=None)
    assert [i.number for i in (one, two, branch, fresh)] == [1, 2, 3, 4]
    assert [i.parent for i in (one, two, branch, fresh)] == [None, 1, 1, None]
    assert (store.root / "rose-curves" / "iterations" / "003" / "generator.py").read_text() == "g3"
    assert store.iteration("rose-curves", 1).summary == "first"
    assert [i.number for i in store.iterations("rose-curves")] == [1, 2, 3, 4]
    with pytest.raises(IterationNotFound):
        store.add_iteration("rose-curves", generator="g", svg=SVG, parent=99)
    with pytest.raises(IterationNotFound):
        store.iteration("rose-curves", 0)


def test_failed_iteration_keeps_the_generator(store: ProjectStore) -> None:
    store.create(spec())
    failed = store.add_iteration(
        "rose-curves", generator="1/0", svg=None, error="ZeroDivisionError"
    )
    assert (failed.status, failed.has_svg, failed.error) == ("error", False, "ZeroDivisionError")
    assert store.iteration_file("rose-curves", 1, "generator").read_text() == "1/0"
    with pytest.raises(IterationNotFound):
        store.iteration_file("rose-curves", 1, "svg")
    with pytest.raises(InvalidOperation):
        store.add_iteration("rose-curves", generator="x", svg=None)


def test_reasoning_is_stored_with_the_iteration(store: ProjectStore) -> None:
    store.create(spec())
    with_reasoning = store.add_iteration(
        "rose-curves", generator="g", svg=None, error="e", reasoning="Read 'offset' as inset."
    )
    assert with_reasoning.has_reasoning
    path = store.iteration_file("rose-curves", 1, "reasoning")
    assert path.name == "reasoning.txt" and path.read_text() == "Read 'offset' as inset."
    without = store.add_iteration("rose-curves", generator="g", svg=None, error="e")
    assert not without.has_reasoning
    with pytest.raises(IterationNotFound):
        store.iteration_file("rose-curves", 2, "reasoning")


def test_incomplete_iteration_folder_is_ignored(store: ProjectStore) -> None:
    store.create(spec())
    store.add_iteration("rose-curves", generator="g1", svg=SVG)
    (store.root / "rose-curves" / "iterations" / "002").mkdir()  # crash before iteration.yaml
    assert [i.number for i in store.iterations("rose-curves")] == [1]
    assert store.add_iteration("rose-curves", generator="g", svg=SVG).number == 3


def test_previews_and_finalize(store: ProjectStore) -> None:
    store.create(spec())
    store.add_iteration("rose-curves", generator="g1", svg=SVG, preview_png=b"\x89PNG one")
    store.add_iteration("rose-curves", generator="g2", svg=SVG.replace("5 5", "9 9"))
    store.add_iteration("rose-curves", generator="bad", svg=None, error="boom")

    with pytest.raises(ProjectNotFound):
        store.final_file("rose-curves", "svg")
    project = store.finalize("rose-curves", 1)
    assert project.final_iteration == 1 and project.finalized is not None
    assert store.final_file("rose-curves", "svg").read_text() == SVG
    assert store.final_file("rose-curves", "thumbnail").read_bytes() == b"\x89PNG one"

    store.finalize("rose-curves", 2)  # no preview: the old thumbnail must go
    assert "9 9" in store.final_file("rose-curves", "svg").read_text()
    with pytest.raises(ProjectNotFound):
        store.final_file("rose-curves", "thumbnail")
    with pytest.raises(InvalidOperation):
        store.finalize("rose-curves", 3)

    store.set_preview("rose-curves", 2, b"\x89PNG two")
    assert store.final_file("rose-curves", "thumbnail").read_bytes() == b"\x89PNG two"  # in step
    assert store.iteration("rose-curves", 2).has_preview
    assert store.list_projects()[0].final_iteration == 2


def test_unfinalize_keeps_the_iterations(store: ProjectStore) -> None:
    store.create(spec())
    store.add_iteration("rose-curves", generator="g1", svg=SVG, preview_png=b"\x89PNG")
    store.finalize("rose-curves", 1)
    project = store.unfinalize("rose-curves")
    assert (project.final_iteration, project.finalized) == (None, None)
    for kind in ("svg", "thumbnail"):
        with pytest.raises(ProjectNotFound):
            store.final_file("rose-curves", kind)  # type: ignore[arg-type]
    assert store.iteration("rose-curves", 1).has_svg
    assert store.unfinalize("rose-curves").final_iteration is None  # again: no error


def test_summary_cover_fields(store: ProjectStore) -> None:
    store.create(spec())
    summary = store.list_projects()[0]
    assert (summary.iterations, summary.latest_svg_iteration, summary.has_final) == (0, None, False)
    assert summary.size.width_mm == 210
    store.add_iteration("rose-curves", generator="g1", svg=SVG)
    store.add_iteration("rose-curves", generator="bad", svg=None, error="boom")
    store.finalize("rose-curves", 1)
    summary = store.list_projects()[0]
    assert (summary.iterations, summary.latest_svg_iteration, summary.has_final) == (2, 1, True)
