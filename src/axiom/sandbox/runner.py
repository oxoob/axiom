"""Child process of the generator sandbox: runs one generator script and prints the result.

Started as ``python -I -S -B runner.py`` (no site-packages, no environment, no user paths),
optionally under macOS sandbox-exec. It reads a JSON job from stdin and writes one JSON
result to stdout. Inside, in this order:

1. resource limits (CPU time, memory, no file writes, no child processes);
2. the allowed modules are imported, plus the drawing library (loaded from its file path);
3. an audit hook is installed that blocks every event not on a short allowlist: no file
   access, no network, no subprocesses, no imports beyond the allowed modules;
4. the script runs with restricted builtins (no open/input, an import that only allows the
   allowed modules) and ``generate(d)`` is called with a Drawing for the project page.

This file must only use the standard library and must not import the axiom package.
"""

from __future__ import annotations

import builtins
import contextlib
import importlib.util
import io
import json
import linecache
import os
import random
import sys
import traceback
import types

# Modules a generator script may import (and their submodules).
ALLOWED_MODULES = (
    "__future__",
    "bisect",
    "cmath",
    "collections",
    "colorsys",
    "copy",
    "dataclasses",
    "decimal",
    "enum",
    "fractions",
    "functools",
    "heapq",
    "itertools",
    "math",
    "numbers",
    "operator",
    "random",
    "re",
    "statistics",
    "string",
    "typing",
)
DRAW_MODULE = "axiom.draw"
SCRIPT_NAME = "generator.py"

# Audit events that ordinary Python code raises; everything else is refused once the
# script runs (file access, sockets, subprocesses, ctypes, new imports, ...).
ALLOWED_EVENTS = frozenset(
    {
        "builtins.id",
        "compile",
        "exec",
        "object.__delattr__",
        "object.__getattr__",
        "object.__setattr__",
        "sys._getframe",
        "sys._getframemodulename",
        "sys.excepthook",
        "cpython._PySys_ClearAuditHooks",  # interpreter shutdown
    }
)
REMOVED_BUILTINS = ("open", "input", "breakpoint", "help", "exit", "quit", "copyright", "credits")
MAX_LOG_CHARS = 20_000
# Rewriting a function's code or default arguments: refused, so the installed hook (whose
# allowlists are its default arguments) can't be changed even if a script reaches it.
PROTECTED_FUNCTION_ATTRIBUTES = frozenset({"__code__", "__defaults__", "__kwdefaults__"})


class SandboxViolation(PermissionError):
    pass


def set_limits(cpu_s: int, memory_mb: int) -> None:
    """Hard limits; the parent also watches memory, since macOS ignores RLIMIT_AS."""
    import resource

    limits = [
        (resource.RLIMIT_CPU, cpu_s),
        (resource.RLIMIT_FSIZE, 0),  # no writing to files (pipes are not affected)
        (resource.RLIMIT_CORE, 0),
    ]
    memory = memory_mb * 1024 * 1024
    for name in ("RLIMIT_AS", "RLIMIT_DATA", "RLIMIT_RSS"):
        if hasattr(resource, name):
            limits.append((getattr(resource, name), memory))
    if hasattr(resource, "RLIMIT_NPROC"):
        limits.append((resource.RLIMIT_NPROC, 0))
    for limit, value in limits:
        # Some limits are not supported everywhere (macOS); the other layers still apply.
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(limit, (value, value))


