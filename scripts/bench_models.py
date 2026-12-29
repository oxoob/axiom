"""Compare LLM models on the design loop, with representative design turns.

    uv run python scripts/bench_models.py --dry-run        # show the plan, run nothing
    uv run python scripts/bench_models.py                  # 4-bit vs 8-bit Qwen, 2 runs
    uv run python scripts/bench_models.py --models A B --runs 3 --cases pelican,hilbert
    uv run python scripts/bench_models.py --report-only bench-out/20261124-1700

Cases: scripts/bench/cases.yaml (public), plus scripts/bench/private-cases.yaml when present:
git-ignored, for cases that must stay out of future models' training data (copy it to the
Plotter Host by hand). Cases can carry a checklist, ticked per drawing in the report's blind
comparison; "control" cases are well-known public tests, scored apart from the others.

A case with one right answer can name a reference script (scripts/bench/reference/). The report
runs it and scores each drawing against it, edge by edge and per layer (reference_match). This
happens when the report is built, so --report-only also scores runs made before the case had one.

One model in two configurations (e.g. oMLX's MTP off and on, changed in oMLX between the
runs): name each run with --label and add the second to the first's folder with --append:

    uv run python scripts/bench_models.py --models M --label M-plain --runs 1 --out DIR
    uv run python scripts/bench_models.py --models M --label M+MTP --runs 1 --out DIR --append

The real app runs in this process, on its own data folder (bench-out/<time>/home), with
the simulated plotter: every turn goes through the same design loop, sandbox, SVG check
and plot estimate as in the GUI. The LLM connection (server URL, API key) comes from the
normal configuration ($AXIOM_HOME/config.yaml, or --home); projects there are not touched.

Fairness: every model gets its maker's recommended sampling (scripts/bench/models.yaml;
--temperature, --top-p, --top-k, --max-tokens and --thinking-budget override it for all),
runs are sequential, models alternate (A B, B A, ...), and each model gets a warm-up request
that is not counted, so model loading stays out of the timing.

Before a long run with a new model, --probe asks each model one short question and shows
whether its thinking arrives apart from the answer (and so is timed, shown and rescued):

    uv run python scripts/bench_models.py --models A B --probe
    uv run python scripts/bench_models.py --models A B --probe --thinking-budget 64

Memory: on oMLX, only the model under test is loaded during a turn. Before each turn the
other models are unloaded (pinned ones are left alone and reported), the model is loaded
and warmed up, and oMLX's memory is measured at rest ("loaded") and during the turn ("peak")
as macOS's physical footprint (Activity Monitor's "Memory"; the resident size can miss GPU
memory). oMLX's own figure for the loaded model (its actual_size) is recorded too, and the
memory budget check uses it when it is larger than the measured share. Models that were
loaded before the benchmark are loaded again at the end.
--no-isolate keeps oMLX's own loading and unloading (memory then mixes models).

Speed: "Output ch/s" is the characters the model wrote (reasoning, scripts, reply) per second
of thinking and writing, across repairs: a stand-in for tokens per second that does not depend
on how long an answer is.

Output in the run folder: results.jsonl (written after every run), results.csv, report.html
(summary per model and per case, and a blind A/B sheet to judge the drawings), svg/.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import ctypes.util
import fnmatch
import html
import json
import os
import random
import re
import statistics
import subprocess
import sys
import threading
import time
import warnings
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx
import yaml

from axiom.app import create_app
from axiom.config import LLMSettings, ModelSettings, load_settings
from axiom.llm import LLMError, LLMTruncated, create_client
from axiom.plotter.simulated import SimulatedBackend
from axiom.preview import read_strokes
from axiom.sandbox import resident_bytes, run_generator

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
CASES_FILE = ROOT / "scripts" / "bench" / "cases.yaml"
# Cases kept out of the public repository (and so out of future training data): git-ignored,
# same format, used by default when present.
PRIVATE_CASES_FILE = ROOT / "scripts" / "bench" / "private-cases.yaml"
DEFAULT_MODELS = ["Qwen3.8-27B-4bit", "Qwen3.8-27B-8bit"]
# Recommended sampling per model family; models without an entry get DEFAULT_SAMPLING.
MODELS_FILE = ROOT / "scripts" / "bench" / "models.yaml"
DEFAULT_SAMPLING: dict[str, Any] = {
    "temperature": 0.6,
    "top_p": 0.95,
    "top_k": 20,
    "max_tokens": 16_000,
}
SAMPLING_KEYS = ("temperature", "top_p", "top_k", "max_tokens", "thinking_budget", "extra")
PROBE_PROMPT = (
    "A square spiral starts with a side of 10 mm, and each next side is 5 mm longer. "
    "How long is its 8th side? Think it through, then answer in one sentence."
)
# Thinking markup left in the answer text: the server did not separate this model's thinking.
THINK_MARKUP_RE = re.compile(r"</?think>|<\|?/?(?:think|channel)\b|channel\|>|<\|think\|>", re.I)
POLL_S = 0.25
NA = "-"  # no value
GUESS_MINUTES_PER_RUN = 4
READING_RE = re.compile(r"\bread\b|\bread as\b|interpret|reading|assum|took .{1,40} as", re.I)
SVG_PATH_RE = re.compile(r'\bd="([^"]+)"')


# --- cases ------------------------------------------------------------------------------


@dataclass
class Case:
    id: str
    title: str
    request: str
    size: dict[str, float]
    tools: list[dict[str, Any]]
    start: str | None = None
    expect_layers: list[int] | None = None
    keep_intact: bool = False
    ambiguous: bool = False
    checklist: list[str] = field(default_factory=list)
    control: bool = False  # a well-known public test, likely in the models' training data
    private: bool = False  # from a private cases file
    # A generator script that draws the right answer; the report compares every drawing of
    # the case with it, edge by edge per layer (reference_match).
    reference: str | None = field(default=None, repr=False)
    start_svg: str | None = field(default=None, repr=False)


def default_cases_files() -> list[Path]:
    return [CASES_FILE, *([PRIVATE_CASES_FILE] if PRIVATE_CASES_FILE.exists() else [])]


def read_reference(cases_file: Path, case: dict[str, Any]) -> str | None:
    """The case's reference script; `reference` is a path relative to its cases file."""
    if not case.get("reference"):
        return None
    path = cases_file.parent / case["reference"]
    if not path.is_file():
        raise SystemExit(f"case {case['id']}: reference {path} not found")
    return path.read_text()


