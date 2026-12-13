"""Run DAQ magnet steps through generated scripts against a simulated rig."""

from time import sleep

import pytest

from stoner_measurement.core.controller_providers import ControllerInstance, ControllerRegistry
from stoner_measurement.daq_magnet_control.engine import (
    DaqMagnetService,
    FieldOperationState,
    FieldSettleTimeout,
)
from stoner_measurement.daq_magnet_control.provider import DAQ_MAGNET_PROVIDER
from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.plugins.command.loop_control import BreakIfCommand
from stoner_measurement.plugins.command.save import SaveCommand
from stoner_measurement.plugins.daq_magnet import (
    DaqFieldScanPlugin,
    DaqFieldSweepPlugin,
    DaqSetFieldCommand,
)
from stoner_measurement.scan.list_generator import ListScanGenerator


class _SlowAcquisition(CommandPlugin):
    """A child that occupies enough time for the field to keep changing."""

    @property
    def name(self):
        return "Slow acquisition"

    def execute(self):
        sleep(0.15)


@pytest.fixture
def magnet_registry(engine, null_plot_display_host):
    registry = ControllerRegistry((DAQ_MAGNET_PROVIDER,))
    settings = {"device": "IntegrationMagnet", "sample_rate": 100, "settle_dwell": 0.02}
    registry.start(
        (ControllerInstance("daq_magnet", DAQ_MAGNET_PROVIDER.provider_id, settings=settings),)
    )
    engine.controller_registry = registry
    yield registry
    engine.stop()
    registry.shutdown()


def _run(engine, qtbot, steps, plugins):
    for name, plugin in plugins.items():
        plugin.instance_name = name
        engine.add_plugin(name, plugin)
    engine.update_step_plugin_catalog(list(plugins.values()))
    code = engine.generate_sequence_code(steps, plugins)
    failures = []
    engine.script_failed.connect(failures.append)
    engine.run_script(code)
    qtbot.waitUntil(lambda: engine.is_plot_idle, timeout=8000)
    assert not failures, failures[0] if failures else ""


def test_set_scan_and_incremental_save(magnet_registry, engine, qtbot, tmp_path):
    command = DaqSetFieldCommand()
    command.target = 0.02
    command.rate = 1.0
    scan = DaqFieldScanPlugin()
    scan.rate = 1.0
    scan.scan_generator = ListScanGenerator(stages=[(0.01, True), (0.03, True)])
    save = SaveCommand()
    save.trace_selection = {"scan.data": True}
    save.incremental_save = True
    save.no_overwrite = False
    path = tmp_path / "scan.txt"
    save.path_expr = repr(str(path))
    _run(
        engine,
        qtbot,
        ["command", ("scan", ["save"])],
        {"command": command, "scan": scan, "save": save},
    )
    assert command.sample.field == pytest.approx(0.02)
    assert scan.data.x.tolist() == pytest.approx([0.01, 0.03])
    assert scan.data.row_count == 2
    rows = [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()[1:]]
    assert [float(row[1]) for row in rows if len(row) > 1 and row[1]] == pytest.approx([0.01, 0.03])


def test_timed_sweep_keeps_moving_during_a_slow_child(magnet_registry, engine, qtbot):
    sweep = DaqFieldSweepPlugin()
    sweep.sweep_generator.start_rate = 1.0
    sweep.sweep_generator.poll_seconds = 0.03
    sweep.sweep_generator.segments = [(0.05, 0.4, True), (0.12, 0.4, True)]
    _run(engine, qtbot, [("sweep", ["slow"])], {"sweep": sweep, "slow": _SlowAcquisition()})
    samples = sweep.field_samples.df
    assert set(samples.segment) == {-1, 0, 1}
    assert samples.field.iloc[-1] == pytest.approx(0.12)
    assert sweep.data.row_count >= 1
    assert "segment boundary" in sweep.data.df["sweep:Field association"].tolist()


def test_field_scan_only_skips_recoverable_timeouts(magnet_registry, engine, monkeypatch):
    scan = DaqFieldScanPlugin()
    engine.add_plugin("scan", scan)
    service = engine.require_controller("daq_magnet", DaqMagnetService)
    service.connect().result(2)
    monkeypatch.setattr(DaqFieldScanPlugin, "settle_timeout", property(lambda self: 0.06))
    service._backend.field_offset = 0.02
    scan.value = 0.01
    scan.meas_flag = True
    scan.skip_unsettled = True
    assert scan._ramp_to_scan_point() is False
    assert not scan.meas_flag
    assert scan.skipped_points.df["disposition"].tolist() == ["skipped"]
    scan.skip_unsettled = False
    with pytest.raises(FieldSettleTimeout):
        scan._ramp_to_scan_point()
    assert scan.skipped_points.df["disposition"].tolist() == ["skipped", "aborted"]
    service._backend.field_offset = 0.0
    scan.value = 0.02
    assert scan._ramp_to_scan_point()
    assert scan.get_state() == pytest.approx(0.02)


def test_early_break_stops_a_field_sweep_and_releases_write_ownership(
    magnet_registry, engine, qtbot
):
    sweep = DaqFieldSweepPlugin()
    sweep.sweep_generator.segments = [(0.25, 0.2, True)]
    follow = DaqSetFieldCommand()
    follow.rate = 1.0
    _run(
        engine,
        qtbot,
        [("sweep", ["leave"]), "follow"],
        {"sweep": sweep, "leave": BreakIfCommand(condition="True"), "follow": follow},
    )
    assert sweep.operation.state is FieldOperationState.CANCELLED
    assert follow.sample.field == pytest.approx(0.0)
