"""Smoke test for scripts/bench_models.py with the fake LLM."""

import importlib.util
import json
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
                {"id": m, "loaded": m in self.loaded, "pinned": m in self.pinned}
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
