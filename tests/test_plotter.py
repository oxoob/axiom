import itertools
import threading
import time

import pytest
from conftest import wait_for

from axiom.plotter import (
    Estimate,
    InvalidState,
    ManualCommand,
    PlotCode,
    PlotManager,
    PlotOptions,
    PlotState,
    PlotterBusy,
    PlotterError,
)
from axiom.plotter.nextdraw_backend import NextDrawBackend
from axiom.plotter.simulated import SimulatedBackend

SVG = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="50mm" height="50mm" viewBox="0 0 50 50">
  <circle cx="25" cy="25" r="20" fill="none" stroke="black"/>
  <rect x="10" y="10" width="30" height="30" fill="none" stroke="black"/>
</svg>
"""

ESTIMATE = Estimate(time_s=2.0, pendown_mm=900.0, total_mm=1000.0, pen_lifts=2)


def fake_estimate(svg: str, options: PlotOptions) -> Estimate:
    return ESTIMATE


@pytest.fixture
def backend() -> SimulatedBackend:
    # 2 s estimated plot at speed 4 -> about 0.5 s per plot.
    return SimulatedBackend(speed=4, estimator=fake_estimate, tick_s=0.005, resume_skip_s=0.05)


@pytest.fixture
def manager(backend: SimulatedBackend) -> PlotManager:
    return PlotManager(backend, PlotOptions(), sample_interval_s=0.01)


def progress(manager: PlotManager) -> float:
    job = manager.snapshot()["job"]
    return 0.0 if job is None or job["progress"] is None else job["progress"]


# --- Manager on the simulated backend ---------------------------------------------------


def test_plot_runs_to_completion(manager: PlotManager, backend: SimulatedBackend) -> None:
    job = manager.start(SVG, name="rings")
    assert manager.state is PlotState.PLOTTING
    assert manager.is_plotting
    assert manager.wait(5)
    snap = manager.snapshot()
    assert snap["state"] == "idle"
    assert snap["job"] is None
    assert snap["last_job"]["id"] == job.id
    assert snap["last_job"]["code"] == 0
    assert backend.plots == [(SVG, False)]


def test_progress_is_reported_while_plotting(manager: PlotManager) -> None:
    manager.start(SVG)
    wait_for(lambda: progress(manager) > 0.2)
    job = manager.snapshot()["job"]
    assert job["estimate"]["total_mm"] == 1000.0
    assert 0 < job["remaining_s"] < ESTIMATE.time_s
    manager.wait(5)


def test_pause_and_resume_keep_progress_monotonic(
    manager: PlotManager, backend: SimulatedBackend
) -> None:
    manager.start(SVG)
    wait_for(lambda: progress(manager) > 0.3)
    manager.pause()
    assert manager.state is PlotState.PAUSING
    assert manager.wait(5)
    assert manager.state is PlotState.PAUSED
    paused = manager.snapshot()["job"]
    assert paused["resume_position_mm"] > 0
    at_pause = paused["progress"]
    assert 0.3 <= at_pause < 1.0

    samples: list[float] = []
    manager.resume()
    while not manager.wait(0.005):
        samples.append(progress(manager))
    assert manager.state is PlotState.IDLE
    assert samples, "no progress samples during resume"
    # The backend counter restarts at 0 on resume; the manager must not go backwards.
    assert min(samples) >= at_pause
    assert all(b >= a for a, b in itertools.pairwise(samples))
    assert [resume for _, resume in backend.plots] == [False, True]
    assert manager.snapshot()["last_job"]["code"] == 0


def test_pause_requested_before_plotting_starts_is_not_lost(backend: SimulatedBackend) -> None:
    def slow_estimate(svg: str, options: PlotOptions) -> Estimate:
        time.sleep(0.1)
        return ESTIMATE

    backend.estimator = slow_estimate
    manager = PlotManager(backend, PlotOptions(), sample_interval_s=0.01)
    manager.start(SVG)
    manager.pause()  # still estimating: the backend is not plotting yet
    assert manager.wait(5)
    assert manager.state is PlotState.PAUSED


def test_invalid_transitions(manager: PlotManager) -> None:
    with pytest.raises(InvalidState):
        manager.pause()
    with pytest.raises(InvalidState):
        manager.resume()
    with pytest.raises(InvalidState):
        manager.cancel()
    manager.start(SVG)
    with pytest.raises(InvalidState):
        manager.start(SVG)
    with pytest.raises(InvalidState):
        manager.cancel()
    manager.wait(5)


def test_cancel_paused_job(manager: PlotManager) -> None:
    manager.start(SVG, name="to-cancel")
    wait_for(lambda: progress(manager) > 0.1)
    manager.pause()
    manager.wait(5)
    manager.cancel()
    snap = manager.snapshot()
    assert snap["state"] == "idle"
    assert snap["job"] is None
    assert snap["last_job"]["name"] == "to-cancel"
    assert snap["last_job"]["code"] == int(PlotCode.PAUSED)


def test_failed_plot_goes_to_error_and_can_restart(
    manager: PlotManager, backend: SimulatedBackend
) -> None:
    backend.fail_with = PlotCode.CONNECT_FAILED
    manager.start(SVG)
    manager.wait(5)
    snap = manager.snapshot()
    assert snap["state"] == "error"
    assert snap["error"] == "failed to connect to the plotter"
    manager.start(SVG)  # allowed from error
    manager.wait(5)
    assert manager.state is PlotState.IDLE


def test_backend_exception_goes_to_error(manager: PlotManager, backend: SimulatedBackend) -> None:
    def broken(svg: str, options: PlotOptions) -> Estimate:
        raise ValueError("bad svg")

    backend.estimator = broken
    manager.start(SVG)
    manager.wait(5)
    assert manager.state is PlotState.ERROR
    assert "bad svg" in manager.snapshot()["error"]


def test_manual_commands(manager: PlotManager, backend: SimulatedBackend) -> None:
    assert manager.manual(ManualCommand.WALK_X, 10.0) is PlotCode.OK
    assert manager.manual(ManualCommand.WALK_Y, -2.5) is PlotCode.OK
    manager.manual(ManualCommand.LOWER_PEN)
    assert (backend.machine.x_mm, backend.machine.y_mm) == (10.0, -2.5)
    assert backend.machine.pen_up is False
    manager.manual(ManualCommand.WALK_HOME)
    assert (backend.machine.x_mm, backend.machine.y_mm) == (0.0, 0.0)
    assert backend.machine.log == ["walk_mmx 10.0", "walk_mmy -2.5", "lower_pen", "walk_home"]
    with pytest.raises(PlotterError):
        manager.manual(ManualCommand.WALK_X)  # distance required


def test_manual_commands_refused_while_plotting(manager: PlotManager) -> None:
    manager.start(SVG)
    with pytest.raises(InvalidState):
        manager.manual(ManualCommand.RAISE_PEN)
    manager.wait(5)


# --- Simulated backend directly ----------------------------------------------------------


def test_simulated_backend_is_single_use(backend: SimulatedBackend) -> None:
    worker = threading.Thread(target=backend.plot, args=(SVG, PlotOptions()))
    worker.start()
    wait_for(lambda: backend.travel_mm() is not None)
    with pytest.raises(PlotterBusy):
        backend.plot(SVG, PlotOptions())
    with pytest.raises(PlotterBusy):
        backend.manual(ManualCommand.RAISE_PEN, PlotOptions())
    worker.join()
    assert backend.travel_mm() is None


def test_simulated_resume_data_round_trip(backend: SimulatedBackend) -> None:
    result: dict = {}
    worker = threading.Thread(target=lambda: result.update(r=backend.plot(SVG, PlotOptions())))
    worker.start()
    wait_for(lambda: (backend.travel_mm() or 0) > 200)
    backend.request_pause()
    worker.join()
    paused = result["r"]
    assert paused.code is PlotCode.PAUSED
    position = backend.resume_position_mm(paused.output_svg)
    assert position is not None and 0 < position < ESTIMATE.pendown_mm
    assert backend.resume_position_mm(SVG) is None
    resumed = backend.plot(paused.output_svg, PlotOptions(), resume=True)
    assert resumed.code is PlotCode.OK
    assert resumed.output_svg == SVG  # resume data stripped again
    with pytest.raises(PlotterError):
        backend.plot(SVG, PlotOptions(), resume=True)  # nothing to resume


# --- NextDraw backend, offline parts only ------------------------------------------------


def test_nextdraw_estimate_offline() -> None:
    est = NextDrawBackend().estimate(SVG, PlotOptions())
    # circle (2*pi*20) + square (4*30) of pen-down travel, in mm
    assert est.pendown_mm == pytest.approx(2 * 3.14159 * 20 + 120, rel=0.02)
    assert est.total_mm > est.pendown_mm
    assert est.time_s > 0
    assert est.pen_lifts >= 2


def test_nextdraw_idle_queries() -> None:
    backend = NextDrawBackend()
    assert backend.travel_mm() is None
    assert backend.resume_position_mm(SVG) is None
    backend.request_pause()  # no plot running: no effect, no error


def test_default_simulated_estimator_uses_nextdraw_preview() -> None:
    est = SimulatedBackend().estimate(SVG, PlotOptions())
    assert est.pendown_mm == pytest.approx(2 * 3.14159 * 20 + 120, rel=0.02)