def load_cases(paths: list[Path], only: list[str] | None) -> list[Case]:
    """The cases of one or more files, in order; each file has its own defaults."""
    cases: list[Case] = []
    for path in paths:
        data = yaml.safe_load(path.read_text()) or {}
        defaults = data.get("defaults", {})
        for raw in data.get("cases") or []:
            merged = {**defaults, **raw}
            case = Case(
                id=merged["id"],
                title=merged.get("title", merged["id"]),
                request=" ".join(str(merged["request"]).split()),
                size=merged["size"],
                tools=merged["tools"],
                start=merged.get("start"),
                expect_layers=merged.get("expect_layers"),
                keep_intact=bool(merged.get("keep_intact")),
                ambiguous=bool(merged.get("ambiguous")),
                checklist=[" ".join(str(item).split()) for item in merged.get("checklist") or []],
                control=bool(merged.get("control")),
                private=path.resolve() != CASES_FILE.resolve(),
                reference=read_reference(path, merged),
            )
            if any(c.id == case.id for c in cases):
                raise SystemExit(f"case {case.id!r} appears twice ({path})")
            cases.append(case)
    if only:
        unknown = set(only) - {c.id for c in cases}
        if unknown:
            raise SystemExit(f"unknown case(s): {', '.join(sorted(unknown))}")
        cases = [c for c in cases if c.id in only]
    return cases


def prepare_starts(cases: list[Case]) -> None:
    """Run each start script once; its SVG becomes iteration #1 in every run of the case."""
    for case in cases:
        if not case.start:
            continue
        result = run_generator(
            case.start, case.size["width_mm"], case.size["height_mm"], case.tools
        )
        if not result.ok or result.svg is None:
            raise SystemExit(f"case {case.id}: the start script fails: {result.error}")
        case.start_svg = result.svg


def plan(cases: list[Case], models: list[str], runs: int) -> Iterator[tuple[int, Case, str]]:
    """Runs in order: models alternate per case and run, so drift hits both equally."""
    for run in range(1, runs + 1):
        for index, case in enumerate(cases):
            order = models if (run + index) % 2 else list(reversed(models))
            for model in order:
                yield run, case, model


# --- oMLX memory ------------------------------------------------------------------------


class _RUsageInfoV2(ctypes.Structure):  # struct rusage_info_v2 (macOS <sys/resource.h>)
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64)
        for name in (
            "ri_user_time", "ri_system_time", "ri_pkg_idle_wkups", "ri_interrupt_wkups",
            "ri_pageins", "ri_wired_size", "ri_resident_size", "ri_phys_footprint",
            "ri_proc_start_abstime", "ri_proc_exit_abstime", "ri_child_user_time",
            "ri_child_system_time", "ri_child_pkg_idle_wkups", "ri_child_interrupt_wkups",
            "ri_child_pageins", "ri_child_elapsed_abstime", "ri_diskio_bytesread",
            "ri_diskio_byteswritten",
        )
    ]  # fmt: skip


_RUSAGE_INFO_V2 = 2
_libproc: Any = None
if sys.platform == "darwin":
    try:
        _libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib")
    except OSError:
        _libproc = None
# What the oMLX memory figures are: macOS's physical footprint (Activity Monitor's "Memory",
# which includes GPU memory), else the resident size. The resident size can miss most of a
# model: on the Plotter Host it showed 7.4 GB for a 27.6 GB model.
MEMORY_MEASURE = "phys_footprint" if _libproc is not None else "resident"


def footprint_bytes(pid: int) -> int | None:
    """macOS's physical footprint of a process, or None when it cannot be read."""
    if _libproc is None:
        return None
    info = _RUsageInfoV2()
    if _libproc.proc_pid_rusage(pid, _RUSAGE_INFO_V2, ctypes.byref(info)) != 0:
        return None
    return int(info.ri_phys_footprint) or None


def process_bytes(pid: int) -> int | None:
    """A process's memory, measured as MEMORY_MEASURE says."""
    return footprint_bytes(pid) if _libproc is not None else resident_bytes(pid)


def llm_server_pids() -> list[int]:
    try:
        out = subprocess.run(["pgrep", "-f", "omlx-server"], capture_output=True, text=True)
    except OSError:
        return []
    return [int(p) for p in out.stdout.split()]


class MemorySampler(threading.Thread):
    """Peak memory of the local LLM server (oMLX) while a run is going."""

    def __init__(self, pids: list[int]) -> None:
        super().__init__(daemon=True)
        self.pids = pids
        self.peak = 0
        self.stop_event = threading.Event()

    def run(self) -> None:
        while not self.stop_event.wait(0.5):
            total = sum(process_bytes(pid) or 0 for pid in self.pids)
            self.peak = max(self.peak, total)

    def stop(self) -> float | None:
        self.stop_event.set()
        self.join(2)
        return round(self.peak / 1e9, 2) if self.peak else None


def llm_server_gb(pids: list[int]) -> float | None:
    total = sum(process_bytes(pid) or 0 for pid in pids)
    return round(total / 1e9, 2) if total else None


class ModelManager:
    """oMLX's model management API: which models are loaded, load and unload them."""

    def __init__(self, llm: LLMSettings, transport: httpx.BaseTransport | None = None) -> None:
        headers = {"Authorization": f"Bearer {llm.api_key}"} if llm.api_key else {}
        self.http = httpx.Client(
            base_url=llm.base_url.rstrip("/"), headers=headers, timeout=900, transport=transport
        )

    @classmethod
    def connect(
        cls, llm: LLMSettings, transport: httpx.BaseTransport | None = None
    ) -> ModelManager | None:
        """The manager, or None when the server has no oMLX model API."""
        if llm.backend != "openai":
            return None
        manager = cls(llm, transport)
        try:
            manager.status()
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            return None
        return manager

    def status(self) -> list[dict[str, Any]]:
        response = self.http.get("/models/status")
        response.raise_for_status()
        return list(response.json()["models"])

    def loaded(self) -> list[dict[str, Any]]:
        return [m for m in self.status() if m.get("loaded") or m.get("is_loading")]

    def model_gb(self, model: str) -> float | None:
        """oMLX's own figure for a loaded model's memory (its `actual_size`), in GB."""
        for m in self.loaded():
            if m["id"] == model and isinstance(m.get("actual_size"), int | float):
                return round(m["actual_size"] / 1e9, 2)
        return None

    def _path(self, model: str, action: str) -> str:
        return f"/models/{quote(model, safe='')}/{action}"

    def load(self, model: str) -> None:
        self.http.post(self._path(model, "load")).raise_for_status()

    def unload(self, model: str, wait_s: float = 120) -> None:
        self.http.post(self._path(model, "unload")).raise_for_status()
        deadline = time.monotonic() + wait_s  # 202: still aborting requests
        while any(m["id"] == model for m in self.loaded()):
            if time.monotonic() > deadline:
                raise RuntimeError(f"oMLX did not unload {model}")
            time.sleep(0.5)

    def isolate(self, model: str) -> list[str]:
        """Unload every other model, then load `model`. Returns the others still loaded."""
        for other in self.loaded():
            if other["id"] != model and not other.get("pinned"):
                self.unload(other["id"])
        self.load(model)
        return sorted(m["id"] for m in self.loaded() if m["id"] != model)

    def restore(self, before: list[str], bench_models: list[str]) -> None:
        """Best effort: back to the models that were loaded before the benchmark."""
        try:
            for m in self.loaded():
                if m["id"] in bench_models and m["id"] not in before and not m.get("pinned"):
                    self.unload(m["id"])
            for model in before:
                self.load(model)
        except (httpx.HTTPError, RuntimeError) as exc:
            print(f"could not restore the loaded models ({', '.join(before)}): {exc}")


