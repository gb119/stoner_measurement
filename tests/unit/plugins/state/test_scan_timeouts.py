"""Shared per-point timeout settings for every built-in state scan."""

from types import SimpleNamespace

import pytest

from stoner_measurement.plugins import state_scan
from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.ui.widgets import TimeIntervalSpinBox

SCAN_CLASSES = [
    getattr(state_scan, name) for name in state_scan.__all__ if name != "StateScanPlugin"
]


@pytest.mark.parametrize("cls", SCAN_CLASSES)
def test_shared_timeout_defaults_restore_and_controls(cls, qapp, managed_plugin_config_tabs):
    plugin = cls()
    expected_minutes = (
        20.0
        if cls
        in (state_scan.MagnetControllerScanPlugin, state_scan.TemperatureControllerScanPlugin)
        else 1.0
    )
    assert plugin.settle_timeout == 60.0 * expected_minutes
    legacy = plugin.to_json()
    legacy.pop("settle_timeout_minutes")
    assert BasePlugin.from_json(legacy).settle_timeout == 60.0 * expected_minutes
    settings = dict(managed_plugin_config_tabs(plugin))["Settings"]
    editors = settings.findChildren(TimeIntervalSpinBox, "scan_settle_timeout_minutes")
    assert len(editors) == 1
    editor = editors[0]
    assert editor.minutes == expected_minutes
    editor.lineEdit().setText("450 seconds")
    editor.editingFinished.emit()
    assert plugin.settle_timeout == 450.0
    assert plugin.to_json()["settle_timeout_minutes"] == 7.5
    editor.setValue("scan.value + 1")
    restored = BasePlugin.from_json(plugin.to_json())
    assert restored.settle_timeout_minutes == "scan.value + 1"


def test_timeout_expression_is_evaluated_per_point(qapp, engine):
    plugin = state_scan.CounterPlugin()
    engine.add_plugin("scan", plugin)
    plugin.settle_timeout_minutes = "scan.value + 1"
    plugin.value = 1.0
    assert plugin.settle_timeout == 120.0
    plugin.value = 2.0
    assert plugin.settle_timeout == 180.0


def test_wait_uses_configured_timeout_and_continues_on_expiry(qapp, monkeypatch):
    plugin = state_scan.CounterPlugin()
    plugin.value = 3.0
    plugin.settle_timeout_minutes = 2.0
    monkeypatch.setattr(plugin, "is_at_target", lambda: False)
    readings = iter([2.0, 2.5])
    monkeypatch.setattr(plugin, "get_state", lambda: next(readings))
    times = iter([0.0, 61.0, 61.0, 121.0])
    monkeypatch.setattr(
        "stoner_measurement.plugins.state_scan.base.time.monotonic", lambda: next(times)
    )
    monkeypatch.setattr("stoner_measurement.plugins.state_scan.base.time.sleep", lambda _: None)
    errors = []
    plugin.state_error.connect(errors.append)
    plugin.ramp_to(3.0)
    assert plugin.timed_out
    assert plugin.readback == 2.5
    assert plugin.value == 3.0
    assert len(errors) == 1
    assert "120.0s" in errors[0]


@pytest.mark.parametrize(
    "scan_class",
    [state_scan.MotorControllerScanPlugin, state_scan.MagnetControllerScanPlugin,
     state_scan.TemperatureControllerScanPlugin],
)
def test_controller_scan_adds_transition_estimate_to_stability_timeout(qapp, monkeypatch, scan_class):
    plugin = scan_class()
    plugin.settle_timeout_minutes = 0.1
    events = []

    def estimate(target, **options):
        events.append((target, options))
        return 5.0

    controller = SimpleNamespace(estimate_transition_seconds=estimate)
    monkeypatch.setattr(plugin, "_engine", lambda: controller)
    monkeypatch.setattr(scan_class, "limits", property(lambda _: (-100.0, 100.0)))
    monkeypatch.setattr(plugin, "set_state", lambda value: events.append(value))
    monkeypatch.setattr(plugin, "is_at_target", lambda: False)
    monkeypatch.setattr(plugin, "get_state", lambda: 2.0)
    times = iter((0.0, 0.0, 7.0, 7.0, 12.0))
    monkeypatch.setattr(
        "stoner_measurement.plugins.state_scan.base.time",
        SimpleNamespace(monotonic=lambda: next(times), sleep=lambda _: None),
    )
    errors = []
    plugin.state_error.connect(errors.append)

    plugin.ramp_to(3.0)

    assert plugin.timed_out
    assert errors == ["Timeout after 11.0s waiting for state to reach 3.0"]
    assert events[0] == 3.0
    if isinstance(plugin, state_scan.MotorControllerScanPlugin):
        assert events[1] == (3.0, {"direction": plugin.direction})
    elif isinstance(plugin, state_scan.TemperatureControllerScanPlugin):
        assert events[1] == (3.0, {"loop": plugin.control_loop})
    else:
        assert events[1] == (3.0, {})


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
