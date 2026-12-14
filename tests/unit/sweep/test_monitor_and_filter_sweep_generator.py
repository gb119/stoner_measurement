"""Runtime feedback tests for the monitor-and-filter sweep generator."""

from __future__ import annotations

from threading import Event
from types import SimpleNamespace

import pytest
from qtpy.QtCore import Qt
from qtpy.QtWidgets import QLineEdit, QMessageBox

from stoner_measurement.core.serializer import sequence_from_json, sequence_to_json
from stoner_measurement.core.validation import ValidationError
from stoner_measurement.plugins.state_sweep import (
    MagnetControllerSweepPlugin,
    MotorControllerSweepPlugin,
    SweepTimePlugin,
    TemperatureControllerSweepPlugin,
)
from stoner_measurement.sweep import monitor_and_filter_generator as generator_module
from stoner_measurement.sweep.base import BaseSweepGenerator
from stoner_measurement.sweep.monitor_and_filter_generator import (
    MonitorAndFilterSweepGenerator,
)


class _FakeStateSweep:
    """Minimal state-sweep owner with deterministic monitored values."""

    def __init__(self, values: list[float]) -> None:
        self._values = iter(values)
        self.engine_namespace = {"_values": {}}

    def get_state(self) -> float:
        return 0.0

    def eval(self, expression: str):
        if expression == "signal":
            return next(self._values)
        return False

    def eval_float(self, expression: str) -> float:
        return float(expression)


def test_progress_resets_and_reports_filter_trigger(qapp, monkeypatch):
    plugin = _FakeStateSweep([0.0, 2.0, 2.0])
    generator = MonitorAndFilterSweepGenerator(
        rows=[("signal", False, 1.0)],
        timeout=10.0,
        poll_seconds=0.0,
        state_sweep=plugin,
    )
    clock = iter([0.0, 0.5, 1.0, 1.0, 1.5])
    monkeypatch.setattr(generator_module.time, "monotonic", lambda: next(clock))
    progress: list[tuple[float, float]] = []
    triggers: list[int] = []
    trigger_statuses: list[int | None] = []
    generator.progress_updated.connect(lambda elapsed, timeout: progress.append((elapsed, timeout)))
    generator.measurement_triggered.connect(triggers.append)
    generator.trigger_status_changed.connect(trigger_statuses.append)

    first = next(generator)
    second = next(generator)
    third = next(generator)

    assert first[3] is False
    assert second == (0, 0.0, 0, True)
    assert third[3] is False
    assert progress == [(0.5, 10.0), (0.0, 10.0), (0.5, 10.0)]
    assert triggers == [0]
    assert trigger_statuses == [None, 0, None]


def test_timeout_trigger_reports_timeout_source(qapp, monkeypatch):
    plugin = _FakeStateSweep([0.0])
    generator = MonitorAndFilterSweepGenerator(
        rows=[("signal", False, 1.0)],
        timeout=2.0,
        poll_seconds=0.0,
        state_sweep=plugin,
    )
    clock = iter([0.0, 2.5, 2.5])
    monkeypatch.setattr(generator_module.time, "monotonic", lambda: next(clock))
    triggers: list[int] = []
    generator.measurement_triggered.connect(triggers.append)

    assert next(generator)[3] is True
    assert triggers == [-1]


