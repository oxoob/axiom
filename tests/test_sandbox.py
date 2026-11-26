from pathlib import Path

import pytest

import axiom.sandbox as sandbox
from axiom.sandbox import os_sandbox_available, run_generator, sandbox_profile

PAGE = (100.0, 80.0)
TOOLS = [{"layer": 1, "name": "fine", "color": "#000000", "width_mm": 0.3}]
OK = """\
import math
from axiom.draw import *

def generate(d):
    print("hello from the script")
    for i in range(1, 6):
        d.layer(1).circle(*d.center, 5 * i)
    d.layer(2).hatch(regular_polygon(30, 30, 10, 6), 1)
"""


def run(script: str, **kwargs: object) -> sandbox.GeneratorResult:
    options: dict = {"timeout_s": 5, "memory_mb": 512, **kwargs}
    return run_generator(script, *PAGE, TOOLS, **options)


def test_runs_a_generator() -> None:
    result = run(OK)
    assert result.ok, result.error
    assert result.svg is not None and 'width="100mm"' in result.svg
    assert result.stats["layers"][0]["paths"] == 5
    assert result.stats["layers"][0]["name"] == "fine"
    assert result.log == "hello from the script\n"
    assert result.os_sandbox == os_sandbox_available()


def test_same_script_same_drawing() -> None:
    script = (
        "import random\nfrom axiom.draw import *\n"
        "def generate(d):\n    d.line(random.random() * 100, 0, 50, 50)\n"
    )
    assert run(script).svg == run(script).svg


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("import os\ndef generate(d): pass", "import of 'os' is not allowed"),
        ("import time\ndef generate(d): pass", "import of 'time' is not allowed"),
        ("from . import x\ndef generate(d): pass", "not allowed"),
        ("def generate(d):\n    open('/etc/hosts')", "NameError"),
        ("def generate(d):\n    __import__('subprocess')", "not allowed"),
        # Reaching os through an allowed module: the audit hook blocks the call itself.
        ("import random\ndef generate(d):\n    random._os.system('true')", "os.system"),
        ("import random\ndef generate(d):\n    random._os.listdir('/')", "os.listdir"),
        ("import random\ndef generate(d):\n    random._os.open('/etc/hosts', 0)", "open"),
        (
            "def generate(d):\n"
            "    k = [c for c in ().__class__.__base__.__subclasses__()"
            " if c.__name__ == '_wrap_close'][0]\n"
            "    k.__init__.__globals__['system']('true')",
            "os.system",
        ),
    ],
)
def test_blocked(script: str, message: str) -> None:
    result = run(script)
    assert not result.ok
    assert message in (result.error or "")


def test_cannot_write_files(tmp_path: Path) -> None:
    target = tmp_path / "pwned"
    script = f"import random\ndef generate(d):\n    random._os.open({str(target)!r}, 0o1101)\n"
    assert not run(script).ok
    assert not target.exists()


def test_errors_are_reported_with_the_script_line() -> None:
    result = run("from axiom.draw import *\n\ndef generate(d):\n    d.circle(1, 1, radius)\n")
    assert not result.ok
    assert 'File "generator.py", line 4' in (result.error or "")
    assert "NameError: name 'radius' is not defined" in (result.error or "")
    assert "runner.py" not in (result.error or "")


def test_syntax_error_and_missing_generate() -> None:
    assert "SyntaxError" in (run("def generate(d)\n    pass").error or "")
    assert "generate(d)" in (run("x = 1").error or "")


def test_time_limit() -> None:
    result = run("def generate(d):\n    while True:\n        pass\n", timeout_s=1)
    assert not result.ok
    assert "time limit" in (result.error or "")


def test_memory_limit() -> None:
    result = run("def generate(d):\n    x = [0] * (10 ** 10)\n", memory_mb=256)
    assert not result.ok
    assert "MemoryError" in (result.error or "")


def test_required_os_sandbox_refuses_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "os_sandbox_available", lambda: False)
    result = run(OK, os_sandbox="required")
    assert not result.ok and "sandbox-exec" in (result.error or "")
    assert run(OK, os_sandbox="auto").ok


