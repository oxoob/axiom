"""Spike: software pause, resume and live progress with the NextDraw Python API.

Answers four questions before the Plot Dashboard is designed:
  1. Can a running plot be paused from software, and how fast does the machine stop?
  2. Does the returned SVG resume (res_plot) where the plot stopped?
  3. Can live progress be read while plot_run() is running?
  4. Which worker model works: a thread in the server process (method "thread":
     NextDraw.transmit_pause_request() from another thread), or a subprocess that gets
     SIGINT (method "signal": keyboard_pause=True in the child's main thread)?

Progress is read from nd.plot_status.stats (pen-up + pen-down travel). That is library
internal (nextdrawcore), not public API; the spike checks that it works with 1.7.5.
Seen in preview: during res_plot the counter starts at 0, then jumps to the pause point
once the already-plotted part has been skipped, then continues to the full total.

On the Plotter Host, with the plotter attached and paper loaded (or --no-ink):
    make ssh-run CMD='uv run python scripts/spikes/plot_control.py --no-ink'
    make ssh-run CMD='uv run python scripts/spikes/plot_control.py --method signal --no-ink'
Offline, without hardware (plot preview simulation; a pause can only be requested if the
simulation runs long enough for the monitor to see progress):
    uv run python scripts/spikes/plot_control.py --preview

Results are printed and written to --out (default: spike-out/): report.json, the test SVG,
the paused SVG (with resume data) and progress samples (progress.jsonl).
"""

from __future__ import annotations

import argparse
import json
import math
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from nextdraw import NextDraw

ERROR_CODES = {
    0: "ok",
    101: "failed to connect",
    102: "stopped by pause button",
    103: "stopped by software/keyboard pause",
    104: "lost USB connection",
    105: "lost power",
    106: "homing failed",
}


# --- Test artwork -----------------------------------------------------------------------


