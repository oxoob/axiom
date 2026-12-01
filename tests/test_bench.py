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
    cases = bench.load_cases(bench.CASES_FILE, None)
    assert len(cases) >= 5
    assert any(c.keep_intact for c in cases) and any(c.ambiguous for c in cases)
    bench.prepare_starts(cases)  # every start script runs and gives an SVG
    assert all(c.start_svg for c in cases if c.start)


def test_models_alternate() -> None:
    bench = load_bench()
    cases = bench.load_cases(bench.CASES_FILE, ["rose", "hilbert"])
    order = [(run, case.id, model) for run, case, model in bench.plan(cases, ["a", "b"], 2)]
    assert order[:4] == [
        (1, "rose", "a"),
        (1, "rose", "b"),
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
         "--cases", "rose,keep-intact", "--out", str(out)]
    )  # fmt: skip
    results = [json.loads(line) for line in (out / "results.jsonl").read_text().splitlines()]
    assert [r["case"] for r in results] == ["rose", "keep-intact"]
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
        bench.append_meta(tmp_path, ["b"], {}, [])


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
              "--cases", "rose", "--out", str(out)]  # fmt: skip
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
        "rose-r1-mtp.svg",
        "rose-r1-plain.svg",
    ]


def test_label_needs_one_model(tmp_path: Path) -> None:
    bench = load_bench()
    with pytest.raises(SystemExit):
        bench.main(["--models", "a", "b", "--label", "x", "--dry-run"])
