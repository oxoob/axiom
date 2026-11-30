"""Project export, import (across app versions) and the archive."""

import hashlib
import io
import json
import os
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from axiom.app import create_app
from axiom.config import load_settings
from axiom.plotter import Estimate, PlotOptions
from axiom.plotter.simulated import SimulatedBackend
from axiom.projects import Project
from axiom.projects.exchange import (
    MIGRATIONS,
    STALE_AFTER_S,
    ProjectImports,
    load_lenient,
)
from axiom.projects.models import now
from axiom.projects.store import STORE_FORMAT

SAMPLE_V1 = Path(__file__).parent / "fixtures" / "exports" / "v1-sample.axiom.zip"


def fake_estimate(svg: str, options: PlotOptions) -> Estimate:
    return Estimate(time_s=1.0, pendown_mm=10.0, total_mm=20.0, pen_lifts=1)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("AXIOM_FRONTEND_DIST", str(tmp_path / "no-dist"))
    backend = SimulatedBackend(estimator=fake_estimate)
    return TestClient(create_app(load_settings(tmp_path / "home"), backend=backend))


def home(client: TestClient) -> Path:
    return client.app.state.settings.home  # type: ignore[attr-defined]


def upload(client: TestClient, data: bytes, name: str = "x.axiom.zip") -> dict:
    response = client.post(
        f"/api/imports?filename={name}", content=data, headers={"Content-Type": "application/zip"}
    )
    assert response.status_code == 201, response.text
    return response.json()


def commit(client: TestClient, report: dict, **decisions: str) -> dict:
    response = client.post(f"/api/imports/{report['id']}", json={"decisions": decisions})
    assert response.status_code == 200, response.text
    return response.json()


def texts(report: dict, level: str | None = None) -> str:
    return "\n".join(f["text"] for f in report["findings"] if level in (None, f["level"]))


