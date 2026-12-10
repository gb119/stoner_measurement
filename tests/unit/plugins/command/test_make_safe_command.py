"""Tests for MakeSafeCommand."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from qtpy.QtWidgets import QCheckBox, QLabel

from stoner_measurement.magnet_control.engine import MagnetControllerEngine
from stoner_measurement.motor_control.engine import MotorControllerEngine
from stoner_measurement.plugins.command.make_safe import MakeSafeCommand
from stoner_measurement.plugins.trace.dummy import DummyPlugin
from stoner_measurement.pressure_control.engine import PressureControllerEngine
from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
from stoner_measurement.xray_control.engine import XrayControllerEngine


@pytest.fixture
def feature_config(monkeypatch):
    """Keep the feature selections independent of the local Preferences file."""
    features = {}
    monkeypatch.setattr("stoner_measurement.plugins.command.make_safe.load_app_config", lambda: {"features": features})
    return features


def test_defaults_json_and_widget(managed_qt_widget, feature_config):
    command = MakeSafeCommand()
    assert (command.temperature, command.magnet, command.motor) == (True, True, True)
    assert not any((command.pressure, command.xray, command.always_make_safe))
    widget = managed_qt_widget(command.config_widget())
    checks = widget.findChildren(QCheckBox)
    assert len(checks) == 6
    for check in checks:
        check.setChecked(not check.isChecked())
    restored = MakeSafeCommand.from_json(command.to_json())
    assert not any((restored.temperature, restored.magnet, restored.motor))
    assert all((restored.pressure, restored.xray, restored.always_make_safe))
    legacy = command.to_json()
    del legacy["pressure"], legacy["xray"]
    restored_legacy = MakeSafeCommand.from_json(legacy)
    assert not any((restored_legacy.pressure, restored_legacy.xray))


def test_cached_config_shows_only_enabled_feature_rows(managed_plugin_config_tabs, feature_config):
    feature_config.update(magnetic_field=False, pressure=False)
    command = MakeSafeCommand()
    tabs = managed_plugin_config_tabs(command)
    general = dict(tabs)["General"]
    rows = {label.text(): (label, label.buddy()) for label in general.findChildren(QLabel) if label.buddy()}

    assert all(widget.isHidden() for widget in rows["Magnet:"])
    assert all(widget.isHidden() for widget in rows["Pressure/power (placeholder):"])
    assert not any(widget.isHidden() for widget in rows["X-ray (placeholder):"])
    assert not any(widget.isHidden() for widget in rows["Motor:"])

    feature_config.update(magnetic_field=True, motor_position=False, xray=False)
    assert command.config_tabs() is tabs
    assert not any(widget.isHidden() for widget in rows["Magnet:"])
    assert rows["Magnet:"][1].isChecked()
    assert all(widget.isHidden() for widget in rows["Motor:"])
    assert all(widget.isHidden() for widget in rows["X-ray (placeholder):"])


def test_execute_calls_each_selected_enabled_engine_once(monkeypatch, qapp, feature_config):
    calls = Mock()
    factories = {}
    for name, engine in (
        ("temperature", TemperatureControllerEngine),
        ("magnet", MagnetControllerEngine),
        ("motor", MotorControllerEngine),
        ("pressure", PressureControllerEngine),
        ("xray", XrayControllerEngine),
    ):
        factories[name] = Mock(return_value=SimpleNamespace(make_safe=getattr(calls, name)))
        monkeypatch.setattr(engine, "instance", factories[name])

    command = MakeSafeCommand()
    command.temperature = False
    command.pressure = command.xray = True
    feature_config.update(magnetic_field=False, pressure=False)
    command.execute()

    assert [item[0] for item in calls.mock_calls] == ["motor", "xray"]
    for skipped in ("temperature", "magnet", "pressure"):
        factories[skipped].assert_not_called()

    calls.reset_mock()
    feature_config.clear()
    command.temperature = True
    command.execute()
    assert [item[0] for item in calls.mock_calls] == ["temperature", "magnet", "motor", "pressure", "xray"]


def test_always_make_safe_precedes_lifecycle_disconnect(qapp, engine):
    command = MakeSafeCommand()
    command.always_make_safe = True
    trace = DummyPlugin()
    code = engine.generate_sequence_code(
        ["dummy", "make_safe"], {"dummy": trace, "make_safe": command}
    )
    finally_body = code.split("finally:", maxsplit=1)[1]
    assert finally_body.index("make_safe()") < finally_body.index("dummy.disconnect()")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