# --- running ----------------------------------------------------------------------------


def load_model_sampling(path: Path) -> list[dict[str, Any]]:
    """The models file's entries (recommended sampling per model family); [] without a file."""
    if not path.exists():
        return []
    entries = (yaml.safe_load(path.read_text()) or {}).get("models") or []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("match"), str):
            raise SystemExit(f"{path}: each entry needs a match pattern")
        if unknown := sorted(set(entry) - {"match", "source", *SAMPLING_KEYS}):
            raise SystemExit(f"{path}: {entry['match']}: unknown keys {', '.join(unknown)}")
    return entries


def sampling_for(
    model: str, entries: list[dict[str, Any]], args: argparse.Namespace
) -> dict[str, Any]:
    """Effective sampling for a model: the defaults, then its entry in the models file, then
    the command line's flags. thinking_budget and extra only when set."""
    sampling = dict(DEFAULT_SAMPLING)
    for entry in entries:
        if fnmatch.fnmatch(model.lower(), entry["match"].lower()):
            sampling.update({k: v for k, v in entry.items() if k in SAMPLING_KEYS})
            break
    for key in SAMPLING_KEYS:
        if key != "extra" and getattr(args, key, None) is not None:
            sampling[key] = getattr(args, key)
    return {k: v for k, v in sampling.items() if v is not None and v != {}}


def sampling_text(sampling: dict[str, Any]) -> str:
    return ", ".join(
        f"{k} {json.dumps(v) if isinstance(v, dict) else v}" for k, v in sampling.items()
    )


def bench_settings(
    source: LLMSettings, samplings: dict[str, dict[str, Any]], timeout: float
) -> dict:
    """The run's config: the source's LLM connection, each model with its own sampling."""
    llm = source.model_dump(mode="json")
    llm["models"] = {
        model: ModelSettings(
            temperature=s["temperature"],
            max_tokens=s["max_tokens"],
            thinking_budget=s.get("thinking_budget"),
            extra={"top_p": s["top_p"], "top_k": s["top_k"], **s.get("extra", {})},
        ).model_dump(mode="json")
        for model, s in samplings.items()
    }
    llm["timeout_s"] = max(llm["timeout_s"], timeout)
    try:
        LLMSettings.model_validate(llm)
    except ValueError as exc:  # pydantic's ValidationError, e.g. a budget too close to max tokens
        raise SystemExit(f"sampling: {exc}") from None
    return {"plotter": {"backend": "simulated"}, "llm": llm}


def warm_up(llm: LLMSettings, model: str) -> float:
    """Load the model: stream until the first token, then stop. Returns seconds."""
    started = time.monotonic()
    client = create_client(llm)
    stream = client.chat(
        [{"role": "user", "content": "Reply with OK."}], model, ModelSettings(max_tokens=256)
    )
    try:
        next(iter(stream), None)
    except Exception as exc:  # a failing warm-up shows up again in the real runs
        print(f"  warm-up {model}: {exc}")
    finally:
        close = getattr(stream, "close", None)
        if close:
            close()
    return round(time.monotonic() - started, 1)


def paths(svg: str | None) -> list[str]:
    return SVG_PATH_RE.findall(svg or "")


