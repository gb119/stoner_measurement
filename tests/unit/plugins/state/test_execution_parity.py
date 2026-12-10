"""Direct and generated state execution must collect the same measurements."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from stoner_measurement.core.sequence_hooks import defer_sequence_action
from stoner_measurement.core.trace_data import TraceData
from stoner_measurement.instruments.simulated import SimulatedMotorController
from stoner_measurement.motor_control.engine import MotorControllerEngine
from stoner_measurement.plugins.command import (
    BreakIfCommand,
    ContinueIfCommand,
    IfCommand,
    SaveCommand,
    SkipCollectionCommand,
)
from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.plugins.state_scan import (
    CounterPlugin,
    MotorControllerScanPlugin,
    TemperatureControllerScanPlugin,
)
from stoner_measurement.plugins.state_scan import base as scan_base
from stoner_measurement.plugins.state_sweep import MotorControllerSweepPlugin, StateSweepPlugin
from stoner_measurement.plugins.state_sweep import base as sweep_base
from stoner_measurement.plugins.trace import DummyPlugin
from stoner_measurement.scan import ListScanGenerator
from stoner_measurement.sweep import BaseSweepGenerator, MultiSegmentRampSweepGenerator


class _FiniteSweep(BaseSweepGenerator):
    def iter_points(self):
        yield from [(0, 0.0, 0, False), (1, 1.0, 0, True), (2, 2.0, 0, True)]

    def config_widget(self, parent=None):
        raise NotImplementedError


class _Sweep(StateSweepPlugin):
    _sweep_generator_class = _FiniteSweep

    @property
    def name(self):
        return "axis"

    @property
    def state_name(self):
        return "Value"

    @property
    def units(self):
        return "V"


class _Readback(CommandPlugin):
    value = 0.0

    def __init__(self):
        super().__init__()
        self.callback = lambda: None

    @property
    def name(self):
        return "readback"

    def execute(self):
        self.callback()

    def reported_values(self):
        return {"readback:Measured": "readback.value"}


@pytest.mark.parametrize("kind", ["scan", "sweep", "sweep_with_base_override"])
@pytest.mark.parametrize("path", ["direct", "generated"])
@pytest.mark.parametrize("outcome", ["Idle", "Error", "Stopped"])
def test_motor_polling_boost_is_scoped_to_measurement(
    engine, qtbot, null_plot_display_host, monkeypatch, kind, path, outcome
):
    motor = MotorControllerEngine()
    motor.set_polling_rate(4.0)
    try:
        motor.connect_instrument(SimulatedMotorController())
        if kind == "scan":
            axis = MotorControllerScanPlugin()
            axis.scan_generator = ListScanGenerator(stages=[(0.0, True)])
        else:
            axis = MotorControllerSweepPlugin()
            axis.sweep_generator = _FiniteSweep(state_sweep=axis, parent=axis)
        if kind == "sweep_with_base_override":
            axis.engine_polling_rate_hz = 6.0
        axis.instance_name = "motor_axis"
        axis.collect_data = False
        monkeypatch.setattr(axis, "_engine", lambda: motor)

        observed = []
        after_loop = []
        child = _Readback()
        after = _Readback()
        after.instance_name = "after_loop"

        def readback():
            observed.append(motor.effective_polling_rate_hz)
            if isinstance(axis, MotorControllerSweepPlugin):
                assert axis.effective_poll_period_seconds(0.0) == pytest.approx(0.1)
            if outcome == "Error":
                raise RuntimeError("motor measurement failed")
            if outcome == "Stopped":
                raise KeyboardInterrupt

        child.callback = readback
        after.callback = lambda: after_loop.append(motor.effective_polling_rate_hz)

        if path == "generated":
            for step in (axis, child, after):
                engine.add_plugin(step.instance_name, step)
            code = engine.generate_sequence_code([(axis, [child]), after], {})
            with qtbot.waitSignal(
                engine.status_changed, timeout=5000, check_params_cb=lambda status: status == outcome
            ):
                engine.run_script(code)
            qtbot.waitUntil(lambda: not engine.is_running, timeout=5000)
            assert after_loop == ([4.0] if outcome == "Idle" else [])
        elif outcome == "Error":
            with pytest.raises(RuntimeError, match="motor measurement failed"):
                axis.execute_sequence([child])
        elif outcome == "Stopped":
            with pytest.raises(KeyboardInterrupt):
                axis.execute_sequence([child])
        else:
            axis.execute_sequence([child])

        expected_points = 3 if outcome == "Idle" and kind != "scan" else 1
        assert observed == [10.0] * expected_points
        assert motor.effective_polling_rate_hz == 4.0
    finally:
        motor.shutdown()


def _axis(engine, kind):
    if kind in {"scan", "temperature_scan"}:
        axis = TemperatureControllerScanPlugin() if kind == "temperature_scan" else CounterPlugin()
        axis.scan_generator = ListScanGenerator(stages=[(0.0, False), (1.0, True), (2.0, True)])
    else:
        axis = _Sweep()
    axis.instance_name = "axis"
    readback = _Readback()
    engine.add_plugin("axis", axis)
    engine.add_plugin("readback", readback)
    engine.update_step_plugin_catalog([axis, readback])
    axis.collect_outputs = ["readback:Measured"]
    axis.collect_output_labels = {"readback:Measured": "Measured signal"}
    return axis, readback


@pytest.fixture
def state_case(engine, qtbot, null_plot_display_host, kind):
    """Supply an axis, its readback and both ways to run the sequence."""
    axis, readback = _axis(engine, kind)

    def execute(path, child, *, before=(), after=(), following=()):
        readback.callback = child
        if path == "direct":
            axis.execute_sequence([*before, readback, *after])
            return []

        source, line_map = engine.generate_sequence_code(
            [(axis, [*before, readback, *after]), *following], {}, return_line_map=True
        )
        errors = []
        engine.error_output.connect(errors.append)
        try:
            with qtbot.waitSignal(
                engine.status_changed,
                timeout=5000,
                check_params_cb=lambda status: status in {"Idle", "Error"},
            ):
                engine.run_script(source, customised=False, line_map=line_map)
            qtbot.waitUntil(lambda: not engine.is_running, timeout=5000)
        finally:
            engine.error_output.disconnect(errors.append)
        return errors

    return axis, readback, execute


@pytest.mark.parametrize("kind", ["scan"])
@pytest.mark.parametrize("path", ["direct", "generated"])
@pytest.mark.parametrize("ramp", ["counter", "hardware", "custom"])
def test_state_scan_readback_is_captured_before_children(state_case, monkeypatch, path, ramp):
    axis, _, execute = state_case
    axis.value = -1.0
    assert axis.readback == -1.0
    captures = []
    observed = []
    offset = 0.0 if ramp == "counter" else 0.25
    original_get_state = axis.get_state

    def measure():
        captures.append(axis.value)
        return original_get_state() + offset

    monkeypatch.setattr(axis, "get_state", measure)
    if ramp == "custom":
        monkeypatch.setattr(axis, "ramp_to", axis.set_state)

    def child():
        observed.append((axis.value, axis.readback, axis.readback))

    assert not execute(path, child)
    assert captures == [0.0, 1.0, 2.0]
    assert observed == [(value, value + offset, value + offset) for value in captures]
    assert axis.readback == 2.0 + offset


@pytest.mark.parametrize("kind", ["temperature_scan"])
@pytest.mark.parametrize("path", ["direct", "generated"])
@pytest.mark.parametrize("skip_unstable", [False, True])
def test_temperature_scan_stability_timeout_policy(state_case, monkeypatch, path, skip_unstable):
    axis, _, execute = state_case
    axis.skip_unstable_points = skip_unstable
    axis.settle_timeout_minutes = 0.1
    controller = SimpleNamespace(
        connected_driver=None,
        get_engine_state=lambda: SimpleNamespace(engine_status="polling"),
        set_ramp=lambda *_args: None,
    )
    monkeypatch.setattr(axis, "_engine", lambda: controller)
    monkeypatch.setattr(axis, "_ensure_connected", lambda: controller)
    targets = []
    monkeypatch.setattr(axis, "set_state", targets.append)
    monkeypatch.setattr(axis, "is_at_target", lambda: axis.value != 1.0)
    monkeypatch.setattr(axis, "get_state", lambda: axis.value - 0.1)
    times = iter([0.0, 10.0, 20.0, 30.0])
    monkeypatch.setattr(scan_base, "time", SimpleNamespace(monotonic=lambda: next(times)))

    observed = []

    def child():
        observed.append((axis.value, axis.timed_out))

    assert not execute(path, child)
    assert targets == [0.0, 1.0, 2.0]
    expected = [(0.0, False), (2.0, False)]
    if not skip_unstable:
        expected.insert(1, (1.0, True))
    assert observed == expected
    assert axis.data.x.tolist() == ([2.0] if skip_unstable else [1.0, 2.0])


@pytest.mark.parametrize("kind", ["sweep"])
@pytest.mark.parametrize("path", ["direct", "generated"])
@pytest.mark.parametrize("explicit_x", [False, True])
def test_ramp_sweep_keeps_targets_separate_from_sampled_coordinates(
    state_case, monkeypatch, path, explicit_x
):
    axis, child_output, execute = state_case
    axis.sweep_generator = MultiSegmentRampSweepGenerator(
        start=0.0,
        segments=[("target_expression", 1.0, True), (20.0, 1.0, True)],
        poll_seconds=0.0,
        state_sweep=axis,
    )
    axis.engine_namespace["target_expression"] = 10.0
    if explicit_x:
        axis.collect_output_roles = {"readback:Measured": "x"}
    targets = []
    samples = iter([1.0, 2.0, 3.0])
    reached_target = iter([True, False, True, True])
    monkeypatch.setattr(axis, "set_target", targets.append)
    monkeypatch.setattr(axis, "get_state", lambda: next(samples))
    monkeypatch.setattr(axis, "is_at_target", lambda: next(reached_target))

    observed = []

    def child():
        observed.append((axis.segment, axis.value, axis.readback))
        axis.engine_namespace["target_expression"] = 99.0
        child_output.value = axis.readback * 10.0

    assert not execute(path, child)
    assert targets == [10.0, 20.0]
    assert observed == [(0, 10.0, 1.0), (0, 10.0, 2.0), (1, 20.0, 3.0)]
    assert axis.data.x.tolist() == ([10.0, 20.0, 30.0] if explicit_x else [1.0, 2.0, 3.0])
    if explicit_x:
        assert axis.data.df["state"].tolist() == [1.0, 2.0, 3.0]


@pytest.mark.parametrize("kind", ["sweep"])
@pytest.mark.parametrize("path", ["direct", "generated"])
@pytest.mark.parametrize("explicit_x", [False, True])
def test_long_sweep_point_averages_readback_and_reuses_closing_sample(
    state_case, monkeypatch, path, explicit_x
):
    axis, child_output, execute = state_case
    axis.sweep_generator = MultiSegmentRampSweepGenerator(
        start=0.0, segments=[(10.0, 1.0, True)], poll_seconds=0.0, state_sweep=axis
    )
    axis.collect_outputs = ["axis:Value", "readback:Measured"]
    if explicit_x:
        axis.collect_output_roles = {"readback:Measured": "x"}
    reached_target = iter([True, False, True])
    monkeypatch.setattr(axis, "is_at_target", lambda: next(reached_target))

    now = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(sweep_base, "datetime", SimpleNamespace(now=lambda *, tz: now))
    cached_sample = (1.0, now - timedelta(seconds=0.6))
    hardware_reads = []

    def refresh_sample():
        nonlocal cached_sample
        hardware_reads.append(now)
        # The opening refresh can share a recent poll that completed just before it.
        if len(hardware_reads) == 1:
            cached_sample = (2.0, now - timedelta(seconds=0.3))
        else:
            cached_sample = (4.0, now)
        return cached_sample

    controller = SimpleNamespace(
        get_engine_state=lambda: cached_sample, read_controller_state=refresh_sample
    )
    monkeypatch.setattr(
        axis,
        "read_sweep_sample",
        lambda *, refresh=False: axis._read_controller_sweep_sample(
            controller, lambda sample: sample, refresh=refresh
        ),
    )
    observed = []

    def child():
        nonlocal now
        observed.append(axis.readback)
        child_output.value = axis.readback * 10.0
        now += timedelta(seconds=0.8 if axis.ix == 0 else 1.0)

    assert not execute(path, child)
    assert observed == [2.0, 4.0]
    assert hardware_reads == [now - timedelta(seconds=1.8), now - timedelta(seconds=1.0)]
    assert axis.data.df["axis:Value"].tolist() == [3.0, 4.0]
    assert axis.data.x.tolist() == ([20.0, 40.0] if explicit_x else [3.0, 4.0])
    if explicit_x:
        assert axis.data.df["state"].tolist() == [3.0, 4.0]


@pytest.mark.parametrize("kind", ["scan", "sweep"])
@pytest.mark.parametrize("path", ["direct", "generated"])
@pytest.mark.parametrize("clear", [False, True])
@pytest.mark.parametrize("collect", [False, True])
def test_collection_flags_and_child_measurements_match(state_case, kind, path, clear, collect):
    axis, readback, execute = state_case
    axis.collect_data = True
    if kind == "sweep":
        axis.readback = -1.0
    else:
        axis.value = -1.0
    axis.meas_flag = True
    readback.value = 99.0
    axis.collect()
    axis.clear_on_start = clear
    axis.collect_data = collect
    visited = []

    def child():
        visited.append((axis.readback, axis.meas_flag))
        readback.value = axis.readback * 10

    assert not execute(path, child)
    assert visited == [(0.0, False), (1.0, True), (2.0, True)]
    expected = ([] if clear else [-1.0]) + ([1.0, 2.0] if collect else [])
    assert axis.data.x.tolist() == expected
    if collect:
        assert axis.data.df["Measured signal"].tolist() == ([] if clear else [99.0]) + [
            10.0,
            20.0,
        ]


@pytest.mark.parametrize("kind", ["scan", "sweep"])
@pytest.mark.parametrize("path", ["direct", "generated"])
def test_failed_child_does_not_collect_and_disconnects(state_case, monkeypatch, kind, path):
    axis, _, execute = state_case
    axis.collect_data = True
    disconnected = []
    monkeypatch.setattr(axis, "disconnect", lambda: disconnected.append(True))
    rates = []
    if kind == "sweep":
        controller = SimpleNamespace(polling_rate_hz=2.0, set_polling_rate=rates.append)
        monkeypatch.setattr(axis, "_engine", lambda: controller, raising=False)
        axis.engine_polling_rate_hz = 10.0

    def child():
        raise RuntimeError("child failed")

    if path == "direct":
        with pytest.raises(RuntimeError, match="child failed"):
            execute(path, child)
    else:
        errors = execute(path, child)
        assert len(errors) == 1
        assert "child failed" in errors[0]
    assert axis.data.df.empty
    assert disconnected == [True]
    if kind == "sweep":
        assert axis._previous_engine_polling_rate_hz is None
        assert rates == [10.0, 2.0]


@pytest.mark.parametrize("kind", ["scan", "sweep"])
@pytest.mark.parametrize("path", ["direct", "generated"])
@pytest.mark.parametrize("clear_filter", ["axis.readback == 0", "False"])
def test_repeated_execution_resets_metadata_before_clear_filter(state_case, path, clear_filter):
    axis, readback, execute = state_case
    axis.clear_filter = clear_filter

    def child():
        readback.value = axis.readback

    assert not execute(path, child)
    assert not execute(path, child)
    expected = [1.0, 2.0] if clear_filter != "False" else [1.0, 2.0, 1.0, 2.0]
    assert axis.data.x.tolist() == expected


@pytest.mark.parametrize("kind", ["scan", "sweep"])
@pytest.mark.parametrize("path", ["direct", "generated"])
@pytest.mark.parametrize("collect_filter", ["False", "True"])
def test_collection_filter_controls_rows_on_both_paths(state_case, path, collect_filter):
    axis, readback, execute = state_case
    axis.collect_data = True
    axis.collect_filter = collect_filter

    def child():
        readback.value = axis.readback

    assert not execute(path, child)
    assert axis.data.x.tolist() == ([1.0, 2.0] if collect_filter == "True" else [])


@pytest.mark.parametrize("kind", ["scan", "sweep"])
@pytest.mark.parametrize(
    ("command_type", "visited", "later", "collected"),
    [(BreakIfCommand, [0, 1], [0], [1]), (ContinueIfCommand, [0, 1, 2], [0, 2], [1, 2])],
)
def test_loop_control_finishes_point_before_changing_flow(
    state_case, engine, command_type, visited, later, collected
):
    axis, _, execute = state_case
    control = command_type(condition="axis.readback == 1")
    tail = _Readback()
    tail.instance_name = "tail"
    engine.add_plugin("tail", tail)
    reached = []
    ran_tail = []
    saved = []
    tail.callback = lambda: ran_tail.append(axis.readback)

    def child():
        reached.append(axis.readback)
        assert defer_sequence_action("iteration", lambda: saved.append(axis.data.x.tolist()))

    assert not execute("generated", child, after=[control, tail])
    assert reached == visited
    assert ran_tail == later
    assert axis.data.x.tolist() == collected
    assert saved == [[], *[collected[: index + 1] for index in range(len(collected))]]


@pytest.mark.parametrize("kind", ["scan", "sweep"])
@pytest.mark.parametrize("path", ["direct", "generated"])
def test_skip_collection_clears_live_flag_for_only_current_point(state_case, path):
    axis, _, execute = state_case
    skip = SkipCollectionCommand()
    flags = []

    def child():
        if path == "direct" and axis.readback == 1:
            skip()
        flags.append(axis.meas_flag)

    reject = (IfCommand(condition="axis.readback == 1"), [skip])
    assert not execute(path, child, before=[reject] if path == "generated" else [])
    assert flags == [False, False, True]
    assert axis.data.x.tolist() == [2.0]


@pytest.mark.parametrize("kind", ["scan", "sweep"])
@pytest.mark.parametrize("save_format", ["tdi", "nexus"])
@pytest.mark.parametrize("batch", [False, True])
def test_deferred_save_copies_only_new_rows_with_their_point_reading(
    state_case, engine, monkeypatch, tmp_path, save_format, batch
):
    axis, readback, execute = state_case
    dummy = DummyPlugin()
    save = SaveCommand()
    save.incremental_save = True
    save.save_format = save_format
    path = tmp_path / f"collected.{save_format}"
    save.path_expr = repr(str(path))
    engine.add_plugin("dummy", dummy)
    engine.add_plugin("save", save)
    engine.update_step_plugin_catalog([axis, readback, dummy, save])

    after_save = _Readback()
    after_save.instance_name = "after_save"
    engine.add_plugin("after_save", after_save)
    after_save.callback = lambda: setattr(dummy, "data", {"Dummy": TraceData.from_xy([0.0], [99.0])})
    condition = "axis.readback == 2" if batch else "axis.meas_flag"

    copied = []
    original = pd.Series.to_numpy

    def spy(series, *args, **kwargs):
        if series.name == "Measured signal" and kwargs.get("copy"):
            copied.append(len(series))
        return original(series, *args, **kwargs)

    monkeypatch.setattr(pd.Series, "to_numpy", spy)

    def acquire():
        readback.value = axis.readback * 10
        dummy.data = {"Dummy": TraceData.from_xy([0.0], [readback.value])}

    assert not execute("generated", acquire, after=[(IfCommand(condition=condition), [save]), after_save])
    assert copied == ([2] if batch else [1, 1])
    if save_format == "tdi":
        header, *rows = [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]
        field = header.index("axis.data:Measured signal ()")
        signal = header.index("dummy:Dummy:y ()")
        measured = [float(row[field]) for row in rows if row[field]]
        short = [float(row[signal]) for row in rows if row[field]]
    else:
        h5py = pytest.importorskip("h5py")
        with h5py.File(path) as handle:
            columns = {ds.attrs["original_name"]: ds[:].tolist() for ds in handle["entry/data"].values()}
        measured = columns["axis.data:Measured signal ()"]
        short = columns["dummy:Dummy:y ()"]
    assert measured == [10.0, 20.0]
    assert short == pytest.approx([float("nan") if batch else 10.0, 20.0], nan_ok=True)


@pytest.mark.parametrize("kind", ["scan"])
def test_save_flushes_earlier_rows_on_a_point_rejected_by_collection(state_case, engine, tmp_path):
    axis, _, execute = state_case
    save = SaveCommand()
    save.incremental_save = True
    path = tmp_path / "batch.txt"
    save.path_expr = repr(str(path))
    engine.add_plugin("save", save)
    final_batch = IfCommand(condition="axis.value == 2")

    assert not execute(
        "generated", lambda: None, after=[(final_batch, [save, SkipCollectionCommand()])]
    )
    assert axis.data.x.tolist() == [1.0]
    data = [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]
    field = data[0].index("axis.data:Value ()")
    assert [row[field] for row in data[1:] if row[field]] == ["1.0"]


@pytest.mark.parametrize("kind", ["scan"])
@pytest.mark.parametrize("select_outer_in_inner", [False, True])
def test_nested_save_uses_its_position_and_root_drains_before_disconnect(
    state_case, engine, monkeypatch, tmp_path, select_outer_in_inner
):
    outer, readback, execute = state_case
    inner = CounterPlugin()
    inner.instance_name = "inner"
    inner.scan_generator = ListScanGenerator(stages=[(10.0, True)])
    inner.collect_outputs = []
    inner_save, outer_save = SaveCommand(), SaveCommand()
    inner_path, outer_path = tmp_path / "inner.txt", tmp_path / "outer.txt"
    for plugin, name, path in [(inner_save, "inner_save", inner_path), (outer_save, "outer_save", outer_path)]:
        plugin.instance_name = name
        plugin.path_expr = repr(str(path))
        plugin.incremental_save = True
        use_inner_table = name == "inner_save" and not select_outer_in_inner
        plugin.trace_selection = {"inner.data": use_inner_table, "axis.data": not use_inner_table}
        engine.add_plugin(name, plugin)
    inner_tail, join, root_step = _Readback(), _Readback(), _Readback()
    inner_tail.instance_name = "inner_tail"
    join.instance_name, root_step.instance_name = "join", "root_step"
    for plugin in (inner, inner_tail, join, root_step):
        engine.add_plugin(plugin.instance_name, plugin)
    engine.update_step_plugin_catalog([outer, inner, readback, inner_save, outer_save])
    events = []

    def before_inner_collection():
        assert not inner_path.exists()

    def at_join():
        assert inner_path.exists()
        assert not outer_path.exists()
        events.append("joined")

    def at_root():
        assert outer_path.exists()
        assert defer_sequence_action("iteration", lambda: events.append("root iteration"))
        assert defer_sequence_action("sequence", lambda: events.append("root sequence"))
        events.append("root body")

    inner_tail.callback, join.callback, root_step.callback = before_inner_collection, at_join, at_root
    monkeypatch.setattr(outer, "disconnect", lambda: events.append("disconnected"))
    measure = IfCommand(condition="axis.value == 1")
    assert not execute(
        "generated", lambda: None,
        after=[(measure, [(inner, [inner_save, inner_tail]), join, outer_save])], following=[root_step],
    )
    assert events == ["joined", "root body", "root iteration", "root sequence", "disconnected"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
