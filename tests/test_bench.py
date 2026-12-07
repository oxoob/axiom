"""Smoke test for scripts/bench_models.py with the fake LLM."""

import importlib.util
import json
import os
import sys
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest

from axiom import local_only
from axiom.config import LLMSettings

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_models.py"


def load_bench():
    spec = importlib.util.spec_from_file_location("bench_models", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["bench_models"] = module  # dataclasses look the module up there
    spec.loader.exec_module(module)
    return module


def test_cases_file_is_valid() -> None:
    bench = load_bench()
    cases = bench.load_cases([bench.CASES_FILE], None)
    assert len(cases) >= 5
    assert any(c.keep_intact for c in cases) and any(c.ambiguous for c in cases)
    assert any(c.control and c.checklist for c in cases)
    assert not any(c.private for c in cases)
    bench.prepare_starts(cases)  # every start script runs and gives an SVG
    assert all(c.start_svg for c in cases if c.start)


def test_models_alternate() -> None:
    bench = load_bench()
    cases = bench.load_cases([bench.CASES_FILE], ["pelican", "hilbert"])
    order = [(run, case.id, model) for run, case, model in bench.plan(cases, ["a", "b"], 2)]
    assert order[:4] == [
        (1, "pelican", "a"),
        (1, "pelican", "b"),
        (1, "hilbert", "b"),
        (1, "hilbert", "a"),
    ]
    assert len(order) == 8


def test_bench_run_with_the_fake_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AXIOM_LLM_BACKEND", "fake")
    # As in a real run: without the tests' extra "testserver" host (conftest.py).
    monkeypatch.setattr(local_only, "LOCAL_HOSTS", frozenset({"localhost", "127.0.0.1", "::1"}))
    bench = load_bench()
    out = tmp_path / "run"
    bench.main(
        ["--home", str(tmp_path / "home"), "--models", "fake-robot", "--runs", "1",
         "--cases", "pelican,keep-intact", "--out", str(out)]
    )  # fmt: skip
    results = [json.loads(line) for line in (out / "results.jsonl").read_text().splitlines()]
    assert [r["case"] for r in results] == ["pelican", "keep-intact"]
    assert all(r["final_ok"] and r["svg"] for r in results)
    assert results[1]["keep_intact"] == 0.0  # the fake LLM replaces the drawing
    assert (out / "report.html").read_text().count("<tr>") >= 3
    assert "api_key" not in (out / "results.csv").read_text()


class FakeOMLX:
    """oMLX's model API in memory: /models/status, /models/{id}/load and /unload."""

    def __init__(self, loaded: set[str], pinned: set[str]) -> None:
        self.models = ["a/model-4bit", "b", "p"]
        self.loaded, self.pinned = set(loaded), pinned
        self.calls: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer secret"
        path = request.url.raw_path.decode().removeprefix("/v1")
        if path == "/models/status":
            return httpx.Response(200, json={"models": [
                {"id": m, "loaded": m in self.loaded, "pinned": m in self.pinned,
                 "actual_size": 27_620_000_000 if m in self.loaded else 0}
                for m in self.models
            ]})  # fmt: skip
        _, _, quoted, action = path.split("/")
        model = unquote(quoted)
        self.calls.append(f"{action} {model}")
        (self.loaded.add if action == "load" else self.loaded.discard)(model)
        return httpx.Response(200, json={"status": "ok"})


def test_model_manager_isolates_and_restores() -> None:
    bench = load_bench()
    server = FakeOMLX(loaded={"a/model-4bit", "p"}, pinned={"p"})
    llm = LLMSettings(base_url="http://omlx/v1", api_key="secret")
    manager = bench.ModelManager.connect(llm, httpx.MockTransport(server.handle))
    assert manager is not None

    assert manager.isolate("b") == ["p"]  # pinned stays, and is reported
    assert server.loaded == {"b", "p"}
    assert server.calls == ["unload a/model-4bit", "load b"]

    manager.restore(["a/model-4bit", "p"], ["a/model-4bit", "b"])
    assert server.loaded == {"a/model-4bit", "p"}
    assert manager.model_gb("a/model-4bit") == 27.62  # oMLX's own figure, loaded models only
    assert manager.model_gb("b") is None


def test_memory_is_the_physical_footprint() -> None:
    bench = load_bench()
    if sys.platform != "darwin":
        pytest.skip("macOS only")
    assert bench.MEMORY_MEASURE == "phys_footprint"
    footprint = bench.footprint_bytes(os.getpid())
    assert footprint is not None and footprint > 10_000_000  # this Python process
    assert bench.footprint_bytes(-1) is None


def test_memory_budget_uses_omlx_figure_when_larger() -> None:
    bench = load_bench()
    turn = {"first_try_ok": True, "final_ok": True, "attempts": 1, "total_s": 10,
            "thinking_s": 5, "writing_s": 4, "reasoning_chars": 100, "keep_intact": None,
            "stated_reading": None, "layers_ok": None, "llm_loaded_gb": 8.0}  # fmt: skip
    results = [
        # the process measurement misses most of the model: oMLX's figure decides
        {**turn, "model": "missed", "llm_model_gb": 27.6, "llm_server_peak_gb": 8.0},
        # the measured peak (with the KV cache) is above oMLX's figure: the peak decides
        {**turn, "model": "measured", "llm_model_gb": 12.0, "llm_server_peak_gb": 15.0},
        # an older run, without oMLX's figure
        {**turn, "model": "old", "llm_server_peak_gb": 15.0},
    ]
    rows = bench.model_rows(results, ["missed", "measured", "old"], 16, 0.5)
    assert [(row[-4], row[-1]) for row in rows] == [
        ("27.6", "no (27.6)"),
        ("12.0", "yes (14.5)"),
        ("-", "yes (14.5)"),
    ]


def test_append_refuses_another_memory_measure(tmp_path: Path) -> None:
    bench = load_bench()
    (tmp_path / "meta.json").write_text(json.dumps({"models": ["a"], "sampling": {}, "cases": []}))
    with pytest.raises(SystemExit, match="measured memory another way"):
        bench.append_meta(tmp_path, {"b": {}}, {"b": "b"}, [])


def test_model_manager_only_for_omlx() -> None:
    bench = load_bench()
    fake = LLMSettings(backend="fake")
    assert bench.ModelManager.connect(fake) is None
    other = httpx.MockTransport(lambda request: httpx.Response(404))
    assert bench.ModelManager.connect(LLMSettings(base_url="http://x/v1"), other) is None


def test_one_model_in_two_configurations_with_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AXIOM_LLM_BACKEND", "fake")
    bench = load_bench()
    out = tmp_path / "run"
    common = ["--home", str(tmp_path / "home"), "--models", "fake-robot", "--runs", "1",
              "--cases", "pelican", "--out", str(out)]  # fmt: skip
    bench.main([*common, "--label", "plain"])
    with pytest.raises(SystemExit):
        bench.main([*common, "--label", "mtp"])
    assert "not empty (use --append" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="already in"):
        bench.main([*common, "--label", "plain", "--append"])
    with pytest.raises(SystemExit, match="sampling differs"):
        bench.main([*common, "--label", "mtp", "--append", "--temperature", "1"])
    bench.main([*common, "--label", "mtp", "--append"])
    results = [json.loads(line) for line in (out / "results.jsonl").read_text().splitlines()]
    assert [(r["model"], r["model_id"]) for r in results] == [
        ("plain", "fake-robot"),
        ("mtp", "fake-robot"),
    ]
    assert all(r["output_chars"] > 0 for r in results)
    meta = json.loads((out / "meta.json").read_text())
    assert meta["models"] == ["plain", "mtp"] and len(meta["phases"]) == 2
    assert meta["model_ids"] == {"plain": "fake-robot", "mtp": "fake-robot"}
    report = (out / "report.html").read_text()
    assert "Output ch/s" in report and "<td>plain</td>" in report and "<td>mtp</td>" in report
    assert sorted(p.name for p in (out / "svg").iterdir()) == [
        "pelican-r1-mtp.svg",
        "pelican-r1-plain.svg",
    ]


