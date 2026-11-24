"""Generator sandbox: runs an LLM-written generator script in a locked-down subprocess.

Layers, from the outside in:

1. a separate process with a wall-clock time limit, started without environment, user
   paths or site-packages (``python -I -S -B``), in its own process group;
2. on macOS, ``sandbox-exec`` with a profile that denies network access, file writes,
   new processes, and reading the home folder (except the Python install and the drawing
   library), so projects, keys and the rest of the user's files are out of reach;
3. resource limits in the child (CPU time, no file writes, no child processes), and a memory
   watchdog in this process that kills the child when its resident memory passes the limit
   (macOS does not enforce RLIMIT_AS);
4. an audit hook in the child that refuses everything outside a short allowlist of events,
   and restricted builtins with an import that only allows a few pure modules.

See ``runner.py`` for the child side. A script can still produce any SVG text, so the result
is treated as untrusted: it is checked, served with a script-blocking CSP, and shown via <img>.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from axiom import draw

logger = logging.getLogger(__name__)

RUNNER = Path(__file__).resolve().parent / "runner.py"
DRAW_PATH = Path(draw.__file__).resolve()
SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
MAX_OUTPUT_BYTES = 64 * 1024 * 1024

OsSandbox = Literal["auto", "required", "off"]


@dataclass
class GeneratorResult:
    ok: bool
    svg: str | None = None
    error: str | None = None
    log: str = ""
    stats: dict[str, Any] = field(default_factory=dict)
    elapsed_s: float = 0.0
    os_sandbox: bool = False  # whether macOS sandbox-exec was used


def os_sandbox_available() -> bool:
    return sys.platform == "darwin" and SANDBOX_EXEC.is_file()


def _quote(path: Path | str) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def sandbox_profile(python: Path) -> str:
    """macOS sandbox profile (SBPL) for one generator run; later rules take precedence."""
    home = Path.home().resolve()
    base = Path(sys.base_prefix).resolve()
    readable = sorted({base, python.parent, RUNNER.parent, DRAW_PATH.parent}, key=str)
    private = [home, Path("/Volumes"), Path("/private/tmp"), Path("/private/var/folders")]
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
        '(allow file-write-data (literal "/dev/null"))',
        "(deny process-fork)",
        "(deny process-exec)",
        f"(allow process-exec (literal {_quote(python)}) (subpath {_quote(base)}))",
        "(deny file-read* " + " ".join(f"(subpath {_quote(p)})" for p in private) + ")",
        "(allow file-read* " + " ".join(f"(subpath {_quote(p)})" for p in readable) + ")",
    ]
    return "\n".join(lines) + "\n"


def python_executable() -> Path:
    # The base interpreter: the child needs no virtual environment (it runs with -S).
    return Path(os.path.realpath(sys.executable))


def run_generator(
    script: str,
    width_mm: float,
    height_mm: float,
    tools: Sequence[dict[str, Any]] = (),
    *,
    timeout_s: float = 30,
    memory_mb: int = 1024,
    os_sandbox: OsSandbox = "auto",
    seed: int = 904,
) -> GeneratorResult:
    """Run a generator script; never raises for problems caused by the script itself."""
    use_os_sandbox = os_sandbox != "off" and os_sandbox_available()
    if os_sandbox == "required" and not use_os_sandbox:
        return GeneratorResult(
            ok=False,
            error="the generator sandbox requires macOS sandbox-exec, which is not available "
            "here (design.os_sandbox = required)",
        )
    python = python_executable()
    command = [str(python), "-I", "-S", "-B", str(RUNNER)]
    if use_os_sandbox:
        command = [str(SANDBOX_EXEC), "-p", sandbox_profile(python), *command]
    job = {
        "script": script,
        "draw_path": str(DRAW_PATH),
        "page": {"width_mm": width_mm, "height_mm": height_mm},
        "tools": list(tools),
        "seed": seed,
        "cpu_s": max(1, int(timeout_s)),
        "memory_mb": memory_mb,
    }
    started = time.monotonic()
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd="/",
        env={"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"},
        start_new_session=True,
    )
    watchdog = _MemoryWatchdog(process, memory_mb)
    watchdog.start()
    try:
        stdout, stderr = process.communicate(json.dumps(job).encode(), timeout=timeout_s + 5)
    except subprocess.TimeoutExpired:
        _kill(process)
        process.communicate()
        return GeneratorResult(
            ok=False,
            error=f"the generator did not finish within {timeout_s:g} s (time limit)",
            elapsed_s=time.monotonic() - started,
            os_sandbox=use_os_sandbox,
        )
    finally:
        watchdog.stop()
        if process.poll() is None:
            _kill(process)
    elapsed = time.monotonic() - started
    if watchdog.exceeded:
        return GeneratorResult(
            ok=False,
            error=f"MemoryError: the generator used more than {memory_mb} MB of memory",
            elapsed_s=elapsed,
            os_sandbox=use_os_sandbox,
        )
    return _parse(process.returncode, stdout, stderr, elapsed, use_os_sandbox, timeout_s)


# --- memory watchdog --------------------------------------------------------------------


class _ProcTaskInfo(ctypes.Structure):  # struct proc_taskinfo (macOS <sys/proc_info.h>)
    _fields_ = [
        ("pti_virtual_size", ctypes.c_uint64),
        ("pti_resident_size", ctypes.c_uint64),
        ("pti_times", ctypes.c_uint64 * 4),  # total/threads user/system time
        ("pti_counters", ctypes.c_int32 * 12),  # policy, faults, pageins, ..., priority
    ]


_PROC_PIDTASKINFO = 4
_libproc: Any = None
if sys.platform == "darwin":
    try:
        _libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib")
    except OSError:
        _libproc = None


def resident_bytes(pid: int) -> int | None:
    """Resident memory of a process, or None when it cannot be read."""
    if _libproc is not None:
        info = _ProcTaskInfo()
        size = _libproc.proc_pidinfo(
            pid, _PROC_PIDTASKINFO, ctypes.c_uint64(0), ctypes.byref(info), ctypes.sizeof(info)
        )
        return int(info.pti_resident_size) if size == ctypes.sizeof(info) else None
    try:
        pages = int(Path(f"/proc/{pid}/statm").read_text().split()[1])
    except (OSError, IndexError, ValueError):
        return None
    return pages * os.sysconf("SC_PAGE_SIZE")


class _MemoryWatchdog(threading.Thread):
    def __init__(self, process: subprocess.Popen[bytes], limit_mb: int, interval_s: float = 0.02):
        super().__init__(name="generator-memory-watchdog", daemon=True)
        self.process = process
        self.limit = limit_mb * 1024 * 1024
        self.interval_s = interval_s
        self.exceeded = False
        self._stop_event = threading.Event()

    def run(self) -> None:
        while not self._stop_event.wait(self.interval_s):
            if self.process.poll() is not None:
                return
            rss = resident_bytes(self.process.pid)
            if rss is not None and rss > self.limit:
                self.exceeded = True
                _kill(self.process)
                return

    def stop(self) -> None:
        self._stop_event.set()


def _kill(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        process.kill()


def _parse(
    code: int, stdout: bytes, stderr: bytes, elapsed: float, sandboxed: bool, timeout_s: float
) -> GeneratorResult:
    data: Any = None
    if len(stdout) <= MAX_OUTPUT_BYTES:
        try:
            data = json.loads(stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = None
    if not isinstance(data, dict):
        if code == -signal.SIGXCPU:
            error = f"the generator used more than {timeout_s:g} s of CPU time (time limit)"
        elif code < 0:
            error = f"the generator was stopped by signal {signal.Signals(-code).name}"
        elif len(stdout) > MAX_OUTPUT_BYTES:
            error = "the generator produced too much output"
        else:
            error = f"the generator process failed (exit code {code})"
        tail = stderr.decode("utf-8", "replace").strip()[-2000:]
        if tail:
            logger.warning("generator stderr: %s", tail)
            if "MemoryError" in tail:
                error = "MemoryError: the generator used more memory than allowed"
        return GeneratorResult(ok=False, error=error, elapsed_s=elapsed, os_sandbox=sandboxed)
    log = str(data.get("log") or "")
    if data.get("ok") is True and isinstance(data.get("svg"), str):
        stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
        return GeneratorResult(
            ok=True, svg=data["svg"], log=log, stats=stats, elapsed_s=elapsed, os_sandbox=sandboxed
        )
    error = str(data.get("error") or "the generator failed without an error message")
    return GeneratorResult(
        ok=False, error=error.strip(), log=log, elapsed_s=elapsed, os_sandbox=sandboxed
    )
