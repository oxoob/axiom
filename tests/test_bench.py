"""Smoke test for scripts/bench_models.py with the fake LLM."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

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
