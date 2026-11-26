import time
from collections.abc import Callable

import pytest


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # Keep the developer's environment (e.g. `make dev-api` settings) out of the tests.
    monkeypatch.delenv("AXIOM_PLOTTER_BACKEND", raising=False)
    monkeypatch.delenv("AXIOM_HOME", raising=False)
    monkeypatch.delenv("AXIOM_LLM_BACKEND", raising=False)
    monkeypatch.delenv("AXIOM_LLM_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _test_host(monkeypatch: pytest.MonkeyPatch) -> None:
    # TestClient sends "Host: testserver"; the app answers to local names only.
    import axiom.local_only

    monkeypatch.setattr(
        axiom.local_only, "LOCAL_HOSTS", axiom.local_only.LOCAL_HOSTS | {"testserver"}
    )


def wait_for(predicate: Callable[[], bool], timeout: float = 5.0, interval: float = 0.005) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(interval)