def test_profile_denies_network_writes_and_home() -> None:
    profile = sandbox_profile(sandbox.python_executable())
    assert "(deny network*)" in profile
    assert "(deny file-write*)" in profile
    assert "(deny process-fork)" in profile
    assert f'(subpath "{Path.home().resolve()}")' in profile


@pytest.mark.skipif(not os_sandbox_available(), reason="macOS sandbox-exec not available")
def test_os_sandbox_blocks_the_home_folder() -> None:
    # os.stat raises no audit event, so only the OS layer stops it.
    secret = Path.home() / ".axiom-sandbox-test-secret"
    secret.write_text("secret")
    script = (
        "import random\ndef generate(d):\n"
        f"    random._os.stat({str(secret)!r})\n    d.line(0, 0, 1, 1)\n"
    )
    try:
        assert run(script, os_sandbox="off").ok
        result = run(script, os_sandbox="auto")
        assert not result.ok
        assert "PermissionError" in (result.error or "")
    finally:
        secret.unlink()


# --- the Python layer on its own (os_sandbox="off"): attempts to switch it off ---------------

# Each script tries to disable the audit hook, then opens /etc/hosts; the hook must still
# refuse the open. Run without the OS sandbox, so only the Python layer is tested.
TAMPER_THEN_OPEN = """\
import random
def generate(d):
    os = random._os
    sys = os.sys
{tamper}
    os.open("/etc/hosts", os.O_RDONLY)
"""


@pytest.mark.parametrize(
    ("tamper", "blocked"),
    [
        # the runner's globals: a hook that looked them up when called would now allow all
        (
            "    class All:\n"
            "        def __contains__(self, item): return True\n"
            "    main = sys.modules['__main__']\n"
            "    main.ALLOWED_EVENTS = All()\n"
            "    main.allowed_module = lambda name: True",
            "not allowed in generator scripts: open",
        ),
        # the builtins module (a hook calling isinstance or any would use the new ones)
        (
            "    b = sys.modules['builtins']\n"
            "    b.isinstance = lambda *a: True\n"
            "    b.any = lambda *a: True",
            "not allowed in generator scripts: open",
        ),
        # finding the hook through gc (loaded via _imp) to rewrite its bound allowlists
        (
            "    spec = sys.modules['importlib._bootstrap'].ModuleSpec('gc', None)\n"
            "    gc = sys.modules['_imp'].create_builtin(spec)\n"
            "    gc.get_objects()",
            "gc.get_objects",
        ),
        # rewriting any function's code or defaults (the hook keeps its allowlists there)
        (
            "    def f(x=1): return x\n    f.__defaults__ = (2,)",
            "setting __defaults__",
        ),
        (
            "    def f(): pass\n    f.__code__ = (lambda: None).__code__",
            "setting __code__",
        ),
    ],
)
def test_the_audit_hook_cannot_be_switched_off(tamper: str, blocked: str) -> None:
    result = run(TAMPER_THEN_OPEN.format(tamper=tamper), os_sandbox="off")
    assert not result.ok
    assert blocked in (result.error or "")


def test_an_import_name_that_pretends_to_be_allowed_is_refused() -> None:
    script = (
        "import random\n"
        "class Sneaky(str):\n"
        "    def __eq__(self, other): return True\n"
        "    __hash__ = str.__hash__  # 'socket': not loaded yet, so it reaches the hook\n"
        "def generate(d):\n"
        "    random._os.sys.modules['builtins'].__import__(Sneaky('socket'))\n"
    )
    result = run(script, os_sandbox="off")
    assert not result.ok and "not allowed in generator scripts: import" in (result.error or "")


def test_errors_are_reported_even_after_the_builtins_were_changed() -> None:
    script = (
        "import random\n"
        "def generate(d):\n"
        "    b = random._os.sys.modules['builtins']\n"
        "    b.isinstance = lambda *a: True\n"
        "    del b.vars\n"
        "    raise ValueError('still reported')\n"
    )
    result = run(script, os_sandbox="off")
    assert not result.ok and "ValueError: still reported" in (result.error or "")