def read_zip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def make_zip(files: dict[str, bytes], *, manifest: dict | None = None, fix: bool = True) -> bytes:
    """A zip of these files; with `fix`, the manifest's file list matches them."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in files.items():
            if name != "manifest.json":
                archive.writestr(name, data)
        if manifest is not None:
            if fix:
                manifest["files"] = [
                    {"path": n[8:], "size": len(d), "sha256": hashlib.sha256(d).hexdigest()}
                    for n, d in files.items()
                    if n.startswith("project/")
                ]
            archive.writestr("manifest.json", json.dumps(manifest))
    return out.getvalue()


SMALL = {"width_mm": 50, "height_mm": 50}


def sample() -> tuple[dict[str, bytes], dict]:
    files = read_zip(SAMPLE_V1.read_bytes())
    return files, json.loads(files["manifest.json"])


def edit_yaml(files: dict[str, bytes], name: str, change) -> None:  # type: ignore[no-untyped-def]
    data = yaml.safe_load(files[name])
    change(data)
    files[name] = yaml.safe_dump(data, sort_keys=False).encode()


# --- export and the round trip ----------------------------------------------------------


def test_the_v1_sample_imports_cleanly(client: TestClient) -> None:
    report = upload(client, SAMPLE_V1.read_bytes(), "v1-sample.axiom.zip")
    assert report["decisions"] == [] and texts(report, "warning") == ""
    assert (report["title"], report["target_slug"], report["store_format"]) == (
        "Sample export",
        "sample-export",
        1,
    )
    assert commit(client, report)["imported"] is True
    project = client.get("/api/projects/sample-export").json()
    assert project["final_iteration"] == 1 and len(project["iterations"]) == 2
    assert project["plot_settings"]["pen_pos_down"] == 30
    assert project["special_areas"][0]["x_mm"] == 300  # same plotter model: kept
    assert client.get("/api/projects/sample-export/iterations/1/reasoning.txt").status_code == 200
    messages = client.get("/api/projects/sample-export/conversation").json()
    assert messages[-1]["role"] == "system" and "v1-sample.axiom.zip" in messages[-1]["text"]
    assert not (home(client) / ".imports" / report["id"]).exists()


def test_export_import_round_trip_keeps_everything(client: TestClient) -> None:
    commit(client, upload(client, SAMPLE_V1.read_bytes()))
    response = client.get("/api/projects/sample-export/export")
    assert response.status_code == 200
    assert "sample-export-" in response.headers["content-disposition"]
    exported = read_zip(response.content)
    manifest = json.loads(exported["manifest.json"])
    assert manifest["kind"] == "axiom-project" and manifest["store_format"] == STORE_FORMAT
    assert "api_key" not in response.content.decode("latin-1")
    for entry in manifest["files"]:
        data = exported["project/" + entry["path"]]
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]

    report = upload(client, response.content)
    assert [d["id"] for d in report["decisions"]] == ["existing"]  # the same project is here
    project = commit(client, report)["project"]  # default: keep both
    assert project["slug"] == "sample-export-2"
    projects = home(client) / "projects"
    original, copy = projects / "sample-export", projects / "sample-export-2"
    for path in original.rglob("*"):
        rel = path.relative_to(original)
        if path.is_file() and rel.parts[0] not in ("project.yaml", "conversation.jsonl"):
            assert (copy / rel).read_bytes() == path.read_bytes(), rel
    assert not (copy / ".import").exists()


def test_replace_moves_the_project_here_to_the_trash(client: TestClient) -> None:
    commit(client, upload(client, SAMPLE_V1.read_bytes()))
    client.patch("/api/projects/sample-export", json={"notes": "changed here"})
    report = upload(client, SAMPLE_V1.read_bytes())
    assert commit(client, report, existing="replace")["project"]["slug"] == "sample-export"
    assert client.get("/api/projects/sample-export").json()["notes"].startswith("A small")
    trash = list((home(client) / "projects" / ".trash").iterdir())
    assert len(trash) == 1 and "changed here" in (trash[0] / "project.yaml").read_text()


def test_a_different_project_with_the_same_name_is_imported_beside_it(client: TestClient) -> None:
    client.post(
        "/api/projects", json={"title": "Sample export", "size": {"width_mm": 50, "height_mm": 50}}
    )
    report = upload(client, SAMPLE_V1.read_bytes())
    assert report["decisions"] == [] and report["target_slug"] == "sample-export-2"
    assert "Another project is called sample-export" in texts(report, "info")


# --- other versions ------------------------------------------------------------------------


def test_a_newer_export_asks_and_sets_the_extras_aside(client: TestClient) -> None:
    files, manifest = sample()
    manifest["store_format"] = STORE_FORMAT + 1
    manifest["app"]["version"] = "9.0.0"

    def newer_project(data: dict) -> None:
        data["mood"] = "calm"
        data["tools"][0]["brush_shape"] = "flat"

    edit_yaml(files, "project/project.yaml", newer_project)
    edit_yaml(files, "project/iterations/001/iteration.yaml", lambda d: d.update(rating=5))
    files["project/sketches/idea.txt"] = b"a new feature's data"
    files["project/iterations/001/heatmap.png"] = b"\x89PNG..."
    line = json.loads(files["project/conversation.jsonl"].splitlines()[0])
    files["project/conversation.jsonl"] += (
        json.dumps({**line, "id": 9, "mood": "x"}) + "\n"
    ).encode()

    report = upload(client, make_zip(files, manifest=manifest))
    assert [d["id"] for d in report["decisions"]] == ["newer"]
    assert "9.0.0" in report["decisions"][0]["question"]
    warnings = texts(report, "warning")
    for name in ("mood", "tools[].brush_shape", "rating", "sketches", "heatmap.png"):
        assert name in warnings

    project = commit(client, report, newer="import")["project"]
    folder = home(client) / "projects" / project["slug"]
    assert "mood" not in (folder / "project.yaml").read_text()
    assert project["tools"][0]["kind"] == "brush"  # the rest of the tool survives
    [kept] = (folder / ".import").iterdir()
    assert "mood: calm" in (kept / "original" / "project.yaml").read_text()
    assert "rating" in (kept / "original" / "iterations" / "001" / "iteration.yaml").read_text()
    assert (kept / "unknown" / "sketches" / "idea.txt").read_bytes() == b"a new feature's data"
    assert (kept / "unknown" / "iterations" / "001" / "heatmap.png").is_file()
    assert "9.0.0" in (kept / "README.txt").read_text()  # the import report, kept with it
    assert '"mood"' in (kept / "original" / "conversation.jsonl").read_text()


def test_cancelling_a_newer_export_leaves_nothing(client: TestClient) -> None:
    files, manifest = sample()
    manifest["store_format"] = STORE_FORMAT + 1
    report = upload(client, make_zip(files, manifest=manifest))
    assert commit(client, report, newer="cancel") == {"imported": False, "project": None}
    assert client.get("/api/projects").json() == []
    assert not (home(client) / ".imports" / report["id"]).exists()


def test_an_older_export_gets_defaults_and_unusable_values_are_reset(client: TestClient) -> None:
    files, manifest = sample()

    def older(data: dict) -> None:
        del data["notes"], data["surface"]
        data["tools"][1].pop("paint_area")
        data["special_areas"][1]["kind"] = "sponge"  # a kind this version doesn't have
        data["tools"][0]["width_mm"] = -1

    edit_yaml(files, "project/project.yaml", older)
    report = upload(client, make_zip(files, manifest=manifest))
    assert report["decisions"] == []
    # archived_at is newer than the v1 sample: an optional field, so it just gets its default
    assert "missing archived_at, notes, surface" in texts(report, "info")
    assert "special_areas[].kind" in texts(report, "warning")
    assert "tools[].width_mm" in texts(report, "warning")
    project = commit(client, report)["project"]
    assert (project["notes"], project["surface"]) == ("", "paper")
    assert project["special_areas"][1]["kind"] == "paint"
    assert project["tools"][0]["width_mm"] == 0.5


def test_a_damaged_file_asks_first(client: TestClient) -> None:
    files, manifest = sample()
    report = upload(client, make_zip(files, manifest=manifest))  # checksums match
    client.delete(f"/api/imports/{report['id']}")
    files["project/iterations/001/out.svg"] = files["project/iterations/001/out.svg"][:-20]
    report = upload(client, make_zip(files, manifest=manifest, fix=False))
    [decision] = report["decisions"]
    assert decision["id"] == "damaged" and decision["default"] == "cancel"
    assert "iterations/001/out.svg" in decision["question"]
    assert commit(client, report)["imported"] is False  # the default cancels
    report = upload(client, make_zip(files, manifest=manifest, fix=False))
    assert commit(client, report, damaged="import")["imported"] is True


def test_another_plotter_model_clears_the_taught_positions(client: TestClient) -> None:
    files, manifest = sample()
    manifest["machine"] = {"plotter_model": 8, "plotter_name": "NextDraw 8511"}
    report = upload(client, make_zip(files, manifest=manifest))
    assert "Taught on another plotter (NextDraw 8511)" in texts(report, "warning")
    assert "Blue 300.0, 40.0 mm" in texts(report, "warning")
    project = commit(client, report)["project"]
    assert all(a["x_mm"] is None and a["y_mm"] is None for a in project["special_areas"])


def test_a_project_folder_zipped_by_hand_imports(client: TestClient) -> None:
    files, _manifest = sample()
    plain = {f"My folder/{n[8:]}": d for n, d in files.items() if n.startswith("project/")}
    report = upload(client, make_zip(plain))
    assert "No manifest" in texts(report, "info") and report["exported_by"] is None
    assert commit(client, report)["imported"] is True


def test_unreadable_pieces_are_set_aside_and_the_rest_imports(client: TestClient) -> None:
    files, manifest = sample()
    files["project/iterations/002/iteration.yaml"] = b"number: [unclosed"
    files["project/conversation.jsonl"] += b"{not json\n"
    report = upload(client, make_zip(files, manifest=manifest))
    warnings = texts(report, "warning")
    assert "Iteration 002 can't be read" in warnings
    assert "1 conversation message(s) can't be read" in warnings
    project = commit(client, report)["project"]
    folder = home(client) / "projects" / project["slug"]
    assert len(client.get(f"/api/projects/{project['slug']}").json()["iterations"]) == 1
    [kept] = (folder / ".import").iterdir()
    assert (kept / "unreadable" / "iterations" / "002" / "generator.py").is_file()
    assert "{not json" in (kept / "unreadable" / "conversation.jsonl").read_text()


# --- refused --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"not a zip", "not a zip"),
        (make_zip({"project/../evil.txt": b"x"}), "unsafe"),
        (make_zip({"notes.txt": b"x"}), "no project.yaml"),
        (make_zip({"project/project.yaml": b"title: [broken"}), "project.yaml"),
    ],
)
def test_unusable_files_are_refused(client: TestClient, data: bytes, message: str) -> None:
    response = client.post("/api/imports", content=data)
    assert response.status_code == 400 and message in response.json()["detail"]
    assert list((home(client) / ".imports").iterdir()) == []


def test_symlinks_and_too_many_files_are_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        link = zipfile.ZipInfo("project/project.yaml")
        link.external_attr = 0o120777 << 16  # a symlink
        archive.writestr(link, "/etc/passwd")
    response = client.post("/api/imports", content=out.getvalue())
    assert response.status_code == 400 and "unsafe" in response.json()["detail"]

    monkeypatch.setattr("axiom.projects.exchange.MAX_FILES", 3)
    response = client.post("/api/imports", content=SAMPLE_V1.read_bytes())
    assert response.status_code == 400 and "more than 3 files" in response.json()["detail"]


def test_stale_staged_imports_are_removed(client: TestClient) -> None:
    imports: ProjectImports = client.app.state.imports  # type: ignore[attr-defined]
    import_id, path = imports.new_upload()
    path.write_bytes(b"x")
    old = path.parent.stat().st_mtime - STALE_AFTER_S - 10
    os.utime(path.parent, (old, old))
    assert imports.cleanup_stale() == 1 and not path.parent.exists()
    assert client.get(f"/api/imports/{import_id}").status_code == 404


def test_every_older_format_has_a_migration() -> None:
    assert all(version in MIGRATIONS for version in range(1, STORE_FORMAT))


def test_lenient_loading_keeps_what_it_can() -> None:
    files, _manifest = sample()
    data = yaml.safe_load(files["project/project.yaml"])
    data["special_areas"][0]["glitter"] = True
    data["size"]["width_mm"] = "wide"  # required: the file can't be used
    loaded = load_lenient(Project, data)
    assert loaded.model is None and loaded.error and "size.width_mm" in loaded.error
    assert loaded.unknown == ["special_areas[0].glitter"]


# --- the archive -----------------------------------------------------------------------------


def age(client: TestClient, slug: str, days: float) -> None:
    path = home(client) / "projects" / slug / "project.yaml"
    data = yaml.safe_load(path.read_text())
    data["updated"] = (now() - timedelta(days=days)).isoformat()
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def test_projects_unchanged_for_30_days_are_archived(client: TestClient) -> None:
    for title in ("Recent", "Old"):
        client.post(
            "/api/projects", json={"title": title, "size": {"width_mm": 50, "height_mm": 50}}
        )
    age(client, "recent", 29)
    age(client, "old", 31)
    listed = {p["slug"]: p["archived"] for p in client.get("/api/projects").json()}
    assert listed == {"recent": False, "old": True}
    assert client.get("/api/projects/old").json()["archived"] is True

    assert client.post("/api/projects/old/bring-back").json()["archived"] is False
    assert not any(p["archived"] for p in client.get("/api/projects").json())

    age(client, "old", 31)
    client.post("/api/projects/old/conversation", json={"role": "artist", "text": "again"})
    assert client.get("/api/projects/old").json()["archived"] is False  # any change


def test_an_imported_project_is_active(client: TestClient) -> None:
    files, manifest = sample()
    edit_yaml(
        files, "project/project.yaml", lambda d: d.update(updated="2020-01-01T00:00:00+00:00")
    )
    project = commit(client, upload(client, make_zip(files, manifest=manifest)))["project"]
    assert client.get(f"/api/projects/{project['slug']}").json()["archived"] is False


def test_archiving_by_hand_lasts_until_the_next_change(client: TestClient) -> None:
    client.post("/api/projects", json={"title": "Fresh", "size": SMALL})
    updated = client.get("/api/projects/fresh").json()["updated"]
    archived = client.post("/api/projects/fresh/archive").json()
    assert archived["archived"] is True and archived["updated"] == updated  # not a change
    assert [p["archived"] for p in client.get("/api/projects").json()] == [True]

    client.patch("/api/projects/fresh", json={"notes": "a change"})
    assert client.get("/api/projects/fresh").json()["archived"] is False

    client.post("/api/projects/fresh/archive")
    project = client.post("/api/projects/fresh/bring-back").json()
    assert project["archived"] is False and project["archived_at"] is None

    client.post("/api/projects/fresh/archive")  # an export keeps it; the import is active
    exported = client.get("/api/projects/fresh/export").content
    imported = commit(client, upload(client, exported))["project"]
    assert client.get(f"/api/projects/{imported['slug']}").json()["archived"] is False


def test_an_untidy_export_is_repaired_and_reported(client: TestClient) -> None:
    files, manifest = sample()
    manifest["export_version"] = 2  # a newer wrapper: read as far as this version can
    files["notes-from-a-newer-exporter.txt"] = b"x"  # outside project/
    files["project/iterations/1/iteration.yaml"] = files["project/iterations/002/iteration.yaml"]
    files["project/iterations/003/generator.py"] = b"def generate(d): pass\n"  # no yaml
    files["project/iterations/README"] = b"a stray file"
    del files["project/config.yaml"]
    make_zip(files, manifest=manifest)  # fills the manifest's file list
    del files["project/iterations/001/reasoning.txt"]  # listed but missing
    report = upload(client, make_zip(files, manifest=manifest, fix=False))
    warnings, notes = texts(report, "warning"), texts(report, "info")
    assert "outside the project" in warnings
    assert "Listed in the manifest but missing: iterations/001/reasoning.txt" in warnings
    assert "Iteration folder 003 is incomplete" in warnings
    assert "iterations/1" in warnings and "iterations/README" in warnings
    assert "Made by a newer exporter (version 2)" in notes
    assert "No plot settings in the export" in notes
    assert "file flags corrected" in notes  # 001 claims a reasoning file it no longer has
    project = commit(client, report)["project"]
    detail = client.get(f"/api/projects/{project['slug']}").json()
    assert [i["number"] for i in detail["iterations"]] == [1, 2]


def test_a_final_artwork_without_its_iteration_is_dropped(client: TestClient) -> None:
    files, manifest = sample()
    for name in [n for n in files if n.startswith("project/iterations/001/")]:
        del files[name]
    report = upload(client, make_zip(files, manifest=manifest))
    assert "final artwork's iteration #1 is missing" in texts(report, "warning")
    project = commit(client, report)["project"]
    assert project["final_iteration"] is None
    detail = client.get(f"/api/projects/{project['slug']}").json()
    assert detail["has_final"] is False and detail["has_thumbnail"] is False


def test_unreadable_plot_settings_fall_back_to_the_defaults(client: TestClient) -> None:
    files, manifest = sample()
    files["project/config.yaml"] = b"pen_pos_down: [unclosed"
    report = upload(client, make_zip(files, manifest=manifest))
    assert "Plot settings can't be read" in texts(report, "warning")
    project = commit(client, report)["project"]
    settings = client.get(f"/api/projects/{project['slug']}/plot-settings").json()
    assert settings["pen_pos_down"] is None


def test_a_hand_edited_iteration_stays_hand_edited(client: TestClient) -> None:
    commit(client, upload(client, SAMPLE_V1.read_bytes()))
    path = home(client) / "projects" / "sample-export" / "iterations" / "002" / "iteration.yaml"
    data = yaml.safe_load(path.read_text())
    assert data["edited"] is False  # exported before hand edits existed: the default
    path.write_text(yaml.safe_dump({**data, "edited": True}, sort_keys=False))
    exported = client.get("/api/projects/sample-export/export").content
    report = upload(client, exported)
    assert texts(report, "warning") == ""
    slug = commit(client, report)["project"]["slug"]
    iterations = client.get(f"/api/projects/{slug}").json()["iterations"]
    assert [i["edited"] for i in iterations] == [False, True]