def load_draw(path: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(DRAW_MODULE, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the drawing library from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[DRAW_MODULE] = module
    spec.loader.exec_module(module)
    package = types.ModuleType("axiom")
    package.__path__ = []  # a package, so `import axiom.draw` resolves via sys.modules
    setattr(package, "draw", module)  # noqa: B010
    sys.modules["axiom"] = package
    # Tracebacks show library lines without reading the file later (file access is blocked).
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    linecache.cache[path] = (len(source), None, source.splitlines(True), path)
    return module


def allowed_module(name: str) -> bool:
    if name in (DRAW_MODULE, "axiom"):
        return True
    return any(name == m or name.startswith(m + ".") for m in ALLOWED_MODULES)


def make_import(real_import):
    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level != 0 or not allowed_module(name):
            raise ImportError(
                f"import of {name!r} is not allowed in generator scripts; allowed: "
                f"{DRAW_MODULE}, " + ", ".join(ALLOWED_MODULES)
            )
        return real_import(name, globals, locals, fromlist, level)

    return guarded_import


def make_audit_hook():
    """The audit hook, with everything it uses bound now, as default arguments.

    A script can reach this module (e.g. through `random._os.sys.modules`) and change its
    globals, or the builtins module; a hook that looked names up when called could then be
    switched off. This one looks nothing up: its allowlists, `type`, `str` and the exception
    are bound at creation, and the event that would rewrite them (setting a function's
    `__code__` or `__defaults__`) is refused. Import names must be exact `str`s, so a str
    subclass with a custom `__eq__` can't pass the allowlist.

    This layer is defence in depth: the boundary is the OS sandbox (sandbox-exec) around
    the process, which keeps the home folder and the network out of reach even if this
    layer fails."""
    exact = frozenset((DRAW_MODULE, "axiom", *ALLOWED_MODULES))
    prefixes = tuple(name + "." for name in ALLOWED_MODULES)

    def hook(
        event,
        args,
        _allowed=ALLOWED_EVENTS,
        _exact=exact,
        _prefixes=prefixes,
        _protected=PROTECTED_FUNCTION_ATTRIBUTES,
        _type=type,
        _str=str,
        _violation=SandboxViolation,
    ):
        if event == "object.__setattr__":
            if len(args) >= 2 and _type(args[1]) is _str and args[1] in _protected:
                raise _violation(f"not allowed in generator scripts: setting {args[1]}")
            return
        if event in _allowed:
            return
        if event == "import" and args:
            name = args[0]
            if _type(name) is _str and (name in _exact or name.startswith(_prefixes)):
                return
        raise _violation(f"not allowed in generator scripts: {event}")

    return hook


def script_traceback(exc: BaseException) -> str:
    """The traceback, without the runner's own frames."""
    frames = [
        frame for frame in traceback.extract_tb(exc.__traceback__) if frame.filename != __file__
    ]
    lines = ["Traceback (most recent call last):\n"] if frames else []
    lines += traceback.format_list(frames)
    lines += traceback.format_exception_only(type(exc), exc)
    return "".join(lines)


def emit(out: io.TextIOBase, result: dict[str, object]) -> None:
    out.write(json.dumps(result))
    out.flush()


def main() -> int:
    out = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    job = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    set_limits(int(job.get("cpu_s", 30)), int(job.get("memory_mb", 1024)))

    for name in ALLOWED_MODULES:
        __import__(name)
    draw = load_draw(job["draw_path"])
    script = job["script"]
    linecache.cache[SCRIPT_NAME] = (len(script), None, script.splitlines(True), SCRIPT_NAME)
    random.seed(job.get("seed", 904))

    result: dict[str, object] = {"ok": False}
    log = io.StringIO()
    script_builtins = dict(vars(builtins))
    for name in REMOVED_BUILTINS:
        script_builtins.pop(name, None)
    script_builtins["__import__"] = make_import(builtins.__import__)
    namespace: dict[str, object] = {
        "__name__": "generator",
        "__builtins__": script_builtins,
    }

    try:
        code = compile(script, SCRIPT_NAME, "exec")
    except SyntaxError as exc:
        result["error"] = "".join(traceback.format_exception_only(type(exc), exc))
        emit(out, result)
        return 0

    page = job["page"]
    drawing = draw.Drawing(
        page["width_mm"],
        page["height_mm"],
        tools=job.get("tools", []),
        pause_between_layers=job.get("pause_between_layers", True),
    )
    # The script can reach the builtins module and change it: it is restored as soon as
    # the script ends, before anything is reported (bound now: `vars` may be gone by then).
    builtins_dict = vars(builtins)
    saved_builtins = dict(builtins_dict)
    failure: BaseException | None = None
    sys.stdout = sys.stderr = log
    sys.addaudithook(make_audit_hook())  # not kept in a variable: unreachable from the script
    try:
        exec(code, namespace)
        generate = namespace.get("generate")
        if not callable(generate):
            raise NameError("the script must define a function generate(d)")
        generate(drawing)
        result = {"ok": True, "svg": drawing.to_svg(), "stats": drawing.stats()}
    except BaseException as exc:  # SystemExit, KeyboardInterrupt, ... all count as failures
        failure = exc
    finally:
        sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
        builtins_dict.clear()
        builtins_dict.update(saved_builtins)
    if isinstance(failure, MemoryError):
        result["error"] = "MemoryError: the generator used more memory than allowed"
    elif isinstance(failure, RecursionError):
        result["error"] = "RecursionError: maximum recursion depth exceeded"
    elif failure is not None:
        result["error"] = script_traceback(failure)
    result["log"] = log.getvalue()[:MAX_LOG_CHARS]
    emit(out, result)
    return 0


if __name__ == "__main__":
    os._exit(main())  # skip interpreter cleanup, which would raise audit events
