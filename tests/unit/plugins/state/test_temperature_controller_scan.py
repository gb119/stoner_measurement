"""Focused tests for discrete temperature-controller state scans."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from qtpy.QtWidgets import QCheckBox

from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.state_scan import TemperatureControllerScanPlugin
from stoner_measurement.temperature_control.types import EngineStatus, TemperatureEngineState
from stoner_measurement.ui.widgets import SISpinBox


def test_temperature_scan_defaults_to_twenty_minute_stability_timeout(qapp):
    plugin = TemperatureControllerScanPlugin()

    assert plugin.settle_timeout_minutes == 20.0
    assert plugin.settle_timeout == 1200.0


def test_temperature_scan_stability_timeout_round_trips(qapp):
    plugin = TemperatureControllerScanPlugin()
    plugin.settle_timeout_minutes = "temperature_controller.value / 10"

    restored = BasePlugin.from_json(plugin.to_json())

    assert isinstance(restored, TemperatureControllerScanPlugin)
    assert restored.settle_timeout_minutes == "temperature_controller.value / 10"


def test_temperature_scan_reevaluates_timeout_for_each_setpoint(qapp, engine):
    plugin = TemperatureControllerScanPlugin()
    plugin.settle_timeout_minutes = "temperature_controller.value / 10"
    engine.add_plugin("temperature_controller", plugin)

    plugin.value = 100.0
    first_timeout = plugin.settle_timeout
    plugin.value = 200.0
    second_timeout = plugin.settle_timeout

    assert first_timeout == 600.0
    assert second_timeout == 1200.0


def test_temperature_scan_settings_expose_stability_timeout(qapp, managed_plugin_config_tabs):
    plugin = TemperatureControllerScanPlugin()
    settings = dict(managed_plugin_config_tabs(plugin))["Settings"]
    timeout = settings.findChild(SISpinBox, "scan_settle_timeout_minutes")

    assert timeout is not None
    assert timeout.value() == 20.0
    assert timeout.opts["suffix"] == "min"

    timeout.setValue(30.0)

    assert plugin.settle_timeout_minutes == 30.0
    assert plugin.settle_timeout == 1800.0

    timeout.setValue("temperature_controller.value / 10")

    assert plugin.settle_timeout_minutes == "temperature_controller.value / 10"


def test_temperature_scan_skip_unstable_points_setting(qapp, managed_plugin_config_tabs):
    legacy = TemperatureControllerScanPlugin().to_json()
    assert legacy.pop("skip_unstable_points") is False
    plugin = BasePlugin.from_json(legacy)
    settings = dict(managed_plugin_config_tabs(plugin))["Settings"]
    checkbox = settings.findChild(QCheckBox, "scan_skip_unstable_points")

    assert checkbox is not None
    assert not checkbox.isChecked()
    checkbox.setChecked(True)
    restored = BasePlugin.from_json(plugin.to_json())
    assert restored.skip_unstable_points is True
    restored_settings = dict(managed_plugin_config_tabs(restored))["Settings"]
    assert restored_settings.findChild(QCheckBox, "scan_skip_unstable_points").isChecked()


def test_temperature_scan_records_timeout(monkeypatch, qapp):
    plugin = TemperatureControllerScanPlugin()
    controller = SimpleNamespace(
        connected_driver=None,
        get_engine_state=lambda: TemperatureEngineState(engine_status=EngineStatus.POLLING),
    )
    monkeypatch.setattr(plugin, "_engine", lambda: controller)
    plugin.settle_timeout_minutes = 0.001
    monkeypatch.setattr(plugin, "set_state", lambda _value: None)
    monkeypatch.setattr(plugin, "get_state", lambda: 4.0)
    monkeypatch.setattr(plugin, "is_at_target", lambda: False)
    times = iter((0.0, 10.0))
    monkeypatch.setattr(
        "stoner_measurement.plugins.state_scan.base.time.monotonic",
        lambda: next(times),
    )

    plugin.ramp_to(5.0, poll_interval=0.0)

    assert plugin.timed_out is True
    assert plugin.reported_values()["temperature_controller:Timed Out"] == (
        "temperature_controller.timed_out"
    )


def test_temperature_scan_skip_unstable_points_propagates_controller_failure(monkeypatch, qapp):
    plugin = TemperatureControllerScanPlugin()
    plugin.skip_unstable_points = True
    controller = SimpleNamespace(
        connected_driver=None,
        get_engine_state=lambda: TemperatureEngineState(engine_status=EngineStatus.ERROR),
    )
    monkeypatch.setattr(plugin, "_engine", lambda: controller)
    monkeypatch.setattr(plugin, "set_state", lambda _value: None)

    with pytest.raises(RuntimeError, match="is error"):
        plugin.ramp_to(5.0)


def test_temperature_scan_resets_timeout_on_next_operation(monkeypatch, qapp):
    plugin = TemperatureControllerScanPlugin()
    controller = SimpleNamespace(
        connected_driver=None,
        get_engine_state=lambda: TemperatureEngineState(engine_status=EngineStatus.POLLING),
    )
    monkeypatch.setattr(plugin, "_engine", lambda: controller)
    plugin.timed_out = True
    monkeypatch.setattr(plugin, "set_state", lambda _value: None)
    monkeypatch.setattr(plugin, "is_at_target", lambda: True)
    monkeypatch.setattr(plugin, "get_state", lambda: 5.0)

    plugin.ramp_to(5.0, poll_interval=0.0)

    assert plugin.timed_out is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