def test_label_needs_one_model(tmp_path: Path) -> None:
    bench = load_bench()
    with pytest.raises(SystemExit):
        bench.main(["--models", "a", "b", "--label", "x", "--dry-run"])


PRIVATE = """
defaults:
  size: {width_mm: 100, height_mm: 100}
  tools: [{layer: 1, kind: pen, name: pen, width_mm: 0.3, color: "#111111"}]
cases:
  - id: secret
    request: A fresh combination
    checklist: [Point one, Point two]
"""


def test_private_cases_are_added_and_marked(tmp_path: Path) -> None:
    bench = load_bench()
    private = tmp_path / "private-cases.yaml"
    private.write_text(PRIVATE)
    cases = bench.load_cases([bench.CASES_FILE, private], ["pelican", "secret"])
    assert [(c.id, c.private, c.control) for c in cases] == [
        ("pelican", False, True),
        ("secret", True, False),
    ]
    assert cases[1].size == {"width_mm": 100, "height_mm": 100}  # its own file's defaults
    assert cases[1].checklist == ["Point one", "Point two"]
    with pytest.raises(SystemExit, match="appears twice"):
        bench.load_cases([private, private], None)


def test_report_has_checklists_and_marks_control_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AXIOM_LLM_BACKEND", "fake")
    bench = load_bench()
    private = tmp_path / "private-cases.yaml"
    private.write_text(PRIVATE)
    out = tmp_path / "run"
    common = ["--home", str(tmp_path / "home"), "--models", "fake-robot", "--runs", "1",
              "--cases-file", str(bench.CASES_FILE), "--cases-file", str(private),
              "--cases", "pelican,secret", "--out", str(out)]  # fmt: skip
    bench.main([*common, "--label", "a"])
    bench.main([*common, "--label", "b", "--append"])
    report = (out / "report.html").read_text()
    assert "pelican (control) · run 1" in report and "secret (private) · run 1" in report
    # five pelican points and two secret points, for both drawings of each pair
    assert report.count('class="check"') == 2 * (5 + 2)
    assert report.count('data-control="1"') == 2 * 5
    meta = json.loads((out / "meta.json").read_text())
    assert [c["id"] for c in meta["cases"] if c["private"]] == ["secret"]


