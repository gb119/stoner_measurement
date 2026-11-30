"""Tests for TemperatureMonitorPlugin."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from stoner_measurement.instruments.temperature_controller import SensorStatus
from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.monitor import temperature_controller as tc_module
from stoner_measurement.plugins.monitor.temperature_controller import (
    TemperatureMonitorPlugin,
    _parse_channel_list,
    _parse_int_list,
)
from stoner_measurement.temperature_control.references import ChannelRef, LoopRef
from stoner_measurement.temperature_control.types import (
    EngineStatus,
    TemperatureChannelReading,
    TemperatureEngineState,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_state(*, channels=("A", "B"), loops=(1,)) -> TemperatureEngineState:
    now = datetime.now(tz=UTC)
    readings = {
        ch: TemperatureChannelReading(
            channel=ch,
            value=300.0 + i * 10,
            timestamp=now,
            status=SensorStatus.OK,
            rate_of_change=0.5 + i * 0.1,
        )
        for i, ch in enumerate(channels)
    }
    setpoints = {lp: 295.0 + lp for lp in loops}
    heater_outputs = {lp: 10.0 * lp for lp in loops}
    stable = {lp: lp % 2 == 0 for lp in loops}
    return TemperatureEngineState(
        readings=readings,
        setpoints=setpoints,
        heater_outputs=heater_outputs,
        at_setpoint={lp: True for lp in loops},
        stable=stable,
        engine_status=EngineStatus.POLLING,
    )


class _FakeEngine:
    def __init__(self, state: TemperatureEngineState | None = None) -> None:
        self.connected_driver = SimpleNamespace()
        self.connect_calls: list[tuple[str, str, str]] = []
        self.poll_calls: int = 0
        self._state: TemperatureEngineState = state or TemperatureEngineState(
            engine_status=EngineStatus.DISCONNECTED
        )

    def get_engine_state(self) -> TemperatureEngineState:
        return self._state

    def connect_preferred_driver(self) -> None:
        """Record reconnect attempts and mirror engine failure semantics."""
        self.connect_calls.append(("preferred", "", ""))
        if self.connected_driver is None:
            raise RuntimeError("No temperature controller is connected.")

    def read_controller_state(self) -> TemperatureEngineState:
        """Simulate a controller state read and increment the poll counter."""
        self.poll_calls += 1
        return self._state


class _FakeSequenceEngine:
    def __init__(self) -> None:
        self.rebuild_calls = 0

    def _rebuild_data_catalogs(self) -> None:
        self.rebuild_calls += 1


def _make_plugin(engine: _FakeEngine, monkeypatch) -> TemperatureMonitorPlugin:
    monkeypatch.setattr(
        tc_module,
        "TemperatureControllerEngine",
        type("_FakeTCE", (), {"instance": staticmethod(lambda: engine)}),
    )
    return TemperatureMonitorPlugin()


# ---------------------------------------------------------------------------
# Helper function tests
# ---------------------------------------------------------------------------


def test_parse_int_list_valid():
    assert _parse_int_list("1, 2, 3", [1]) == [1, 2, 3]


def test_parse_int_list_deduplicated():
    assert _parse_int_list("1, 1, 2", [1]) == [1, 2]


def test_parse_int_list_empty_returns_default():
    assert _parse_int_list("", [1]) == [1]


def test_parse_int_list_invalid_returns_default():
    assert _parse_int_list("abc", [1]) == [1]


def test_parse_channel_list_none_when_blank():
    assert _parse_channel_list("") is None


def test_parse_channel_list_single():
    assert _parse_channel_list("A") == ["A"]


def test_parse_channel_list_multiple():
    assert _parse_channel_list("A, B, C") == ["A", "B", "C"]


def test_parse_channel_list_deduplicated():
    assert _parse_channel_list("A, A, B") == ["A", "B"]


# ---------------------------------------------------------------------------
# Plugin identity
# ---------------------------------------------------------------------------


def test_plugin_name(qapp):
    m = TemperatureMonitorPlugin()
    assert m.name == "Temperature Monitor"


def test_plugin_type(qapp):
    m = TemperatureMonitorPlugin()
    assert m.plugin_type == "monitor"


# ---------------------------------------------------------------------------
# quantity_names and units
# ---------------------------------------------------------------------------


def test_quantity_names_with_all_parameters(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]

    names = plugin.quantity_names
    assert "setpoint_1" in names
    assert "temperature_A" in names
    assert "heater_1" in names
    assert "rate_A" in names
    assert "stable_1" in names


def test_quantity_names_filtered_by_flags(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]
    plugin.report_setpoints = False
    plugin.report_heater = False
    plugin.report_stability = False

    names = plugin.quantity_names
    assert "setpoint_1" not in names
    assert "heater_1" not in names
    assert "stable_1" not in names
    assert "temperature_A" in names
    assert "rate_A" in names


def test_units_map(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]

    u = plugin.units
    assert u["setpoint_1"] == "K"
    assert u["temperature_A"] == "K"
    assert u["heater_1"] == "%"
    assert u["rate_A"] == "K/min"
    assert u["stable_1"] == ""


# ---------------------------------------------------------------------------
# read()
# ---------------------------------------------------------------------------


def test_read_returns_all_parameters(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]

    reading = plugin.read()

    assert reading["setpoint_1"] == pytest.approx(296.0)
    assert reading["temperature_A"] == pytest.approx(300.0)
    assert reading["heater_1"] == pytest.approx(10.0)
    assert reading["rate_A"] == pytest.approx(0.5)
    assert reading["stable_1"] == 0.0  # loop 1 is not stable (odd)


def test_read_stable_flag(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[2])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [2]

    reading = plugin.read()
    assert reading["stable_2"] == 1.0  # loop 2 is stable (even)


def test_read_nan_when_channel_missing(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["B"]  # "B" not in state.readings
    plugin.control_loops = [1]

    reading = plugin.read()
    assert math.isnan(reading["temperature_B"])
    assert math.isnan(reading["rate_B"])


def test_read_nan_when_loop_missing(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [9]  # loop 9 not in state

    reading = plugin.read()
    assert math.isnan(reading["setpoint_9"])
    assert math.isnan(reading["heater_9"])
    assert math.isnan(reading["stable_9"])


def test_quantity_names_falls_back_to_driver_channels(monkeypatch, qapp):
    state = _make_state(channels=[], loops=[1])
    engine = _FakeEngine(state)
    engine.connected_driver = SimpleNamespace(
        get_capabilities=lambda: SimpleNamespace(input_channels=["A", "B"])
    )
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = None
    plugin.control_loops = [1]

    names = plugin.quantity_names
    assert "temperature_A" in names
    assert "temperature_B" in names


def test_read_caches_last_reading(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]

    plugin.read()
    assert "setpoint_1" in plugin.last_reading


def test_read_force_poll_triggers_engine_poll(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]

    assert engine.poll_calls == 0
    reading = plugin.read(force_poll=True)
    assert engine.poll_calls == 1
    assert reading["setpoint_1"] == pytest.approx(296.0)


def test_read_no_force_poll_does_not_trigger_engine_poll(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]

    plugin.read()
    assert engine.poll_calls == 0


def test_read_force_poll_falls_back_to_cached_state_when_poll_returns_none(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)

    def _returning_none():
        engine.poll_calls += 1
        return None

    engine.read_controller_state = _returning_none  # type: ignore[method-assign]

    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]

    reading = plugin.read(force_poll=True)
    assert engine.poll_calls == 1
    # Falls back to cached state — values should still be present
    assert reading["setpoint_1"] == pytest.approx(296.0)


# ---------------------------------------------------------------------------
# Accessor methods
# ---------------------------------------------------------------------------


def test_setpoint_method(monkeypatch, qapp):
    state = _make_state(channels=[], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    assert plugin.setpoint(1) == pytest.approx(296.0)
    assert math.isnan(plugin.setpoint(99))


def test_temperature_method(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    assert plugin.temperature("A") == pytest.approx(300.0)
    assert math.isnan(plugin.temperature("Z"))


def test_heater_method(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    assert plugin.heater(1) == pytest.approx(10.0)
    assert math.isnan(plugin.heater(99))


def test_rate_method(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    assert plugin.rate("A") == pytest.approx(0.5)
    assert math.isnan(plugin.rate("Z"))


def test_stable_method(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1, 2])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    assert plugin.stable(1) == 0.0   # odd loop = not stable
    assert plugin.stable(2) == 1.0   # even loop = stable
    assert math.isnan(plugin.stable(99))  # unknown loop = unavailable


# ---------------------------------------------------------------------------
# connect / disconnect
# ---------------------------------------------------------------------------


def test_connect_uses_existing_engine_connection(monkeypatch, qapp):
    engine = _FakeEngine()
    plugin = _make_plugin(engine, monkeypatch)
    plugin.connect()
    assert engine.connect_calls == []
    plugin.disconnect()


def test_connect_raises_without_connected_controller(monkeypatch, qapp):
    engine = _FakeEngine()
    engine.connected_driver = None
    plugin = _make_plugin(engine, monkeypatch)
    with pytest.raises(RuntimeError, match="No temperature controller is connected"):
        plugin.connect()


def test_connect_does_not_reconnect_when_already_connected(monkeypatch, qapp):
    engine = _FakeEngine()
    engine.connected_driver = SimpleNamespace()
    plugin = _make_plugin(engine, monkeypatch)
    plugin.connect()
    assert engine.connect_calls == []
    plugin.disconnect()


def test_connect_ignores_driver_name_when_engine_is_connected(monkeypatch, qapp):
    engine = _FakeEngine()
    engine.connected_driver = SimpleNamespace()
    plugin = _make_plugin(engine, monkeypatch)
    plugin.connect()
    assert engine.connect_calls == []
    plugin.disconnect()


# ---------------------------------------------------------------------------
# reported_values
# ---------------------------------------------------------------------------


def test_reported_values_all_parameters(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]
    var = plugin.instance_name

    vals = plugin.reported_values()
    assert f"{var}:Setpoint loop 1" in vals
    assert vals[f"{var}:Setpoint loop 1"] == f"{var}.setpoint_1"
    assert f"{var}:Temperature A" in vals
    assert vals[f"{var}:Temperature A"] == f"{var}.temperature_a"
    assert f"{var}:Heater loop 1" in vals
    assert vals[f"{var}:Heater loop 1"] == f"{var}.heater_1"
    assert f"{var}:Rate A" in vals
    assert vals[f"{var}:Rate A"] == f"{var}.rate_a"
    assert f"{var}:Stable loop 1" in vals
    assert vals[f"{var}:Stable loop 1"] == f"{var}.stable_1"


def test_reading_attributes_distinguish_secondary_and_colliding_channels(monkeypatch, engine):
    state = replace(
        _make_state(channels=["A", "Input 3", "INPUT-3"]),
        secondary=_make_state(channels=["B", "A"]),
    )
    controller = _FakeEngine(state)
    plugin = _make_plugin(controller, monkeypatch)
    plugin.instance_name = "temp"
    plugin.sensor_channels = ["A", "Input 3", "INPUT-3", ChannelRef("secondary", "A")]
    plugin.control_loops = [1, LoopRef("secondary", 1)]
    engine.add_plugin("temperature_monitor", plugin)
    engine.update_step_plugin_catalog([plugin])

    assert engine.evaluate_expression("temp.temperature_secondary_a - temp.temperature_a") == 10.0
    assert plugin.setpoint_secondary_1 == 296.0
    first = engine.values_catalog["temp:Temperature Input 3"].expression
    second = engine.values_catalog["temp:Temperature INPUT-3"].expression
    assert engine.evaluate_expression(first) == 310.0
    assert engine.evaluate_expression(second) == 320.0

    controller._state = replace(state, secondary=None)
    assert math.isnan(plugin.temperature_secondary_a)
    assert plugin.temperature_a == 300.0


def test_reported_values_honours_flags(monkeypatch, qapp):
    state = _make_state(channels=["A"], loops=[1])
    engine = _FakeEngine(state)
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = ["A"]
    plugin.control_loops = [1]
    plugin.report_setpoints = False
    plugin.report_heater = False
    var = plugin.instance_name

    vals = plugin.reported_values()
    assert f"{var}:Setpoint loop 1" not in vals
    assert f"{var}:Heater loop 1" not in vals
    assert f"{var}:Temperature A" in vals
    assert not hasattr(plugin, "setpoint_1")


# ---------------------------------------------------------------------------
# JSON serialisation round-trip
# ---------------------------------------------------------------------------


def test_json_round_trip(monkeypatch, qapp):
    engine = _FakeEngine()
    plugin = _make_plugin(engine, monkeypatch)
    plugin.control_loops = [1, 2]
    plugin.sensor_channels = ["A", "B"]
    plugin.report_setpoints = True
    plugin.report_temperatures = True
    plugin.report_heater = False
    plugin.report_rate = True
    plugin.report_stability = False
    data = plugin.to_json()
    assert data["report_heater"] is False
    assert data["report_stability"] is False
    assert data["control_loops"] == [1, 2]
    assert data["sensor_channels"] == ["A", "B"]

    restored = BasePlugin.from_json(data)
    assert isinstance(restored, TemperatureMonitorPlugin)
    assert restored.control_loops == [1, 2]
    assert restored.sensor_channels == ["A", "B"]
    assert restored.report_heater is False
    assert restored.report_stability is False
    assert restored.report_setpoints is True


def test_json_round_trip_sensor_channels_none(monkeypatch, qapp):
    engine = _FakeEngine()
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sensor_channels = None

    data = plugin.to_json()
    assert data["sensor_channels"] is None

    restored = BasePlugin.from_json(data)
    assert isinstance(restored, TemperatureMonitorPlugin)
    assert restored.sensor_channels is None


def test_json_restore_ignores_invalid_control_loops(monkeypatch, qapp):
    engine = _FakeEngine()
    plugin = _make_plugin(engine, monkeypatch)
    data = plugin.to_json()
    data["control_loops"] = [2, "3", None, "x", -1, 2]
    restored = BasePlugin.from_json(data)
    assert isinstance(restored, TemperatureMonitorPlugin)
    assert restored.control_loops == [2, 3]


def test_json_restore_sensor_channels_stringifies_and_deduplicates(monkeypatch, qapp):
    engine = _FakeEngine()
    plugin = _make_plugin(engine, monkeypatch)
    data = plugin.to_json()
    data["sensor_channels"] = [" A ", 2, "A", None, 2]
    restored = BasePlugin.from_json(data)
    assert isinstance(restored, TemperatureMonitorPlugin)
    assert restored.sensor_channels == ["A", "2"]


# ---------------------------------------------------------------------------
# Config widget
# ---------------------------------------------------------------------------


def test_config_widget_created(monkeypatch, qapp):
    engine = _FakeEngine()
    plugin = _make_plugin(engine, monkeypatch)
    w = plugin.config_widget()
    assert w is not None


def test_config_tabs_has_general_tab(monkeypatch, qapp):
    engine = _FakeEngine()
    plugin = _make_plugin(engine, monkeypatch)
    tabs = plugin.config_tabs()
    tab_titles = [title for title, _ in tabs]
    assert tab_titles[0] == "General"
    assert tab_titles[1] == "Settings"
    assert "General" in tab_titles
    assert "Settings" in tab_titles


def test_widget_rebuilds_catalogs_on_output_settings_change(monkeypatch, qapp):
    engine = _FakeEngine()
    plugin = _make_plugin(engine, monkeypatch)
    plugin.sequence_engine = _FakeSequenceEngine()
    widget = plugin.config_widget()

    widget._loops_edit.setText("1, 2")  # noqa: SLF001
    widget._on_loops_changed()  # noqa: SLF001
    widget._channels_edit.setText("A, B")  # noqa: SLF001
    widget._on_channels_changed()  # noqa: SLF001
    widget._on_setpoints_toggled(False)  # noqa: SLF001
    widget._on_temperatures_toggled(False)  # noqa: SLF001
    widget._on_heater_toggled(False)  # noqa: SLF001
    widget._on_rate_toggled(False)  # noqa: SLF001
    widget._on_stability_toggled(False)  # noqa: SLF001

    assert plugin.sequence_engine.rebuild_calls == 7


if __name__ == "__main__":

    raise SystemExit(pytest.main([__file__, "--pdb"]))