def test_generated_sweep_waits_for_start_and_then_runs_all_points(engine, qtbot, monkeypatch):
    sweep = SweepTimePlugin()
    sweep.collect_filter = "True"
    engine.add_plugin("sweep", sweep)
    generator = sweep.sweep_generator
    generator.start_condition = "start_allowed and temp.stable_1 == 0"
    generator.termination_condition = "temp.stable_1 == 1"
    generator.rows = [("temp.signal", False, 1.0)]
    generator.timeout = 2.0
    clock = SimpleNamespace(now=0.0)
    monitor = SimpleNamespace(stable_1=1, signal=0.0)
    namespace = sweep.engine_namespace
    namespace["temp"] = monitor
    monkeypatch.setattr(generator_module, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def advance(_started_at, _period):
        clock.now += 1.0

    monkeypatch.setattr(generator, "pace_iteration", advance)
    points = []

    def record_point():
        points.append((clock.now, sweep.meas_flag))
        monitor.stable_1 = int(clock.now < 2.0 or clock.now >= 5.0)
        monitor.signal = min(clock.now + 1.0, 3.0)
        namespace["start_allowed"] = clock.now < 3.0

    namespace["record_point"] = record_point
    action = sweep.generate_action_code(0, ["record_point()"], lambda step, indent: ["    " * indent + step])

    with qtbot.waitSignal(engine.script_finished, timeout=5000):
        engine.run_script("\n".join(action))

    assert points == [
        (0.0, False), (1.0, False), (2.0, False), (3.0, False), (4.0, False), (5.0, True)
    ]
    assert sweep.data.row_count == 1


def test_stop_interrupts_wait_for_start(engine, qtbot):
    sweep = SweepTimePlugin()
    engine.add_plugin("sweep", sweep)
    sweep.sweep_generator.start_condition = "still_waiting()"
    condition_checked = Event()

    def still_waiting():
        condition_checked.set()
        return False

    sweep.engine_namespace["still_waiting"] = still_waiting
    action = sweep.generate_action_code(0, [], lambda *_: [])
    engine.run_script("\n".join([*action, "after_sweep = True"]))
    qtbot.waitUntil(condition_checked.is_set, timeout=5000)
    with qtbot.waitSignal(
        engine.status_changed, check_params_cb=lambda status: status == "Stopped", timeout=5000
    ):
        engine.stop()
    assert "after_sweep" not in engine.namespace


def test_invalid_start_expression_rejects_sweep(qapp):
    generator = MonitorAndFilterSweepGenerator(
        start_condition="temp.stable_1 = 0", state_sweep=_FakeStateSweep([])
    )

    with pytest.raises(ValidationError, match="Sweep start condition: invalid expression"):
        next(generator)


@pytest.mark.parametrize("termination", ["temp.stable_1 == 0", " ( temp.stable_1==0 ) "])
def test_identical_start_and_termination_reject_sweep(qapp, termination):
    plugin = _FakeStateSweep([])
    plugin.engine_namespace["temp"] = SimpleNamespace(stable_1=1)
    generator = MonitorAndFilterSweepGenerator(
        start_condition="temp.stable_1 == 0", termination_condition=termination, state_sweep=plugin
    )

    with pytest.raises(ValidationError, match="start and termination conditions must be different"):
        next(generator)


@pytest.mark.parametrize(
    "sweep_class",
    [SweepTimePlugin, TemperatureControllerSweepPlugin, MagnetControllerSweepPlugin, MotorControllerSweepPlugin],
)
def test_configure_rejects_matching_conditions_without_accessing_hardware(qapp, sweep_class):
    sweep = sweep_class()
    sweep.sweep_generator.start_condition = "temp.stable_1 == 0"
    sweep.sweep_generator.termination_condition = "temp.stable_1 == 0"

    with pytest.raises(ValidationError, match="start and termination conditions must be different"):
        sweep.configure()


def test_start_condition_editor_round_trips(qapp, qtbot, managed_plugin_config_tabs):
    sweep = SweepTimePlugin()
    generator = sweep.sweep_generator
    generator.start_condition = "initial_condition"
    tabs = dict(managed_plugin_config_tabs(sweep))
    editor = tabs["Sweep"].findChild(QLineEdit, "start_condition")
    assert editor.text() == "initial_condition"

    editor.selectAll()
    qtbot.keyClicks(editor, "temp.stable_1 == 0")
    qtbot.keyClick(editor, Qt.Key.Key_Return)

    (restored,) = sequence_from_json(sequence_to_json([sweep]))
    assert restored.sweep_generator.start_condition == "temp.stable_1 == 0"


@pytest.mark.parametrize("field", ["start_condition", "termination_condition"])
def test_condition_editor_warns_on_matching_expressions(qapp, qtbot, managed_qt_widget, monkeypatch, field):
    generator = MonitorAndFilterSweepGenerator(start_condition="stable == 0", termination_condition="stable == 1")
    widget = managed_qt_widget(generator.config_widget())
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
    editor = widget.findChild(QLineEdit, field)
    expression = "stable==1" if field == "start_condition" else "stable==0"

    editor.setText(expression)
    qtbot.keyClick(editor, Qt.Key.Key_Return)

    assert warnings == [
        ("Matching sweep conditions", "Sweep start and termination conditions must be different.")
    ]


def test_legacy_sweep_can_terminate_immediately(engine):
    sweep = SweepTimePlugin()
    engine.add_plugin("sweep", sweep)
    generator = BaseSweepGenerator.from_json(
        {"type": "MonitorAndFilterSweepGenerator", "termination_condition": "True"},
        state_sweep=sweep,
    )

    with pytest.raises(StopIteration):
        next(generator)


def test_widget_shows_progress_and_trigger_source(qapp, managed_qt_widget):
    generator = MonitorAndFilterSweepGenerator(
        rows=[("first", False, 1.0), ("second", False, 1.0)]
    )
    widget = managed_qt_widget(generator.config_widget())

    generator.progress_updated.emit(2.5, 10.0)
    assert widget._progress.value() == 250  # noqa: SLF001
    assert widget._progress.format() == "2.5 / 10.0 s"  # noqa: SLF001

    generator.trigger_status_changed.emit(1)
    assert "palette(highlight)" in widget._table.cellWidget(1, 0).styleSheet()  # noqa: SLF001
    assert widget._timeout_spin.styleSheet() == ""  # noqa: SLF001

    generator.trigger_status_changed.emit(-1)
    assert "palette(highlight)" in widget._timeout_spin.styleSheet()  # noqa: SLF001
    assert widget._table.cellWidget(1, 0).styleSheet() == ""  # noqa: SLF001

    generator.trigger_status_changed.emit(None)
    assert widget._timeout_spin.styleSheet() == ""  # noqa: SLF001
    for row in range(widget._table.rowCount()):  # noqa: SLF001
        for column in range(widget._table.columnCount()):  # noqa: SLF001
            assert widget._table.cellWidget(row, column).styleSheet() == ""  # noqa: SLF001


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