def test_svg(rings: int, spacing_mm: float, margin_mm: float) -> str:
    """Concentric circles, one path each (so the plot has pen lifts), near the Home corner."""
    radius_max = rings * spacing_mm
    size = 2 * (radius_max + margin_mm)
    c = size / 2
    circles = "\n".join(
        f'    <circle cx="{c:.2f}" cy="{c:.2f}" r="{(i + 1) * spacing_mm:.2f}" '
        'fill="none" stroke="black"/>'
        for i in range(rings)
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="{size:.2f}mm" height="{size:.2f}mm" viewBox="0 0 {size:.2f} {size:.2f}">
  <g inkscape:groupmode="layer" inkscape:label="1 rings">
{circles}
  </g>
</svg>
"""


# --- NextDraw helpers -------------------------------------------------------------------


def configure(nd: NextDraw, args: argparse.Namespace) -> None:
    """Options shared by every run; must be set after plot_setup()."""
    nd.options.model = args.model
    nd.options.preview = args.preview
    nd.options.report_time = True
    nd.options.homing = not args.no_homing
    if args.port:
        nd.options.port = args.port
    if args.speed:
        nd.options.speed_pendown = args.speed
    if args.no_ink:
        # Pen never reaches the paper: pen-down height equals pen-up height.
        nd.options.pen_pos_down = nd.options.pen_pos_up


def travel_mm(nd: NextDraw) -> float | None:
    """Live pen-up + pen-down travel on the current page (library internal)."""
    try:
        stats = nd.plot_status.stats
        return 25.4 * (stats.up_travel_inch + stats.down_travel_inch)
    except AttributeError:
        return None


@dataclass
class RunResult:
    label: str
    method: str
    error_code: int = 0
    error: str = "ok"
    wall_s: float = 0.0
    pause_requested_at_s: float | None = None
    progress_at_request_mm: float | None = None
    stop_latency_s: float | None = None
    progress_at_end_mm: float | None = None
    samples: int = 0
    monotonic: bool = True
    first_sample_mm: float | None = None
    distance_total_m: float | None = None
    time_estimate_s: float | None = None
    output_svg: str | None = field(default=None, repr=False)


class Monitor:
    """Samples progress and decides when to request a pause."""

    def __init__(self, label: str, total_mm: float, args: argparse.Namespace, log) -> None:
        self.label = label
        self.total_mm = total_mm
        self.args = args
        self.log = log
        self.start = time.monotonic()
        self.values: list[float] = []
        self.pause_requested_at: float | None = None
        self.progress_at_request: float | None = None

    def sample(self, value: float | None) -> None:
        if value is None:
            return
        t = time.monotonic() - self.start
        self.values.append(value)
        pct = 100 * value / self.total_mm if self.total_mm else math.nan
        self.log(
            {
                "run": self.label,
                "t": round(t, 3),
                "travel_mm": round(value, 1),
                "pct": round(pct, 1),
            }
        )
        if self.args.progress:
            print(f"  [{self.label}] {t:6.1f} s  {value:8.1f} mm  {pct:5.1f} %", flush=True)

    def should_pause(self, allow: bool) -> bool:
        if not allow or self.pause_requested_at is not None or not self.values:
            return False
        t = time.monotonic() - self.start
        if self.args.pause_after is not None:
            return t >= self.args.pause_after
        return self.values[-1] >= self.args.pause_at * self.total_mm

    def mark_pause(self) -> None:
        self.pause_requested_at = time.monotonic() - self.start
        self.progress_at_request = self.values[-1] if self.values else None

    def fill(self, result: RunResult, ended_at: float) -> None:
        result.wall_s = round(ended_at, 3)
        result.samples = len(self.values)
        result.monotonic = all(b >= a for a, b in zip(self.values, self.values[1:], strict=False))
        result.first_sample_mm = round(self.values[0], 1) if self.values else None
        result.progress_at_end_mm = round(self.values[-1], 1) if self.values else None
        if self.pause_requested_at is not None:
            result.pause_requested_at_s = round(self.pause_requested_at, 3)
            result.stop_latency_s = round(ended_at - self.pause_requested_at, 3)
            if self.progress_at_request is not None:
                result.progress_at_request_mm = round(self.progress_at_request, 1)


# --- Method "thread": plot_run() in a worker thread, pause via transmit_pause_request() --


def run_thread(
    svg: str,
    label: str,
    resume: bool,
    allow_pause: bool,
    total_mm: float,
    args: argparse.Namespace,
    log,
) -> RunResult:
    nd = NextDraw()
    nd.plot_setup(svg)
    configure(nd, args)
    if resume:
        nd.options.mode = "res_plot"
    holder: dict[str, Any] = {}

    def worker() -> None:
        try:
            holder["svg"] = nd.plot_run(True)
        except Exception as exc:
            holder["exc"] = repr(exc)

    monitor = Monitor(label, total_mm, args, log)
    thread = threading.Thread(target=worker, name=f"plot-{label}")
    thread.start()
    while thread.is_alive():
        monitor.sample(travel_mm(nd))
        if monitor.should_pause(allow_pause):
            nd.transmit_pause_request()
            monitor.mark_pause()
            print(f"  [{label}] pause requested", flush=True)
        thread.join(args.interval)
    ended = time.monotonic() - monitor.start
    monitor.sample(travel_mm(nd))

    result = RunResult(label=label, method="thread")
    monitor.fill(result, ended)
    result.error_code = nd.errors.code
    result.error = holder.get("exc") or ERROR_CODES.get(nd.errors.code, "unknown")
    result.distance_total_m = round(nd.distance_total, 4)
    result.time_estimate_s = round(nd.time_estimate, 2)
    result.output_svg = holder.get("svg")
    return result


# --- Method "signal": plot_run() in a child process's main thread, pause via SIGINT ------


def child_main(args: argparse.Namespace) -> int:
    """Child process: plot, stream progress as JSON lines, write the output SVG."""
    svg = Path(args.child_svg).read_text()
    nd = NextDraw()
    nd.plot_setup(svg)
    configure(nd, args)
    if args.child_resume:
        nd.options.mode = "res_plot"
    nd.keyboard_pause = True  # SIGINT becomes a graceful pause (main thread only)
    done = threading.Event()

    def reporter() -> None:
        while not done.wait(args.interval):
            value = travel_mm(nd)
            if value is not None:
                print(json.dumps({"travel_mm": value}), flush=True)

    threading.Thread(target=reporter, daemon=True).start()
    output = nd.plot_run(True)
    done.set()
    Path(args.child_out).write_text(output or "")
    print(
        json.dumps(
            {
                "done": True,
                "travel_mm": travel_mm(nd),
                "code": nd.errors.code,
                "distance_total_m": nd.distance_total,
                "time_estimate_s": nd.time_estimate,
            }
        ),
        flush=True,
    )
    return 0


def run_signal(
    svg: str,
    label: str,
    resume: bool,
    allow_pause: bool,
    total_mm: float,
    args: argparse.Namespace,
    log,
) -> RunResult:
    out_dir = Path(args.out)
    in_path = out_dir / f"{label}-input.svg"
    out_path = out_dir / f"{label}-output.svg"
    in_path.write_text(svg)
    cmd = [
        sys.executable,
        __file__,
        "--child-svg",
        str(in_path),
        "--child-out",
        str(out_path),
        "--model",
        str(args.model),
        "--interval",
        str(args.interval),
    ]
    cmd += ["--preview"] if args.preview else []
    cmd += ["--no-ink"] if args.no_ink else []
    cmd += ["--no-homing"] if args.no_homing else []
    cmd += ["--child-resume"] if resume else []
    cmd += ["--port", args.port] if args.port else []
    cmd += ["--speed", str(args.speed)] if args.speed else []

    monitor = Monitor(label, total_mm, args, log)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, bufsize=1)
    final: dict[str, Any] = {}
    assert proc.stdout is not None
    for line in proc.stdout:
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            print(f"  [{label}] child: {line.rstrip()}", flush=True)
            continue
        if msg.get("done"):
            final = msg
            break
        monitor.sample(msg.get("travel_mm"))
        if monitor.should_pause(allow_pause):
            proc.send_signal(signal.SIGINT)
            monitor.mark_pause()
            print(f"  [{label}] SIGINT sent", flush=True)
    proc.wait()
    ended = time.monotonic() - monitor.start
    monitor.sample(final.get("travel_mm"))

    result = RunResult(label=label, method="signal")
    monitor.fill(result, ended)
    result.error_code = final.get("code", -1)
    result.error = ERROR_CODES.get(result.error_code, f"child exited {proc.returncode}")
    result.distance_total_m = final.get("distance_total_m")
    result.time_estimate_s = final.get("time_estimate_s")
    result.output_svg = out_path.read_text() if out_path.exists() else None
    return result


# --- Main -------------------------------------------------------------------------------


def preview_estimate(svg: str, args: argparse.Namespace) -> tuple[float, float, float]:
    """Offline estimate: (total travel mm, pen-down mm, seconds)."""
    nd = NextDraw()
    nd.plot_setup(svg)
    configure(nd, args)
    nd.options.preview = True
    nd.options.rendering = False
    nd.plot_run()
    return 1000 * nd.distance_total, 1000 * nd.distance_pendown, nd.time_estimate


def resume_distance(svg: str, args: argparse.Namespace) -> float | None:
    """res_read utility: the stored resume position (mm of pen-down travel) in a paused SVG."""
    nd = NextDraw()
    nd.plot_setup(svg)
    configure(nd, args)
    nd.options.mode = "utility"
    nd.options.utility_cmd = "res_read"
    try:
        nd.plot_run()
        return getattr(nd, "res_dist", None)
    except Exception as exc:
        print(f"  res_read failed: {exc!r}")
        return None


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--method", choices=["thread", "signal"], default="thread")
    p.add_argument("--model", type=int, default=9, help="NextDraw model (9 = NextDraw 1117)")
    p.add_argument("--port", help="USB port or machine nickname")
    p.add_argument("--preview", action="store_true", help="offline simulation, no hardware")
    p.add_argument("--no-ink", action="store_true", help="keep the pen up the whole time")
    p.add_argument("--no-homing", action="store_true", help="disable automatic homing")
    p.add_argument("--speed", type=int, help="pen-down speed, 1-100 (default 25)")
    p.add_argument("--rings", type=int, default=12, help="concentric circles in the test art")
    p.add_argument("--spacing", type=float, default=3.0, help="ring spacing in mm")
    p.add_argument(
        "--pause-at",
        type=float,
        default=0.4,
        help="request a pause at this fraction of the estimated travel (default 0.4)",
    )
    p.add_argument(
        "--pause-after",
        type=float,
        help="request a pause after this many seconds instead of --pause-at",
    )
    p.add_argument(
        "--resume-after", type=float, default=3.0, help="seconds to wait before resuming"
    )
    p.add_argument("--no-resume", action="store_true")
    p.add_argument("--interval", type=float, default=0.25, help="progress sample interval, s")
    p.add_argument("--progress", action="store_true", help="print every progress sample")
    p.add_argument("--out", default="spike-out", help="output directory")
    # Internal: child process of --method signal
    p.add_argument("--child-svg", help=argparse.SUPPRESS)
    p.add_argument("--child-out", help=argparse.SUPPRESS)
    p.add_argument("--child-resume", action="store_true", help=argparse.SUPPRESS)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.child_svg:
        return child_main(args)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    progress_log = (out_dir / "progress.jsonl").open("w")

    def log(record: dict[str, Any]) -> None:
        progress_log.write(json.dumps(record) + "\n")

    svg = test_svg(args.rings, args.spacing, margin_mm=5.0)
    (out_dir / "test.svg").write_text(svg)
    total_mm, down_mm, est_s = preview_estimate(svg, args)
    print(
        f"Estimate: {total_mm:.0f} mm travel ({down_mm:.0f} mm pen-down), {est_s:.1f} s"
        f"  | nextdraw {NextDraw().version_string}, model {args.model}, method {args.method}"
        f"{', PREVIEW' if args.preview else ''}{', no ink' if args.no_ink else ''}"
    )

    run = run_thread if args.method == "thread" else run_signal
    report: dict[str, Any] = {
        "nextdraw_version": NextDraw().version_string,
        "args": {k: v for k, v in vars(args).items() if not k.startswith("child")},
        "estimate": {"travel_mm": total_mm, "pendown_mm": down_mm, "time_s": est_s},
    }

    first = run(svg, "first", resume=False, allow_pause=True, total_mm=total_mm, args=args, log=log)
    print(
        f"First run: {first.error} (code {first.error_code}), {first.wall_s} s, "
        f"stop latency {first.stop_latency_s} s, {first.samples} samples"
    )
    report["first"] = {k: v for k, v in asdict(first).items() if k != "output_svg"}

    if first.error_code == 103 and first.output_svg:
        (out_dir / "paused.svg").write_text(first.output_svg)
        res_mm = resume_distance(first.output_svg, args)
        report["res_read_mm"] = res_mm
        print(f"Paused; resume position {res_mm} mm of pen-down travel")
        if not args.no_resume:
            time.sleep(args.resume_after)
            second = run(
                first.output_svg,
                "resume",
                resume=True,
                allow_pause=False,
                total_mm=total_mm,
                args=args,
                log=log,
            )
            print(
                f"Resume run: {second.error} (code {second.error_code}), {second.wall_s} s, "
                f"first sample {second.first_sample_mm} mm, end {second.progress_at_end_mm} mm"
            )
            report["resume"] = {k: v for k, v in asdict(second).items() if k != "output_svg"}
    elif first.pause_requested_at_s is None:
        print("No pause was requested: the run ended before the pause point was observed.")

    progress_log.close()
    (out_dir / "report.json").write_text(json.dumps(report, indent=2))
    print(f"Report: {out_dir / 'report.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