TRUNCATING = """
defaults:
  size: {width_mm: 100, height_mm: 100}
  tools: [{layer: 1, kind: pen, name: pen, width_mm: 0.3, color: "#111111"}]
cases:
  - id: runaway
    request: A rose, truncate
"""


def test_thinking_budget_and_rescued_turns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AXIOM_LLM_BACKEND", "fake")
    bench = load_bench()
    cases = tmp_path / "cases.yaml"
    cases.write_text(TRUNCATING)
    out = tmp_path / "run"
    bench.main(
        ["--home", str(tmp_path / "home"), "--models", "fake-robot", "--runs", "1",
         "--cases-file", str(cases), "--thinking-budget", "1000", "--out", str(out)]
    )  # fmt: skip
    meta = json.loads((out / "meta.json").read_text())
    assert meta["sampling"]["fake-robot"]["thinking_budget"] == 1000
    settings = bench.load_settings(out / "home")
    assert settings.llm.for_model("fake-robot").thinking_budget == 1000
    [result] = [json.loads(line) for line in (out / "results.jsonl").read_text().splitlines()]
    assert result["rescued"] is True and result["final_ok"]
    assert "<th>Rescued</th>" in (out / "report.html").read_text()


def test_sampling_per_model_from_the_models_file() -> None:
    bench = load_bench()
    entries = bench.load_model_sampling(bench.MODELS_FILE)
    flags = bench.argparse.Namespace(
        temperature=None, top_p=None, top_k=None, max_tokens=None, thinking_budget=None
    )
    qwen = bench.sampling_for("Qwen3.8-27B-8bit", entries, flags)
    gemma = bench.sampling_for("gemma-4-31b-it-6bit", entries, flags)
    other = bench.sampling_for("some-model", entries, flags)
    assert qwen == {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "max_tokens": 16_000}
    assert (gemma["temperature"], gemma["top_k"]) == (1.0, 64)
    assert gemma["extra"] == {"chat_template_kwargs": {"enable_thinking": True}}
    assert other == bench.DEFAULT_SAMPLING
    flags.temperature, flags.thinking_budget = 0.3, 8000  # the command line wins, for all
    gemma = bench.sampling_for("Gemma-4-31B-it-6bit", entries, flags)
    assert (gemma["temperature"], gemma["top_k"], gemma["thinking_budget"]) == (0.3, 64, 8000)
    data = bench.bench_settings(LLMSettings(), {"gemma-4-31b-it-6bit": gemma}, 1200)
    sent = LLMSettings.model_validate(data["llm"]).for_model("gemma-4-31b-it-6bit")
    assert sent.extra == {
        "top_p": 0.95,
        "top_k": 64,
        "chat_template_kwargs": {"enable_thinking": True},
    }


def test_models_file_refuses_unknown_keys(tmp_path: Path) -> None:
    bench = load_bench()
    bad = tmp_path / "models.yaml"
    bad.write_text("models:\n  - match: x*\n    temprature: 1\n")
    with pytest.raises(SystemExit, match="unknown keys temprature"):
        bench.load_model_sampling(bad)
    assert bench.load_model_sampling(tmp_path / "missing.yaml") == []


def test_append_another_model_with_its_own_sampling(tmp_path: Path) -> None:
    bench = load_bench()
    flat = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "max_tokens": 16_000}
    (tmp_path / "meta.json").write_text(json.dumps({  # an older run: one sampling for all
        "models": ["a"], "model_ids": {"a": "a"}, "sampling": flat, "cases": [],
        "memory_measure": bench.MEMORY_MEASURE,
    }))  # fmt: skip
    other = {**flat, "temperature": 1.0}
    meta = bench.append_meta(tmp_path, {"g": other}, {"g": "g"}, [])
    assert meta["sampling"] == {"a": flat, "g": other}
    with pytest.raises(SystemExit, match="sampling differs from a's"):
        bench.append_meta(tmp_path, {"a2": other}, {"a2": "a"}, [])


