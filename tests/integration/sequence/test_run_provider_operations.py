"""Check cancellation of provider operations blocked in parallel children."""

from threading import Event

import pytest

from stoner_measurement.core.run_operations import RunCancelled, RunOperations, current_run
from stoner_measurement.plugins.sequence.containers import RunParallelPlugin


class _WaitingOperation:
    def __init__(self):
        self.ready = Event()
        self.cancelled = Event()
        self.terminal = Event()

    def request_cancel(self):
        self.cancelled.set()

    def wait_terminal(self, timeout):
        return self.terminal.wait(timeout)

    def work(self):
        owner = current_run()
        owner.register(self, pausable=False)
        self.ready.set()
        try:
            assert self.cancelled.wait(4), "Stop never reached the provider"
        finally:
            self.terminal.set()
            owner.retire(self)


def test_engine_stop_cancels_parallel_provider_waits_and_can_run_again(engine, qtbot):
    magnet = _WaitingOperation()
    camera = _WaitingOperation()
    unrelated = _WaitingOperation()
    parallel = RunParallelPlugin()
    engine.adopt_namespace({"parallel": parallel, "camera": camera, "magnet": magnet})
    engine.run_script("parallel.execute([camera.work, magnet.work])")
    qtbot.waitUntil(lambda: magnet.ready.is_set() and camera.ready.is_set())
    engine.pause()
    assert not engine.is_paused
    engine.stop()
    qtbot.waitUntil(lambda: camera.terminal.is_set() and magnet.terminal.is_set())
    qtbot.waitUntil(lambda: engine.is_plot_idle)
    assert not unrelated.cancelled.is_set()
    with qtbot.waitSignal(engine.script_finished, timeout=3000):
        engine.run_script("after_cancel = True")
    assert engine.namespace["after_cancel"] is True


def test_registration_after_stop_cannot_arm():
    context = RunOperations()
    context.request_cancel()
    with pytest.raises(RunCancelled):
        context.register(_WaitingOperation())


def test_branch_failure_cancels_an_earlier_provider_wait(qapp):
    operation = _WaitingOperation()
    parallel = RunParallelPlugin()

    def fail_after_operation_starts():
        assert operation.ready.wait(2)
        raise ValueError("branch failed")

    with pytest.raises(ValueError, match="branch failed"):
        parallel.execute([operation.work, fail_after_operation_starts])

    assert operation.cancelled.is_set()
    assert operation.terminal.is_set()