def run_once(
    client: TestClient,
    store: Any,
    case: Case,
    model: str,
    run: int,
    args: argparse.Namespace,
    others: list[str] | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    """One design turn. `model` is what the LLM server is asked for; `label` (default: the
    model) is the name the result is stored and reported under."""
    label = label or model
    created = client.post(
        "/api/projects",
        json={"title": f"{case.id} r{run} {label}", "size": case.size, "tools": case.tools},
    )
    created.raise_for_status()
    project = created.json()
    slug = project["slug"]
    parent: int | str | None = None
    if case.start_svg is not None:
        client.post(
            f"/api/projects/{slug}/iterations",
            json={"generator": case.start, "svg": case.start_svg, "parent": None},
        )
        parent = 1

    pids = llm_server_pids()
    loaded_gb = llm_server_gb(pids)
    sampler = MemorySampler(pids)
    sampler.start()
    started = time.monotonic()
    response = client.post(
        f"/api/projects/{slug}/design",
        json={"text": case.request, "parent": parent, "model": model},
    )
    response.raise_for_status()
    phases: dict[str, float] = {}
    last_phase, last_t = "starting", started
    snapshot: dict[str, Any] = {}
    timed_out = False
    while True:
        snapshot = client.get(f"/api/projects/{slug}/design").json()
        now = time.monotonic()
        phase = snapshot.get("phase") or last_phase
        if phase != last_phase:
            phases[last_phase] = phases.get(last_phase, 0) + now - last_t
            last_phase, last_t = phase, now
        if snapshot["state"] != "running":
            break
        if now - started > args.timeout and not timed_out:
            timed_out = True
            client.post(f"/api/projects/{slug}/design/cancel")
        time.sleep(POLL_S)
    total = time.monotonic() - started
    phases[last_phase] = phases.get(last_phase, 0) + time.monotonic() - last_t
    peak_gb = sampler.stop()

    numbers: list[int] = snapshot.get("iterations") or []
    iterations = [store.iteration(slug, n) for n in numbers]
    final = iterations[-1] if iterations else None
    reasoning = sum(
        len(store.iteration_file(slug, it.number, "reasoning").read_text())
        for it in iterations
        if it.has_reasoning
    )
    final_svg = None
    if final is not None and final.has_svg:
        final_svg = store.iteration_file(slug, final.number, "svg").read_text()
    robot = [m for m in store.conversation(slug) if m.role == "robot"]
    reply = robot[-1].text if robot else ""
    scripts = sum(
        len(store.iteration_file(slug, it.number, "generator").read_text()) for it in iterations
    )
    output = reasoning + scripts + sum(len(m.text) for m in robot)
    generating = phases.get("thinking", 0) + phases.get("writing", 0)

    result: dict[str, Any] = {
        "case": case.id,
        "model": label,
        "model_id": model,
        "run": run,
        "state": "timeout" if timed_out else snapshot["state"],
        "total_s": round(total, 1),
        "thinking_s": round(phases.get("thinking", 0), 1),
        "writing_s": round(phases.get("writing", 0), 1),
        "sandbox_s": round(sum(phases.get(p, 0) for p in ("running", "checking", "estimating")), 1),
        "attempts": snapshot.get("attempt") or 0,
        "iterations": len(numbers),
        "first_try_ok": bool(iterations) and iterations[0].status == "ok",
        "final_ok": final is not None and final.status == "ok",
        "made_drawing": bool(iterations),
        "check_warnings": len(final.check["warnings"]) if final and final.check else None,
        "reasoning_chars": reasoning,
        "output_chars": output,
        "output_cps": round(output / generating, 1) if generating > 1 else None,
        # Cut off at max tokens and written from its notes (DesignManager._ask).
        "rescued": bool(snapshot.get("rescues")),
        "error": (snapshot.get("error") or (final.error if final else None) or "")[-300:],
        "reply": reply,
        "summary": final.summary if final else "",
        "estimate_s": (final.estimate or {}).get("time_s") if final else None,
        "points": (final.stats or {}).get("points") if final else None,
        "llm_loaded_gb": loaded_gb,
        "llm_server_peak_gb": peak_gb,
        "other_models": others,
        "slug": slug,
        "svg": None,
        "keep_intact": None,
        "layers_ok": None,
        "stated_reading": None,
    }
    if final_svg is not None:
        name = f"{case.id}-r{run}-{re.sub(r'[^A-Za-z0-9.-]+', '_', label)}.svg"
        (args.out / "svg" / name).write_text(final_svg)
        result["svg"] = f"svg/{name}"
    if case.keep_intact and case.start_svg is not None:
        before, after = paths(case.start_svg), set(paths(final_svg))
        result["keep_intact"] = round(sum(p in after for p in before) / max(1, len(before)), 3)
    if case.expect_layers and final is not None:
        used = {int(layer["layer"]) for layer in (final.stats or {}).get("layers", [])}
        result["layers_ok"] = set(case.expect_layers) <= used
    if case.ambiguous:
        result["stated_reading"] = bool(READING_RE.search(reply))
    return result


def source_llm(args: argparse.Namespace) -> LLMSettings:
    """The LLM connection to benchmark: from --home, or the normal configuration."""
    return load_settings(args.home).llm if args.home else load_settings().llm


def check_available(source: LLMSettings, models: list[str]) -> None:
    try:
        available = create_client(source).models()
    except LLMError as exc:
        raise SystemExit(
            f"LLM server: {exc} (use --home for the data folder with its settings)"
        ) from None
    missing = [m for m in models if m not in available]
    if missing:
        raise SystemExit(
            f"not on the LLM server: {', '.join(missing)} (has: {', '.join(available)})"
        )


def run_bench(args: argparse.Namespace) -> None:
    cases = load_cases(args.cases_file or default_cases_files(), args.cases)
    source = source_llm(args)
    entries = load_model_sampling(MODELS_FILE)
    samplings = {m: sampling_for(m, entries, args) for m in args.models}
    settings_data = bench_settings(source, samplings, args.timeout)  # refuses bad sampling early
    runs = list(plan(cases, args.models, args.runs))
    print(f"{len(cases)} cases × {len(args.models)} models × {args.runs} runs = {len(runs)} turns")
    private = [c.id for c in cases if c.private]
    public = [c.id for c in cases if not c.private]
    print(
        f"cases: {', '.join(public) or 'none public'}"
        + (f"; private: {len(private)} ({', '.join(private)})" if private else "; no private cases")
    )
    print(f"models: {', '.join(args.models)}" + (f" (as {args.label})" if args.label else ""))
    print(f"LLM server {source.base_url} ({source.backend}); sampling:")
    for model, sampling in samplings.items():
        print(f"  {model}: {sampling_text(sampling)}")
    print(
        f"rough duration: ~{len(runs) * GUESS_MINUTES_PER_RUN // 60} h "
        f"{len(runs) * GUESS_MINUTES_PER_RUN % 60} min at ~{GUESS_MINUTES_PER_RUN} min a turn"
    )
    if args.dry_run:
        for run, case, model in runs:
            print(f"  r{run} {case.id:12} {model}")
        return

    check_available(source, args.models)
    prepare_starts(cases)

    out: Path = args.out
    names = [args.label] if args.label else args.models
    model_ids = dict(zip(names, args.models, strict=True))
    by_name = {name: samplings[model] for name, model in model_ids.items()}
    case_list = [{k: v for k, v in vars(c).items() if k != "start_svg"} for c in cases]
    meta: dict[str, Any]
    if args.append:
        meta = append_meta(out, by_name, model_ids, case_list)
    else:
        meta = {
            "started": datetime.now().isoformat(timespec="seconds"),
            "models": names,
            "runs": args.runs,
            "cases": case_list,
            "sampling": by_name,
            "host": os.uname().nodename,
            "memory_budget_gb": args.memory_budget or None,
            "memory_measure": MEMORY_MEASURE,
        }
    meta.setdefault("model_ids", {}).update(model_ids)
    phase = {
        "models": names,
        "started": datetime.now().isoformat(timespec="seconds"),
        "memory_measure": MEMORY_MEASURE,
    }
    meta.setdefault("phases", []).append(phase)
    (out / "svg").mkdir(parents=True, exist_ok=True)
    home = out / "home"
    home.mkdir(exist_ok=True)
    config = home / "config.yaml"
    config.write_text(yaml.safe_dump(settings_data, sort_keys=False))
    os.chmod(config, 0o600)  # holds the API key
    (out / "meta.json").write_text(json.dumps(meta, indent=2))

    with warnings.catch_warnings():  # starlette's notice about httpx versions
        warnings.simplefilter("ignore")
        from fastapi.testclient import TestClient

    settings = load_settings(home)
    app = create_app(settings, backend=SimulatedBackend())
    client = TestClient(app, base_url="http://localhost")  # the app answers to local names
    store = app.state.projects

    manager = None if args.no_isolate else ModelManager.connect(settings.llm)
    before: list[str] = []
    if manager is not None:
        loaded = manager.loaded()
        before = [m["id"] for m in loaded]
        pinned = [m["id"] for m in loaded if m.get("pinned")]
        print("one model at a time: other oMLX models are unloaded during the benchmark")
        for m in loaded:
            if not m.get("pinned"):
                manager.unload(m["id"])
        base = llm_server_gb(llm_server_pids())
        phase["llm_server_base_gb"] = base
        meta.setdefault("llm_server_base_gb", base)  # the first phase's, for the report
        meta["loaded_before"] = before
        meta["pinned"] = pinned
        kept = f" (with pinned {', '.join(pinned)})" if pinned else ""
        print(f"  oMLX without models{kept}: {base} GB")
    meta["isolated"] = manager is not None
    (out / "meta.json").write_text(json.dumps(meta, indent=2))

    try:
        loop(runs, settings.llm, client, store, args, manager, meta, out)
    finally:
        if manager is not None:
            manager.restore(before, args.models)
    phase["finished"] = meta["finished"] = datetime.now().isoformat(timespec="seconds")
    (out / "meta.json").write_text(json.dumps(meta, indent=2))
    write_report(out)


def sampling_by_name(meta: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Sampling per name; older runs stored one sampling for all models."""
    sampling = meta.get("sampling") or {}
    if "temperature" in sampling:
        return {name: sampling for name in meta.get("models", [])}
    return sampling


def append_meta(
    out: Path,
    samplings: dict[str, dict[str, Any]],
    model_ids: dict[str, str],
    cases: list[dict[str, Any]],
) -> dict[str, Any]:
    """The run folder's meta, for adding a run: same cases, new names only, and the same
    sampling as before for a model already in the run (another configuration of it)."""
    meta = json.loads((out / "meta.json").read_text())
    earlier = sampling_by_name(meta)
    for name, sampling in samplings.items():
        for other, model in meta.get("model_ids", {}).items():
            if model == model_ids[name] and earlier.get(other) != sampling:
                raise SystemExit(
                    f"--append: the sampling differs from {other}'s in {out} (also {model}): "
                    f"{sampling_text(earlier.get(other) or {})}"
                )
    names = list(samplings)
    meta["sampling"] = {**earlier, **samplings}
    if [c["id"] for c in meta["cases"]] != [c["id"] for c in cases]:
        raise SystemExit(f"--append: the cases differ from {out}'s")
    if meta.get("memory_measure", "resident") != MEMORY_MEASURE:
        raise SystemExit(f"--append: {out} measured memory another way (as resident memory)")
    if taken := sorted(set(names) & set(meta["models"])):
        raise SystemExit(f"--append: {', '.join(taken)} already in {out} (use --label)")
    meta["models"] = [*meta["models"], *names]
    return meta


def loop(
    runs: list[tuple[int, Case, str]],
    llm: LLMSettings,
    client: TestClient,
    store: Any,
    args: argparse.Namespace,
    manager: ModelManager | None,
    meta: dict[str, Any],
    out: Path,
) -> None:
    warmed: dict[str, list[float]] = meta.setdefault("warm_up_s", {})
    results_file = out / "results.jsonl"
    for number, (run, case, model) in enumerate(runs, start=1):
        name = args.label or model
        others = None
        model_gb = None
        if manager is not None:
            started = time.monotonic()
            others = manager.isolate(model)
            warm_up(llm, model)
            warmed.setdefault(name, []).append(round(time.monotonic() - started, 1))
            model_gb = manager.model_gb(model)
            if others:
                print(f"  still loaded (pinned): {', '.join(others)}")
        elif name not in warmed:
            print(f"warm-up {model} …", flush=True)
            first = warm_up(llm, model)
            warmed[name] = [first]
            print(f"  first token after {first} s")
        print(f"[{number}/{len(runs)}] r{run} {case.id} · {name} …", end=" ", flush=True)
        result = run_once(client, store, case, model, run, args, others, label=name)
        result["llm_model_gb"] = model_gb
        with results_file.open("a") as handle:
            handle.write(json.dumps(result) + "\n")
        status = (
            "ok"
            if result["final_ok"]
            else result["state"]
            if result["state"] != "done"
            else "failed"
        )
        memory = (
            f", model {model_gb or NA} GB, oMLX {result['llm_loaded_gb']} → "
            f"{result['llm_server_peak_gb']} GB"
            if manager is not None
            else ""
        )
        print(
            f"{status}, {result['total_s']} s (thinking {result['thinking_s']} s), "
            f"{result['iterations']} iteration(s), {result['reasoning_chars']} chars reasoning, "
            f"{result['output_cps'] or NA} ch/s{memory}"
        )
        (out / "meta.json").write_text(json.dumps(meta, indent=2))


# --- reference drawings -----------------------------------------------------------------

# How far an edge's ends may lie from the reference's: wide enough for a valid variant of the
# construction (e.g. a geodesic mesh pushed onto the sphere once at the end rather than
# after each split, which moves points up to ~1.5 mm), well under the ~12 mm between corners.
REFERENCE_TOLERANCE_MM = 2.0

Segment = tuple[tuple[float, float], tuple[float, float]]


def layer_segments(svg: str) -> dict[int, list[Segment]]:
    """The drawing's straight pieces per layer: each polyline split at its points."""
    _, _, strokes = read_strokes(svg)
    segments: dict[int, list[Segment]] = {}
    for stroke in strokes:
        pieces = zip(stroke.points, stroke.points[1:], strict=False)
        segments.setdefault(stroke.layer, []).extend((p, q) for p, q in pieces if p != q)
    return segments


def _matcher(segments: list[Segment], tol: float):
    """A test whether a segment matches one of `segments` (either direction), via a grid of
    their midpoints, so large drawings stay fast."""
    grid: dict[tuple[int, int], list[Segment]] = {}
    cell = max(tol * 4, 1.0)

    def key(s: Segment) -> tuple[int, int]:
        return (
            int((s[0][0] + s[1][0]) / 2 // cell),
            int((s[0][1] + s[1][1]) / 2 // cell),
        )

    for s in segments:
        grid.setdefault(key(s), []).append(s)

    def close(p: tuple[float, float], q: tuple[float, float]) -> bool:
        return abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol

    def matches(s: Segment) -> bool:
        gx, gy = key(s)
        return any(
            (close(s[0], t[0]) and close(s[1], t[1])) or (close(s[0], t[1]) and close(s[1], t[0]))
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
            for t in grid.get((gx + dx, gy + dy), ())
        )

    return matches


def reference_match(
    svg: str | None, reference_svg: str, tol: float = REFERENCE_TOLERANCE_MM
) -> float:
    """How closely a drawing matches the reference, 0 to 1: the reference's edges found on the
    same layer, divided by the reference's edges plus the drawing's edges that are not in the
    reference. 1.0 = the same edges on the same layers; no drawing = 0."""
    if not svg:
        return 0.0
    drawn, wanted = layer_segments(svg), layer_segments(reference_svg)
    found = extra = total = 0
    for layer in set(drawn) | set(wanted):
        mine, theirs = drawn.get(layer, []), wanted.get(layer, [])
        total += len(theirs)
        in_drawing, in_reference = _matcher(mine, tol), _matcher(theirs, tol)
        found += sum(in_drawing(s) for s in theirs)
        extra += sum(not in_reference(s) for s in mine)
    return round(found / max(1, total + extra), 3)


def reference_svgs(meta: dict[str, Any]) -> dict[str, str]:
    """Per case id, the reference drawing: from the script stored in the run's meta, or (for
    runs made before cases had references) from the case of the same id in the cases files."""
    scripts = {c["id"]: c["reference"] for c in meta["cases"] if c.get("reference")}
    missing = [c for c in meta["cases"] if not c.get("reference")]
    if missing:
        current = {c.id: c for c in load_cases(default_cases_files(), None)}
        for case in missing:
            known = current.get(case["id"])
            if known is not None and known.reference:
                scripts[case["id"]] = known.reference
    svgs = {}
    for case in meta["cases"]:
        script = scripts.get(case["id"])
        if script is None:
            continue
        size = case["size"]
        result = run_generator(script, size["width_mm"], size["height_mm"], case["tools"])
        if not result.ok or result.svg is None:
            raise SystemExit(f"case {case['id']}: the reference script fails: {result.error}")
        svgs[case["id"]] = result.svg
    return svgs


def score_references(out: Path, results: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    """Set reference_match on each result of a case with a reference."""
    references = reference_svgs(meta)
    for r in results:
        reference = references.get(r["case"])
        if reference is None:
            continue
        svg = (out / r["svg"]).read_text() if r.get("svg") else None
        r["reference_match"] = reference_match(svg, reference)


# --- report -----------------------------------------------------------------------------

CSV_FIELDS = [
    "case", "model", "run", "state", "final_ok", "first_try_ok", "attempts", "iterations",
    "total_s", "thinking_s", "writing_s", "sandbox_s", "reasoning_chars", "output_chars",
    "output_cps", "rescued", "model_id", "keep_intact", "reference_match",
    "layers_ok", "stated_reading", "check_warnings", "estimate_s", "points",
    "llm_model_gb", "llm_loaded_gb", "llm_server_peak_gb", "other_models",
    "summary", "reply", "error", "svg",
]  # fmt: skip


def read_results(out: Path) -> list[dict[str, Any]]:
    lines = (out / "results.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def pct(values: list[Any]) -> str:
    known = [bool(v) for v in values if v is not None]
    return f"{100 * sum(known) / len(known):.0f}%" if known else NA


def med(values: list[Any]) -> str:
    known = [v for v in values if isinstance(v, int | float)]
    return f"{statistics.median(known):.0f}" if known else NA


def model_rows(
    results: list[dict[str, Any]],
    models: list[str],
    budget_gb: float | None = None,
    base_gb: float | dict[str, float | None] | None = None,
) -> list[list[str]]:
    """One row per model. `base_gb`: oMLX's memory without models (per model when the runs
    were made at different times), subtracted from the peak to get the model's own share."""
    rows = []
    for model in models:
        base = base_gb.get(model) if isinstance(base_gb, dict) else base_gb
        rs = [r for r in results if r["model"] == model]
        keep = [r["keep_intact"] for r in rs if r["keep_intact"] is not None]
        match = [r["reference_match"] for r in rs if r.get("reference_match") is not None]
        exact = sum(m == 1.0 for m in match)
        sizes = [r["llm_model_gb"] for r in rs if r.get("llm_model_gb")]
        loaded = [r["llm_loaded_gb"] for r in rs if r.get("llm_loaded_gb")]
        peaks = [r["llm_server_peak_gb"] for r in rs if r["llm_server_peak_gb"]]
        # The model's own share: its peak minus oMLX's base, but never less than oMLX's own
        # figure for the model, in case the process measurement misses memory.
        shares = [max(peaks) - (base or 0)] if peaks else []
        own = round(max(shares + sizes), 1) if shares or sizes else None
        fits = (
            [NA if own is None else f"{'yes' if own <= budget_gb else 'no'} ({own:.1f})"]
            if budget_gb
            else []
        )
        rows.append(
            [
                model,
                str(len(rs)),
                pct([r["first_try_ok"] for r in rs]),
                pct([r["final_ok"] for r in rs]),
                f"{statistics.mean(r['attempts'] for r in rs):.1f}" if rs else NA,
                str(sum(bool(r.get("rescued")) for r in rs)),
                med([r["total_s"] for r in rs]),
                med([r["thinking_s"] for r in rs]),
                med([r["writing_s"] for r in rs]),
                med([r["reasoning_chars"] for r in rs]),
                med([r.get("output_cps") for r in rs]),
                f"{100 * statistics.mean(keep):.0f}%" if keep else NA,
                f"{100 * statistics.mean(match):.0f}% ({exact}/{len(match)} exact)"
                if match
                else NA,
                pct([r["stated_reading"] for r in rs]),
                pct([r["layers_ok"] for r in rs]),
                f"{statistics.median(sizes):.1f}" if sizes else NA,
                f"{statistics.median(loaded):.1f}" if loaded else NA,
                f"{max(peaks):.1f}" if peaks else NA,
                *fits,
            ]
        )
    return rows


def phase_bases(meta: dict[str, Any]) -> dict[str, float | None]:
    """oMLX's memory without models, per model: from the run (phase) that measured it."""
    bases: dict[str, float | None] = {m: meta.get("llm_server_base_gb") for m in meta["models"]}
    for phase in meta.get("phases", []):
        for model in phase["models"]:
            bases[model] = phase.get("llm_server_base_gb", bases.get(model))
    return bases


def table(head: list[str], rows: list[list[str]]) -> str:
    th = "".join(f"<th>{html.escape(h)}</th>" for h in head)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in row) + "</tr>" for row in rows
    )
    return f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>"


def write_report(out: Path) -> None:
    results = read_results(out)
    meta = json.loads((out / "meta.json").read_text())
    models: list[str] = meta["models"]
    score_references(out, results, meta)
    with (out / "results.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)

    budget = meta.get("memory_budget_gb")
    measure = {
        "phys_footprint": "physical footprint (Activity Monitor's Memory)",
        "resident": "resident memory (can miss GPU memory)",
    }[meta.get("memory_measure", "resident")]
    summary = table(
        [
            "Model", "Turns", "OK first try", "OK in the end", "Attempts (avg)", "Rescued",
            "Total s (median)", "Thinking s", "Writing s", "Reasoning chars", "Output ch/s",
            "Kept #1 intact", "Matches reference", "Stated reading", "Layers used",
            "Model GB (oMLX)", "Loaded GB", "Peak GB",
            *([f"Model ≤ {budget:g} GB"] if budget else []),
        ],
        model_rows(results, models, budget, phase_bases(meta)),
    )  # fmt: skip
    if meta.get("isolated"):
        base = meta.get("llm_server_base_gb")
        pinned = meta.get("pinned") or []
        memory_note = (
            f"Memory: oMLX's {measure} with only this model loaded. Model GB = oMLX's own "
            "figure for the loaded model (its actual_size); Loaded = oMLX after the warm-up, "
            "before the turn (median); Peak = highest during a turn (grows with the context). "
            f"oMLX without models: {base if base is not None else NA} GB; "
            '"Model ≤ budget" compares the peak minus that (the model\'s own share), or '
            "Model GB when that is larger"
            + (f", with pinned {', '.join(pinned)} still loaded" if pinned else "")
            + "."
        )
    else:
        memory_note = (
            f"Memory: oMLX's {measure}; other models were not unloaded, so it can include "
            "them (or memory a just-unloaded model had not yet released)."
        )
    case_ids = list(dict.fromkeys(r["case"] for r in results))
    cases = {c["id"]: c for c in meta["cases"]}

    def case_name(case_id: str) -> str:
        case = cases.get(case_id, {})
        marks = [m for m in ("control", "private") if case.get(m)]
        return case_id + (f" ({', '.join(marks)})" if marks else "")

    per_case_rows = []
    for case_id in case_ids:
        row = [case_name(case_id)]
        for model in models:
            rs = [r for r in results if r["case"] == case_id and r["model"] == model]
            match = [r["reference_match"] for r in rs if r.get("reference_match") is not None]
            row.append(
                f"{sum(r['final_ok'] for r in rs)}/{len(rs)} ok · "
                f"{med([r['total_s'] for r in rs])} s · "
                f"{med([r['reasoning_chars'] for r in rs])} ch"
                + (" · reference " + ", ".join(f"{100 * m:.0f}%" for m in match) if match else "")
            )
        per_case_rows.append(row)
    per_case = table(["Case", *models], per_case_rows)

    # Blind sheet: per case and run, the models' drawings as A/B in a random order.
    rng = random.Random(meta.get("started", "axiom"))
    pairs_html, key = [], {}
    runs = sorted({r["run"] for r in results})
    for case_id in case_ids:
        for run in runs:
            rs = {r["model"]: r for r in results if r["case"] == case_id and r["run"] == run}
            if len(rs) < 2:
                continue
            order = list(rs)
            rng.shuffle(order)
            pair = f"{case_id}-r{run}"
            key[pair] = order
            case = cases.get(case_id, {})
            control = "1" if case.get("control") else "0"
            cells = []
            for slot, (label, model) in enumerate(zip("AB", order, strict=False)):
                r = rs[model]
                checks = "".join(
                    f'<label><input type="checkbox" class="check" data-pair="{pair}" '
                    f'data-slot="{slot}" data-control="{control}"> {html.escape(item)}</label>'
                    for item in case.get("checklist") or []
                )
                image = (
                    f'<img src="{html.escape(r["svg"])}" alt="{label}">'
                    if r["svg"]
                    else '<div class="none">no drawing</div>'
                )
                cells.append(
                    f"<figure><figcaption><b>{label}</b></figcaption>{image}"
                    + (f'<div class="checklist">{checks}</div>' if checks else "")
                    + f'<p class="reply">{html.escape(r["reply"])}</p></figure>'
                )
            choices = "".join(
                f'<label><input type="radio" name="{pair}" value="{v}"> {t}</label>'
                for v, t in (("A", "A better"), ("=", "equal"), ("B", "B better"))
            )
            request = html.escape(case.get("request", ""))
            pairs_html.append(
                f'<section class="pair"><h3>{html.escape(case_name(case_id))} · run {run}</h3>'
                f'<p class="request">{request}</p><div class="images">{"".join(cells)}</div>'
                f'<div class="choices">{choices}</div></section>'
            )

    started = html.escape(str(meta.get("started", "")))
    host = html.escape(str(meta.get("host", "")))
    loads = {
        m: med(v if isinstance(v, list) else [v]) for m, v in meta.get("warm_up_s", {}).items()
    }
    warm = html.escape(", ".join(f"{m} {s} s" for m, s in loads.items()) or NA)
    sampling = "<br>".join(
        f"{html.escape(name)}: {html.escape(sampling_text(values))}"
        for name, values in sampling_by_name(meta).items()
    )
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>axiom model benchmark</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 1.5rem; max-width: 80rem; color: #1d1c1a; }}
table {{ border-collapse: collapse; margin: 0.5rem 0 1.5rem; font-size: 0.9rem; }}
th, td {{ border: 1px solid #ddd; padding: 0.3rem 0.6rem; text-align: left; }}
th {{ background: #f4f1ea; }}
.pair {{ border-top: 1px solid #ddd; padding: 0.75rem 0; }}
.images {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }}
figure {{ margin: 0; }}
img, .none {{ width: 100%; aspect-ratio: 1; object-fit: contain; background: #fff;
  border: 1px solid #ccc; display: flex; align-items: center; justify-content: center; }}
.request, .reply {{ font-size: 0.9rem; color: #555; }}
.choices {{ display: flex; gap: 1.5rem; margin-top: 0.5rem; }}
.checklist {{ display: grid; gap: 0.15rem; margin: 0.4rem 0; font-size: 0.9rem; }}
#tally {{ font-weight: 600; }}
</style></head><body>
<h1>Model benchmark</h1>
<p>Started {started} on {host} · {len(results)} turns ·
load and warm-up (median): {warm}</p>
<p><small>Sampling:<br>{sampling}</small></p>
<h2>Per model</h2>{summary}
<p><small>OK = the final iteration runs and passes the plotter check. Attempts include automatic
repairs. Times are medians. "Rescued" = turns cut off at max tokens that then wrote their
answer from the notes so far. "Kept #1 intact" = share of iteration #1's paths still present
(follow-up cases). "Matches reference" = how closely the drawing matches the case's reference
drawing, edge by edge on the same layer (100% = the same edges on the same layers; average over
the cases that have one, with the number of exact matches). "Stated reading" = the reply
names the reading it chose (ambiguous case).
"Layers used" = all expected layers drawn. {html.escape(memory_note)}</small></p>
<h2>Per case</h2>{per_case}
<h2>Blind comparison</h2>
<p>Judge each pair on how well the drawing matches the request, and tick the checklist points
each drawing meets, then reveal which model was which. The choices are not saved.
Control cases are well-known public tests that models may have been trained on: a model that
scores clearly better there than on the other cases has likely learned that test.</p>
{"".join(pairs_html) or "<p>Needs at least two models.</p>"}
<p><button id="reveal">Reveal and count</button> <span id="tally"></span></p>
<script>
const key = {json.dumps(key)};
document.getElementById('reveal').onclick = () => {{
  const wins = {{}}; let equal = 0, open = 0;
  for (const [pair, order] of Object.entries(key)) {{
    const choice = document.querySelector(`input[name="${{pair}}"]:checked`);
    const section = document.querySelector(`input[name="${{pair}}"]`).closest('section');
    section.querySelectorAll('figcaption b')
      .forEach((b, i) => (b.textContent = `${{'AB'[i]}}: ${{order[i]}}`));
    if (!choice) {{ open++; continue; }}
    if (choice.value === '=') {{ equal++; continue; }}
    const model = order[choice.value === 'A' ? 0 : 1];
    wins[model] = (wins[model] || 0) + 1;
  }}
  const score = {{}};  // model -> {{fresh: [ticked, points], control: [ticked, points]}}
  for (const box of document.querySelectorAll('input.check')) {{
    const model = key[box.dataset.pair][Number(box.dataset.slot)];
    const kind = box.dataset.control === '1' ? 'control' : 'fresh';
    const s = (score[model] ||= {{fresh: [0, 0], control: [0, 0]}})[kind];
    s[0] += box.checked ? 1 : 0; s[1] += 1;
  }}
  const part = ([n, of]) => `${{n}}/${{of}} (${{Math.round((100 * n) / of)}}%)`;
  const checklist = Object.entries(score).map(([m, s]) => `${{m}}: ` + [
    s.fresh[1] ? `fresh ${{part(s.fresh)}}` : '',
    s.control[1] ? `control ${{part(s.control)}}` : '',
  ].filter(Boolean).join(', ')).join(' · ');
  document.getElementById('tally').textContent = Object.entries(wins)
    .map(([m, n]) => `${{m}}: ${{n}}`).join(' · ') + ` · equal: ${{equal}} · not judged: ${{open}}`
    + (checklist ? ` — checklist: ${{checklist}}` : '');
}};
</script>
</body></html>
"""
    (out / "report.html").write_text(page)
    print(f"report: {out / 'report.html'}")


# --- probe ------------------------------------------------------------------------------


def shorten(text: str, limit: int = 160) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def probe_verdict(reasoning: str, content: str) -> str:
    """Whether a model's thinking reached axiom apart from its answer."""
    if markup := THINK_MARKUP_RE.findall(content):
        return (
            f"thinking markup in the answer text ({', '.join(sorted(set(markup)))}): the server "
            "does not separate this model's thinking, so it is not timed, shown or rescued"
        )
    if reasoning.strip():
        return "OK: the thinking arrives apart from the answer"
    return "no thinking: thinking mode seems off for this model (see its extra in models.yaml)"


def probe(args: argparse.Namespace) -> None:
    """One short question per model, with its benchmark sampling: does it think, and does the
    thinking arrive apart from the answer?"""
    source = source_llm(args)
    entries = load_model_sampling(MODELS_FILE)
    samplings = {m: sampling_for(m, entries, args) for m in args.models}
    llm = LLMSettings.model_validate(bench_settings(source, samplings, args.timeout)["llm"])
    check_available(source, args.models)
    manager = None if args.no_isolate else ModelManager.connect(llm)
    before = [m["id"] for m in manager.loaded()] if manager is not None else []
    client = create_client(llm)
    try:
        for model in args.models:
            print(f"{model}: {sampling_text(samplings[model])}")
            if manager is not None:
                manager.isolate(model)
            reasoning = content = cut = ""
            started = time.monotonic()
            try:
                for chunk in client.chat(
                    [{"role": "user", "content": PROBE_PROMPT}], model, llm.for_model(model)
                ):
                    reasoning += chunk.reasoning
                    content += chunk.content
            except LLMTruncated as exc:
                reasoning, content, cut = exc.reasoning, exc.content, " · cut off at max tokens"
            except LLMError as exc:
                print(f"  error: {exc}")
                continue
            print(
                f"  {time.monotonic() - started:.0f} s · thinking {len(reasoning):,} chars · "
                f"answer {len(content):,} chars{cut}"
            )
            print(f"  {probe_verdict(reasoning, content)}")
            if reasoning:
                print(f"  thinking: {shorten(reasoning)}")
            print(f"  answer:   {shorten(content) or NA}")
    finally:
        if manager is not None:
            manager.restore(before, args.models)


# --- main -------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    parser.add_argument("--runs", type=int, default=2, help="runs per case and model")
    parser.add_argument("--cases", type=lambda s: s.split(","), help="comma-separated case ids")
    parser.add_argument(
        "--cases-file", type=Path, action="append",
        help=f"cases file (repeatable; default {CASES_FILE.name}, plus "
        f"{PRIVATE_CASES_FILE.name} when present)",
    )  # fmt: skip
    parser.add_argument("--home", type=Path, help="axiom data folder with the LLM settings")
    parser.add_argument("--out", type=Path, help="run folder (default bench-out/<time>)")
    parser.add_argument("--timeout", type=float, default=1200, help="seconds per turn")
    sampling = f"for every model (default: per model, from {MODELS_FILE.name})"
    parser.add_argument("--temperature", type=float, help=sampling)
    parser.add_argument("--top-p", type=float, help=sampling)
    parser.add_argument("--top-k", type=int, help=sampling)
    parser.add_argument("--max-tokens", type=int, help=sampling)
    parser.add_argument(
        "--thinking-budget", type=int, metavar="TOKENS",
        help="oMLX: tokens of thinking before the answer, for every model (default: none)",
    )  # fmt: skip
    parser.add_argument(
        "--memory-budget", type=float, default=16, metavar="GB",
        help="mark models whose own peak memory (oMLX's minus its base) exceeds this; 0: none",
    )  # fmt: skip
    parser.add_argument(
        "--no-isolate", action="store_true",
        help="do not unload other oMLX models before each turn",
    )  # fmt: skip
    parser.add_argument("--label", help="name the results under this label (one model; e.g. M+MTP)")
    parser.add_argument(
        "--append", action="store_true",
        help="add this run to an existing --out folder (same cases; same sampling for a model "
        "already in it)",
    )  # fmt: skip
    parser.add_argument("--dry-run", action="store_true", help="show the plan only")
    parser.add_argument(
        "--probe", action="store_true",
        help="ask each model one short question: does its thinking arrive apart from the answer?",
    )  # fmt: skip
    parser.add_argument("--report-only", type=Path, metavar="DIR", help="rebuild a report")
    args = parser.parse_args(argv)
    if args.report_only:
        write_report(args.report_only)
        return
    if len(set(args.models)) != len(args.models):
        parser.error("--models: each model once")
    if args.probe:
        probe(args)
        return
    args.out = args.out or ROOT / "bench-out" / datetime.now().strftime("%Y%m%d-%H%M")
    if args.label and len(args.models) != 1:
        parser.error("--label: one model only")
    if args.append and not (args.out and (args.out / "meta.json").exists()):
        parser.error("--append: give --out, a run folder with a meta.json")
    if not args.append and not args.dry_run and args.out.exists() and any(args.out.iterdir()):
        parser.error(f"{args.out} is not empty (use --append to add a run)")
    try:
        run_bench(args)
    except KeyboardInterrupt:
        print("\nstopped; results so far are in", args.out / "results.jsonl")
        if (args.out / "results.jsonl").exists():
            write_report(args.out)
        sys.exit(130)


if __name__ == "__main__":
    main()