def test_probe_verdicts() -> None:
    bench = load_bench()
    assert bench.probe_verdict("Let me see.", "45 mm.").startswith("OK")
    assert bench.probe_verdict("", "45 mm.").startswith("no thinking")
    gemma = "<|channel>thought\nThe sides grow by 5 mm.<channel|>The 8th side is 45 mm."
    assert "thinking markup in the answer" in bench.probe_verdict("", gemma)
    assert "thinking markup" in bench.probe_verdict("", "<think>hm</think>45 mm")


def test_probe_with_the_fake_llm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AXIOM_LLM_BACKEND", "fake")
    bench = load_bench()
    bench.main(["--home", str(tmp_path / "home"), "--models", "fake-robot", "--probe"])
    printed = capsys.readouterr().out
    assert "fake-robot: temperature 0.6" in printed
    assert "OK: the thinking arrives apart from the answer" in printed
    assert not (tmp_path / "home").exists() or not any((tmp_path / "home").iterdir())


def _two_layer_svg(front, back, polyline: bool = False) -> str:
    from axiom.draw import Drawing

    tools = [
        {"layer": 1, "kind": "pen", "width_mm": 0.3, "color": "#111111"},
        {"layer": 2, "kind": "pen", "width_mm": 0.3, "color": "#a8b0b8"},
    ]
    d = Drawing(200, 200, tools)
    if polyline:  # the same edges, drawn as one path
        d.layer(1).polyline([front[0][0], *(q for _, q in front)])
    else:
        for p, q in front:
            d.layer(1).line(*p, *q)
    for p, q in back:
        d.layer(2).line(*p, *q)
    return d.to_svg()


def test_reference_match_scores_edges_per_layer() -> None:
    bench = load_bench()
    front = [((20, 20), (60, 20)), ((60, 20), (60, 60)), ((60, 60), (20, 60))]
    back = [((100, 100), (150, 120)), ((150, 120), (120, 170))]
    reference = _two_layer_svg(front, back)

    assert bench.reference_match(reference, reference) == 1.0
    # Reversed edges, drawn as one polyline, off by less than the tolerance: still a match.
    shifted = [((q[0] + 0.2, q[1]), (p[0] + 0.2, p[1])) for p, q in back]
    assert bench.reference_match(_two_layer_svg(front, shifted, polyline=True), reference) == 1.0
    # One edge on the wrong layer: 4 of 5 found, plus 1 that is not in the reference.
    moved = _two_layer_svg(front[:2], back + front[2:])
    assert bench.reference_match(moved, reference) == round(4 / 6, 3)
    # An edge too many, an edge missing, no drawing at all.
    assert bench.reference_match(
        _two_layer_svg(front, [*back, ((5, 5), (9, 9))]), reference
    ) == round(5 / 6, 3)
    assert bench.reference_match(_two_layer_svg(front, back[:1]), reference) == round(4 / 5, 3)
    assert bench.reference_match(None, reference) == 0.0


def test_geodesic_ball_reference() -> None:
    bench = load_bench()
    (case,) = bench.load_cases([bench.CASES_FILE], ["geodesic-ball"])
    assert case.reference
    result = bench.run_generator(
        case.reference, case.size["width_mm"], case.size["height_mm"], case.tools
    )
    assert result.ok, result.error
    segments = bench.layer_segments(result.svg)
    assert (len(segments[1]), len(segments[2])) == (207, 273)


def test_report_scores_against_the_reference(tmp_path: Path) -> None:
    bench = load_bench()
    (case,) = bench.load_cases([bench.CASES_FILE], ["geodesic-ball"])
    reference = bench.run_generator(case.reference, 200, 200, case.tools).svg
    (tmp_path / "svg").mkdir()
    (tmp_path / "svg" / "right.svg").write_text(reference)
    (tmp_path / "svg" / "empty.svg").write_text(_two_layer_svg([], [((5, 5), (9, 9))]))
    row = {"case": "geodesic-ball", "run": 1, "state": "done", "final_ok": True}
    results = [
        {**row, "model": "a", "svg": "svg/right.svg"},
        {**row, "model": "b", "svg": "svg/empty.svg"},
        {**row, "model": "b", "run": 2, "svg": None, "state": "timeout", "final_ok": False},
    ]
    # A run from before cases had references: meta holds no script, so the cases file's is used.
    meta = {"cases": [{k: v for k, v in vars(case).items() if k not in ("reference", "start_svg")}]}
    bench.score_references(tmp_path, results, meta)
    assert [r["reference_match"] for r in results] == [1.0, 0.0, 0.0]
