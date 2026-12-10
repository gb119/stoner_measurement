"""Tests for engine-backed temperature and magnet state plugins."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

from stoner_measurement.instruments.magnet_controller import MagnetState
from stoner_measurement.instruments.motor_controller import MotorMoveDirection
from stoner_measurement.instruments.temperature_controller import SensorStatus
from stoner_measurement.magnet_control.types import (
    MagnetEngineState,
    MagnetEngineStatus,
    MagnetReading,
)
from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.monitor import MotorAngleMonitorPlugin
from stoner_measurement.plugins.state import (
    _magnet_controller_plugin as magnet_module,
)
from stoner_measurement.plugins.state import (
    _motor_controller_plugin as motor_module,
)
from stoner_measurement.plugins.state import (
    _temperature_controller_plugin as temperature_module,
)
from stoner_measurement.plugins.state_scan import (
    MagnetControllerScanPlugin,
    MotorControllerScanPlugin,
    TemperatureControllerScanPlugin,
)
from stoner_measurement.plugins.state_sweep import (
    MagnetControllerSweepPlugin,
    MotorControllerSweepPlugin,
    TemperatureControllerSweepPlugin,
)
from stoner_measurement.temperature_control.types import (
    EngineStatus,
    TemperatureChannelReading,
    TemperatureEngineState,
)


class _FakeDriverManager:
    def __init__(self, names):
        self._names = names

    def discover(self) -> None:
        pass

    def drivers_by_type(self, _instrument_type):
        return {name: object for name in self._names}


def _manager_factory(*names):
    return lambda: _FakeDriverManager(names)


class _FakeMagnetEngine:
    def __init__(self) -> None:
        self.connected_driver = None
        self.connected_driver_name = None
        self.connected_transport_name = None
        self.connected_address = None
        self.preferred_driver_name = "PersistedMagnetDriver"
        self.preferred_transport_name = "Serial"
        self.preferred_address = "port=COM7;baud=9600"
        self.connect_calls: list[tuple[str, str, str]] = []
        self.ramp_rate_calls: list[float] = []
        self.ramp_to_field_calls: list[float] = []
        self.read_calls = 0
        self.disconnect_calls = 0
        self.state_cache_age_seconds = 0.0
        self.polling_rate_hz = 1.0
        self._limits = SimpleNamespace(max_field=2.5)
        self._state = MagnetEngineState(
            reading=MagnetReading(
                timestamp=datetime.now(tz=UTC),
                field=0.75,
                current=12.0,
                voltage=0.4,
                heater_on=True,
                state=MagnetState.RAMPING,
                at_target=True,
            ),
            target_field=1.0,
            ramp_rate_field=0.2,
            at_target=True,
            engine_status=MagnetEngineStatus.POLLING,
        )

    def connect_driver(self, driver_name: str, transport_name: str, address: str) -> None:
        self.connect_calls.append((driver_name, transport_name, address))
        self.connected_driver_name = driver_name
        self.connected_transport_name = transport_name
        self.connected_address = address
        self.connected_driver = type(driver_name, (), {})()

    def connect_preferred_driver(self) -> None:
        self.connect_driver(
            self.preferred_driver_name,
            self.preferred_transport_name,
            self.preferred_address,
        )

    def read_controller_state(self):
        self.read_calls += 1
        return self._state

    def get_engine_state(self):
        return self._state

    def set_ramp_rate_field(self, value: float) -> None:
        self.ramp_rate_calls.append(float(value))

    def ramp_to_field(self, value: float, *, require_heater_on: bool) -> None:
        assert require_heater_on
        self.ramp_to_field_calls.append(float(value))

    def get_limits(self):
        return self._limits

    def disconnect_instrument(self) -> None:
        self.disconnect_calls += 1


class _FakeTemperatureDriver:
    def __init__(self) -> None:
        self._caps = SimpleNamespace(
            min_temperature=1.5,
            max_temperature=400.0,
            input_channels=("A", "B"),
        )

    def get_capabilities(self):
        return self._caps


class _FakeTemperatureEngine:
    def __init__(self) -> None:
        self._driver = _FakeTemperatureDriver()
        self.connected_driver = self._driver
        self.preferred_driver_name = "PersistedTemperatureDriver"
        self.preferred_transport_name = "Ethernet"
        self.preferred_address = "temp-host:7020"
        self.connect_calls: list[tuple[str, str, str]] = []
        self.ramp_calls: list[tuple[int, float, bool]] = []
        self.setpoint_calls: list[tuple[int, float]] = []
        self.loop_settings_calls: list[int] = []
        self.read_calls = 0
        self.disconnect_calls = 0
        self.state_cache_age_seconds = 0.0
        self.polling_rate_hz = 1.0
        self._state = TemperatureEngineState(
            readings={
                "A": TemperatureChannelReading(
                    channel="A",
                    value=5.0,
                    timestamp=datetime.now(tz=UTC),
                    status=SensorStatus.OK,
                ),
                "B": TemperatureChannelReading(
                    channel="B",
                    value=7.5,
                    timestamp=datetime.now(tz=UTC),
                    status=SensorStatus.OK,
                ),
            },
            setpoints={2: 10.0},
            input_channels={2: "B"},
            at_setpoint={2: True},
            stable={2: True},
            engine_status=EngineStatus.POLLING,
        )

    def read_controller_state(self):
        self.read_calls += 1
        return self._state

    def get_engine_state(self):
        return self._state

    def disconnect_instrument(self) -> None:
        self.disconnect_calls += 1

    def connect_preferred_driver(self) -> None:
        self.connect_calls.append(
            (
                self.preferred_driver_name,
                self.preferred_transport_name,
                self.preferred_address,
            )
        )
        self.connected_driver = self._driver

    def set_ramp(self, loop: int, rate: float, enabled: bool) -> None:
        self.ramp_calls.append((int(loop), float(rate), bool(enabled)))

    def set_setpoint(self, loop: int, value: float) -> None:
        self.setpoint_calls.append((int(loop), float(value)))

    def get_loop_settings(self, loop: int):
        self.loop_settings_calls.append(int(loop))
        return SimpleNamespace(input_channel="B")


class _FakeMotorEngine:
    def __init__(self) -> None:
        self.connected_driver = object()
        self.connected_driver_name = "SimulatedMotorController"
        self.connected_transport_name = "Null (test)"
        self.connected_address = ""
        self.preferred_driver_name = "PersistedMotorDriver"
        self.preferred_transport_name = "GPIB"
        self.preferred_address = "GPIB0::5::INSTR"
        self.connect_calls: list[tuple[str, str, str]] = []
        self.velocity_calls: list[float] = []
        self.acceleration_calls: list[float] = []
        self.move_calls: list[tuple[float, MotorMoveDirection]] = []
        self.read_calls = 0
        self.disconnect_calls = 0
        self.state_cache_age_seconds = 0.0
        self.polling_rate_hz = 1.0
        self._state = SimpleNamespace(
            reading=SimpleNamespace(
                angle=12.5,
                target_angle=15.0,
                moving=True,
                angular_rate=2.5,
                move_direction="shortest",
            ),
            target_angle=15.0,
            velocity=5.0,
            acceleration=10.0,
            at_target=True,
            stable=False,
            move_direction="shortest",
        )

    def connect_driver(self, driver_name: str, transport_name: str, address: str) -> None:
        self.connect_calls.append((driver_name, transport_name, address))

    def connect_preferred_driver(self) -> None:
        self.connect_calls.append(
            (
                self.preferred_driver_name,
                self.preferred_transport_name,
                self.preferred_address,
            )
        )
        self.connected_driver = object()

    def read_controller_state(self):
        self.read_calls += 1
        return self._state

    def get_engine_state(self):
        return self._state

    def disconnect_instrument(self) -> None:
        self.disconnect_calls += 1

    def set_velocity(self, value: float) -> None:
        self.velocity_calls.append(float(value))

    def set_acceleration(self, value: float) -> None:
        self.acceleration_calls.append(float(value))

    def move_to_angle(self, value: float, *, direction: MotorMoveDirection) -> None:
        self.move_calls.append((float(value), direction))


def test_magnet_controller_scan_plugin_uses_engine(monkeypatch, qapp):
    engine = _FakeMagnetEngine()
    engine.connected_driver = object()
    monkeypatch.setattr(
        magnet_module,
        "MagnetControllerEngine",
        type("FakeMagnetControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MagnetControllerScanPlugin()
    plugin.report_outputs = ["current", "voltage"]
    plugin.connect()
    plugin.configure()
    plugin.set_state(1.25)

    assert engine.connect_calls == []
    assert engine.ramp_rate_calls == []
    assert engine.ramp_to_field_calls == [1.25]
    assert plugin.get_state() == 0.75
    assert plugin.is_at_target() is True
    assert engine.read_calls >= 1
    assert plugin.limits == (float("-inf"), 2.5)
    assert plugin.reported_values() == {
        "magnet_controller:Setpoint": "magnet_controller.value",
        "magnet_controller:Index": "magnet_controller.index",
        "magnet_controller:Current": "magnet_controller.current",
        "magnet_controller:Voltage": "magnet_controller.voltage",
    }


def test_magnet_controller_is_at_target_ignores_stale_reading_flag(monkeypatch, qapp):
    engine = _FakeMagnetEngine()
    engine.connected_driver = object()
    engine.state_cache_age_seconds = 6.0
    engine._state = MagnetEngineState(
        reading=MagnetReading(
            timestamp=datetime.now(tz=UTC),
            field=0.75,
            current=12.0,
            voltage=0.4,
            heater_on=True,
            state=MagnetState.RAMPING,
            at_target=True,
        ),
        target_field=1.25,
        at_target=False,
        engine_status=MagnetEngineStatus.POLLING,
    )
    monkeypatch.setattr(
        magnet_module,
        "MagnetControllerEngine",
        type("FakeMagnetControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MagnetControllerScanPlugin()

    assert plugin.is_at_target() is False
    assert engine.read_calls == 1


def test_magnet_controller_scan_plugin_does_not_apply_plugin_ramp_rate(monkeypatch, qapp):
    engine = _FakeMagnetEngine()
    engine.connected_driver = object()
    monkeypatch.setattr(
        magnet_module,
        "MagnetControllerEngine",
        type("FakeMagnetControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MagnetControllerScanPlugin()
    plugin.ramp_rate = 12.0

    plugin.configure()
    plugin.set_rate(0.5)
    plugin.set_state(1.5)

    assert engine.ramp_rate_calls == []
    assert engine.ramp_to_field_calls == [1.5]


def test_magnet_controller_sweep_plugin_serialises(monkeypatch, qapp):
    engine = _FakeMagnetEngine()
    engine.connected_driver = object()
    monkeypatch.setattr(
        magnet_module,
        "MagnetControllerEngine",
        type("FakeMagnetControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MagnetControllerSweepPlugin()
    plugin.ramp_rate = 0.33
    plugin.report_outputs = None
    plugin.set_target(1.1)
    plugin.set_rate(0.5)

    restored = BasePlugin.from_json(plugin.to_json())

    assert engine.ramp_to_field_calls == [1.1]
    assert engine.ramp_rate_calls[-1] == 0.5
    assert isinstance(restored, MagnetControllerSweepPlugin)
    assert restored.ramp_rate == 0.5
    assert restored.report_outputs is None
    assert (
        restored.reported_values()["magnet_controller:Control Value"]
        == "magnet_controller.readback"
    )


def test_temperature_controller_scan_plugin_uses_loop_and_selected_sensors(monkeypatch, qapp):
    engine = _FakeTemperatureEngine()
    monkeypatch.setattr(
        temperature_module,
        "TemperatureControllerEngine",
        type("FakeTemperatureControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = TemperatureControllerScanPlugin()
    plugin.control_loop = 2
    plugin.sensor_channels = ["A"]
    plugin.connect()
    plugin.configure()
    plugin.set_state(20.0)

    assert engine.connect_calls == []
    assert engine.ramp_calls[-1] == (2, plugin.ramp_rate, True)
    assert engine.setpoint_calls[-1] == (2, 20.0)
    assert plugin.get_state() == 7.5
    assert plugin.is_at_target() is True
    assert engine.read_calls >= 1
    assert plugin.limits == (1.5, 400.0)
    assert plugin.reported_values() == {
        "temperature_controller:Setpoint": "temperature_controller.value",
        "temperature_controller:Index": "temperature_controller.index",
        "temperature_controller:Loop Setpoint": "temperature_controller.control_setpoint",
        "temperature_controller:Timed Out": "temperature_controller.timed_out",
        "temperature_controller:Sensor A": "temperature_controller.sensor_value('A')",
    }


def test_temperature_controller_is_at_target_refreshes_stale_cache(monkeypatch, qapp):
    engine = _FakeTemperatureEngine()
    engine.state_cache_age_seconds = 6.0
    monkeypatch.setattr(
        temperature_module,
        "TemperatureControllerEngine",
        type("FakeTemperatureControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = TemperatureControllerScanPlugin()
    plugin.control_loop = 2

    assert plugin.is_at_target() is True
    assert engine.read_calls == 1


def test_motor_controller_is_at_target_refreshes_stale_cache(monkeypatch, qapp):
    engine = _FakeMotorEngine()
    engine.state_cache_age_seconds = 6.0
    monkeypatch.setattr(
        motor_module,
        "MotorControllerEngine",
        type("FakeMotorControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MotorControllerScanPlugin()

    assert plugin.is_at_target() is True
    assert engine.read_calls == 1


def test_temperature_controller_scan_waits_for_engine_stability(monkeypatch, qapp):
    engine = _FakeTemperatureEngine()
    engine._state = replace(engine._state, at_setpoint={2: True}, stable={2: False})
    monkeypatch.setattr(
        temperature_module,
        "TemperatureControllerEngine",
        type("FakeTemperatureControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = TemperatureControllerScanPlugin()
    plugin.control_loop = 2

    assert plugin.is_at_target() is False


def test_motor_controller_is_at_target_uses_fresh_cache(monkeypatch, qapp):
    engine = _FakeMotorEngine()
    monkeypatch.setattr(
        motor_module,
        "MotorControllerEngine",
        type("FakeMotorControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    assert MotorControllerScanPlugin().is_at_target() is True
    assert engine.read_calls == 0


def test_motor_controller_scan_plugin_uses_direction_and_fixed_velocity(monkeypatch, qapp):
    engine = _FakeMotorEngine()
    monkeypatch.setattr(
        motor_module,
        "MotorControllerEngine",
        type("FakeMotorControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MotorControllerScanPlugin()
    plugin.velocity = 7.5
    plugin.acceleration = 12.0
    plugin.direction = MotorMoveDirection.COUNTERCLOCKWISE

    plugin.configure()
    plugin.set_state(33.0)

    assert engine.velocity_calls == [7.5, 7.5]
    assert engine.acceleration_calls == [12.0, 12.0]
    assert engine.move_calls == [(33.0, MotorMoveDirection.COUNTERCLOCKWISE)]


def test_motor_controller_sweep_plugin_uses_rate_instead_of_fixed_velocity(monkeypatch, qapp):
    engine = _FakeMotorEngine()
    monkeypatch.setattr(
        motor_module,
        "MotorControllerEngine",
        type("FakeMotorControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MotorControllerSweepPlugin()
    plugin.velocity = 9.0
    plugin.acceleration = 14.0
    plugin.direction = MotorMoveDirection.CLOCKWISE

    plugin.configure()
    plugin.set_rate(0.5)
    plugin.set_target(22.0)

    assert engine.velocity_calls == [0.5]
    assert engine.acceleration_calls == [14.0, 14.0]
    assert engine.move_calls == [(22.0, MotorMoveDirection.CLOCKWISE)]


def test_motor_controller_sweep_settings_hide_fixed_velocity_control(qapp):
    plugin = MotorControllerSweepPlugin()

    widget = plugin._plugin_config_tabs()  # noqa: SLF001

    assert widget._direction_combo.currentData() is MotorMoveDirection.SHORTEST  # noqa: SLF001
    assert not hasattr(widget, "_velocity_spin")  # noqa: SLF001


def test_temperature_controller_sweep_plugin_round_trips(monkeypatch, qapp):
    engine = _FakeTemperatureEngine()
    monkeypatch.setattr(
        temperature_module,
        "TemperatureControllerEngine",
        type("FakeTemperatureControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = TemperatureControllerSweepPlugin()
    plugin.control_loop = 2
    plugin.ramp_rate = 3.0
    plugin.sensor_channels = None

    restored = BasePlugin.from_json(plugin.to_json())

    assert isinstance(restored, TemperatureControllerSweepPlugin)
    assert restored.control_loop == 2
    assert restored.ramp_rate == 3.0
    assert restored.sensor_channels is None
    assert restored.reported_values() == {
        "temperature_controller:Control Value": "temperature_controller.readback",
        "temperature_controller:Index": "temperature_controller.index",
        "temperature_controller:Segment": "temperature_controller.segment",
        "temperature_controller:Loop Setpoint": "temperature_controller.control_setpoint",
        "temperature_controller:Sensor A": "temperature_controller.sensor_value('A')",
        "temperature_controller:Sensor B": "temperature_controller.sensor_value('B')",
    }


def test_magnet_controller_plugin_connects_with_persisted_engine_settings(monkeypatch, qapp):
    engine = _FakeMagnetEngine()
    engine.connected_driver = None
    monkeypatch.setattr(
        magnet_module,
        "MagnetControllerEngine",
        type("FakeMagnetControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MagnetControllerScanPlugin()
    plugin.connect()

    assert engine.connect_calls == [("PersistedMagnetDriver", "Serial", "port=COM7;baud=9600")]
    assert engine.connected_driver is not None


def test_temperature_controller_plugin_connects_with_persisted_engine_settings(monkeypatch, qapp):
    engine = _FakeTemperatureEngine()
    engine.connected_driver = None
    monkeypatch.setattr(
        temperature_module,
        "TemperatureControllerEngine",
        type("FakeTemperatureControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = TemperatureControllerScanPlugin()
    plugin.connect()

    assert engine.connect_calls == [("PersistedTemperatureDriver", "Ethernet", "temp-host:7020")]
    assert engine.connected_driver is not None


def test_motor_controller_plugin_connects_with_persisted_engine_settings(monkeypatch, qapp):
    engine = _FakeMotorEngine()
    engine.connected_driver = None
    monkeypatch.setattr(
        motor_module,
        "MotorControllerEngine",
        type("FakeMotorControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MotorControllerScanPlugin()
    plugin.connect()

    assert engine.connect_calls == [("PersistedMotorDriver", "GPIB", "GPIB0::5::INSTR")]
    assert engine.connected_driver is not None


def test_engine_backed_scan_and_sweep_disconnect_leave_shared_hardware_connected(monkeypatch, qapp):
    plugin_groups = (
        (
            magnet_module,
            "MagnetControllerEngine",
            _FakeMagnetEngine(),
            (MagnetControllerScanPlugin, MagnetControllerSweepPlugin),
        ),
        (
            temperature_module,
            "TemperatureControllerEngine",
            _FakeTemperatureEngine(),
            (TemperatureControllerScanPlugin, TemperatureControllerSweepPlugin),
        ),
        (
            motor_module,
            "MotorControllerEngine",
            _FakeMotorEngine(),
            (MotorControllerScanPlugin, MotorControllerSweepPlugin),
        ),
    )

    for module, engine_class_name, engine, plugin_classes in plugin_groups:
        engine.connected_driver = object()
        monkeypatch.setattr(
            module,
            engine_class_name,
            type(f"Fake{engine_class_name}", (), {"instance": staticmethod(lambda engine=engine: engine)}),
        )
        for plugin_class in plugin_classes:
            plugin_class().disconnect()

        assert engine.disconnect_calls == 0
        assert engine.connected_driver is not None


def test_temperature_controller_plugin_surfaces_persisted_connection_failure(monkeypatch, qapp):
    engine = _FakeTemperatureEngine()
    engine.connected_driver = None

    def _raise_connect_failure() -> None:
        raise ConnectionError("controller not responding")

    engine.connect_preferred_driver = _raise_connect_failure
    monkeypatch.setattr(
        temperature_module,
        "TemperatureControllerEngine",
        type("FakeTemperatureControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = TemperatureControllerScanPlugin()

    import pytest

    with pytest.raises(ConnectionError, match="controller not responding"):
        plugin.connect()


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "--pdb"]))


def test_magnet_controller_sweep_advances_targets_from_multisegment_generator(monkeypatch, engine):
    from stoner_measurement.sweep import MultiSegmentRampSweepGenerator

    magnet = _FakeMagnetEngine()
    magnet.connected_driver = object()
    monkeypatch.setattr(
        magnet_module,
        "MagnetControllerEngine",
        type("FakeMagnetControllerEngine", (), {"instance": staticmethod(lambda: magnet)}),
    )

    plugin = MagnetControllerSweepPlugin()
    plugin.ramp_rate = 0.5
    plugin.sweep_generator = MultiSegmentRampSweepGenerator(
        start=0.0,
        start_rate="approach_rate / 2",
        segments=[(1.0, 0.2, True), (2.0, 0.3, True)],
        poll_seconds=0.0,
        state_sweep=plugin,
        parent=plugin,
    )
    engine.add_plugin("magnet_sweep", plugin)
    plugin.engine_namespace["approach_rate"] = 0.25
    start_checks = []

    def at_target():
        if magnet.ramp_to_field_calls == [0.0]:
            start_checks.append(magnet.ramp_rate_calls[:])
            return len(start_checks) == 2
        return True

    monkeypatch.setattr(plugin, "is_at_target", at_target)
    plugin.connect()
    plugin.configure()
    plugin._begin_sweep()

    assert next(plugin) is True
    assert start_checks == [[0.125], [0.125]]
    assert magnet.ramp_to_field_calls == [0.0, 1.0]
    assert magnet.ramp_rate_calls == [0.125, 0.2]
    assert next(plugin) is True
    assert magnet.ramp_to_field_calls[-1] == 2.0
    assert magnet.ramp_rate_calls[-1] == 0.3
    assert next(plugin) is False
    assert plugin.ramp_rate == 0.5

    plugin.sweep_generator.start_rate = None
    plugin._begin_sweep()
    assert next(plugin) is True
    assert magnet.ramp_to_field_calls[-2:] == [0.0, 1.0]
    assert magnet.ramp_rate_calls[-2:] == [0.5, 0.2]


def test_magnet_sweep_limits_allow_small_measured_overshoot(monkeypatch, qapp):
    engine = _FakeMagnetEngine()
    engine._limits = SimpleNamespace(max_field=3.0)
    monkeypatch.setattr(
        magnet_module,
        "MagnetControllerEngine",
        type("FakeMagnetControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MagnetControllerSweepPlugin()

    lower, upper = plugin.limits
    assert math.isclose(lower, -3.03)
    assert math.isclose(upper, 3.03)
    assert plugin.limits[0] <= -3.004 <= plugin.limits[1]
    assert plugin.limits[0] <= 3.004 <= plugin.limits[1]


def test_temperature_controller_sweep_advances_targets_from_multisegment_generator(monkeypatch, qapp):
    from stoner_measurement.sweep import MultiSegmentRampSweepGenerator

    engine = _FakeTemperatureEngine()
    monkeypatch.setattr(
        temperature_module,
        "TemperatureControllerEngine",
        type("FakeTemperatureControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = TemperatureControllerSweepPlugin()
    plugin.control_loop = 2
    plugin.sweep_generator = MultiSegmentRampSweepGenerator(
        start=0.0,
        segments=[(10.0, 2.0, True), (20.0, 3.0, True)],
        poll_seconds=0.0,
        state_sweep=plugin,
        parent=plugin,
    )
    plugin.connect()
    plugin.configure()
    plugin._begin_sweep()

    assert next(plugin) is True
    assert engine.setpoint_calls[-1] == (2, 10.0)
    assert engine.ramp_calls[-1] == (2, 2.0, True)


def test_magnet_controller_sweep_defaults_to_per_minute_rate_timing(monkeypatch, qapp):
    monkeypatch.setattr(
        magnet_module,
        "MagnetControllerEngine",
        type("FakeMagnetControllerEngine", (), {"instance": staticmethod(_FakeMagnetEngine)}),
    )
    plugin = MagnetControllerSweepPlugin()
    assert plugin.sweep_rate_time_scale_seconds == 60.0
    assert plugin.sweep_timeout_factor == 2.0


def test_temperature_controller_sweep_defaults_to_generous_timeout_and_per_minute_timing(monkeypatch, qapp):
    monkeypatch.setattr(
        temperature_module,
        "TemperatureControllerEngine",
        type("FakeTemperatureControllerEngine", (), {"instance": staticmethod(_FakeTemperatureEngine)}),
    )
    plugin = TemperatureControllerSweepPlugin()
    assert plugin.sweep_rate_time_scale_seconds == 60.0
    assert plugin.sweep_timeout_factor == 4.0


def test_motor_controller_sweep_defaults_to_per_second_rate_timing(qapp):
    plugin = MotorControllerSweepPlugin()
    assert plugin.sweep_rate_time_scale_seconds == 1.0
    assert plugin.sweep_timeout_factor == 2.0


def test_motor_angle_monitor_plugin_reports_engine_values(monkeypatch, qapp):
    engine = _FakeMotorEngine()
    from stoner_measurement.plugins.monitor import motor_controller as motor_monitor_module

    monkeypatch.setattr(
        motor_monitor_module,
        "MotorControllerEngine",
        type("FakeMotorControllerEngine", (), {"instance": staticmethod(lambda: engine)}),
    )

    plugin = MotorAngleMonitorPlugin()
    plugin.connect()
    values = plugin.read(force_poll=True)

    assert engine.read_calls >= 1
    assert values == {
        "angle": 12.5,
        "target_angle": 15.0,
        "moving": 1.0,
        "angular_rate": 2.5,
        "at_target": 1.0,
        "stable": 0.0,
    }
    assert plugin.reported_values()["motor_angle_monitor:Angle"] == "motor_angle_monitor.angle"
