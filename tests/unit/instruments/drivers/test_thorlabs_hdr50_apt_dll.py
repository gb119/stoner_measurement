"""Tests for the HDR50 direct APT.dll backend."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from stoner_measurement.instruments.motor_controller import MotorMoveDirection
from stoner_measurement.instruments.thorlabs.hdr50 import ThorlabsHDR50, _AptDllMotor


def _value(value):
    return value.value if hasattr(value, "value") else value


@dataclass
class _FakeAptDll:
    position: float = 0.0
    min_velocity: float = 0.0
    acceleration: float = 5.0
    max_velocity: float = 10.0
    status_bits: int = 0
    home_direction: int = 1
    home_limit_switch: int = 1
    home_velocity: float = 3.0
    home_zero_offset: float = 0.0
    ignore_velocity_writes: int = 0
    ignore_move_commands: int = 0
    calls: list[tuple] = field(default_factory=list)
    controllers: dict[int, list[int]] = field(default_factory=dict)

    def APTInit(self) -> int:
        self.calls.append(("APTInit",))
        return 0

    def APTCleanUp(self) -> int:
        self.calls.append(("APTCleanUp",))
        return 0

    def InitHWDevice(self, serial) -> int:
        self.calls.append(("InitHWDevice", _value(serial)))
        return 0

    def GetNumHWUnitsEx(self, hardware_type, count) -> int:
        count._obj.value = len(self.controllers.get(_value(hardware_type), []))
        return 0

    def GetHWSerialNumEx(self, hardware_type, index, serial) -> int:
        serial._obj.value = self.controllers[_value(hardware_type)][_value(index)]
        return 0

    def GetHWInfo(self, serial, model, model_len, software, software_len, notes, notes_len) -> int:
        model.value = b"BSC201"
        software.value = b"APT 3.21"
        notes.value = b"Benchtop stepper"
        return 0

    def MOT_GetPosition(self, serial, position) -> int:
        self.calls.append(("MOT_GetPosition", _value(serial)))
        position._obj.value = self.position
        return 0

    def MOT_GetVelParams(self, serial, minimum, acceleration, maximum) -> int:
        minimum._obj.value = self.min_velocity
        acceleration._obj.value = self.acceleration
        maximum._obj.value = self.max_velocity
        return 0

    def MOT_SetVelParams(self, serial, minimum, acceleration, maximum) -> int:
        self.calls.append(
            ("MOT_SetVelParams", _value(serial), _value(minimum), _value(acceleration), _value(maximum))
        )
        if self.ignore_velocity_writes:
            self.ignore_velocity_writes -= 1
            return 0
        self.min_velocity = _value(minimum)
        self.acceleration = _value(acceleration)
        self.max_velocity = _value(maximum)
        return 0

    def MOT_MoveAbsoluteEx(self, serial, target, wait) -> int:
        self.calls.append(("MOT_MoveAbsoluteEx", _value(serial), _value(target), _value(wait)))
        if self.ignore_move_commands:
            self.ignore_move_commands -= 1
            return 0
        self.status_bits = 0x10
        return 0

    def MOT_MoveRelativeEx(self, serial, distance, wait) -> int:
        self.calls.append(("MOT_MoveRelativeEx", _value(serial), _value(distance), _value(wait)))
        self.status_bits = 0x10
        return 0

    def MOT_MoveHome(self, serial, wait) -> int:
        self.calls.append(("MOT_MoveHome", _value(serial), _value(wait)))
        return 0

    def MOT_GetHomeParams(self, serial, direction, limit_switch, velocity, zero_offset) -> int:
        direction._obj.value = self.home_direction
        limit_switch._obj.value = self.home_limit_switch
        velocity._obj.value = self.home_velocity
        zero_offset._obj.value = self.home_zero_offset
        return 0

    def MOT_SetHomeParams(self, serial, direction, limit_switch, velocity, zero_offset) -> int:
        self.calls.append(
            (
                "MOT_SetHomeParams",
                _value(serial),
                _value(direction),
                _value(limit_switch),
                _value(velocity),
                _value(zero_offset),
            )
        )
        self.home_direction = _value(direction)
        self.home_limit_switch = _value(limit_switch)
        self.home_velocity = _value(velocity)
        self.home_zero_offset = _value(zero_offset)
        return 0

    def MOT_GetStatusBits(self, serial, status) -> int:
        status._obj.value = self.status_bits
        return 0


def test_dll_connection_initialises_device_and_cleans_up():
    dll = _FakeAptDll()
    motor = _AptDllMotor("70001234", dll=dll, settle_time=0.0)

    assert dll.calls[:2] == [("APTInit",), ("InitHWDevice", 70001234)]

    motor.close()
    assert dll.calls[-1] == ("APTCleanUp",)


def test_dll_discovery_enumerates_controller_serials_and_details():
    dll = _FakeAptDll(controllers={11: [70001234], 12: [70005678]})

    controllers = _AptDllMotor.discover(dll=dll)

    assert [item.serial_number for item in controllers] == ["70001234", "70005678"]
    assert controllers[0].model == "BSC201"
    assert controllers[0].software_version == "APT 3.21"
    assert controllers[0].hardware_notes == "Benchtop stepper"
    assert dll.calls[0] == ("APTInit",)
    assert dll.calls[-1] == ("APTCleanUp",)


def test_velocity_write_is_read_back_and_retried():
    dll = _FakeAptDll(ignore_velocity_writes=1)
    motor = _AptDllMotor("70001234", dll=dll, settle_time=0.0)
    try:
        motor.setup_velocity(max_velocity=25.0)
        writes = [call for call in dll.calls if call[0] == "MOT_SetVelParams"]
        assert len(writes) == 2
        assert dll.max_velocity == pytest.approx(25.0)
        assert dll.acceleration == pytest.approx(5.0)
    finally:
        motor.close()


@pytest.mark.parametrize(
    ("setter", "readback_field"),
    [("set_velocity", "max_velocity"), ("set_acceleration", "acceleration")],
)
@pytest.mark.parametrize("readback", [9.991, 10.009])
def test_motion_settings_accept_readback_within_tolerance(setter, readback_field, readback):
    dll = _FakeAptDll(ignore_velocity_writes=10, **{readback_field: readback})
    driver = ThorlabsHDR50(
        "70001234", motor_factory=lambda serial: _AptDllMotor(serial, dll=dll, settle_time=0.0)
    )
    driver.connect()
    try:
        getattr(driver, setter)(10.0)
        driver.move_to_angle(45.0)

        writes = [call for call in dll.calls if call[0] == "MOT_SetVelParams"]
        assert len(writes) == 1
        assert driver.is_moving()
    finally:
        driver.disconnect()


@pytest.mark.parametrize("readback_field", ["acceleration", "max_velocity"])
def test_motion_settings_reject_readback_outside_tolerance(readback_field):
    readbacks = {"acceleration": 10.0, "max_velocity": 10.0, readback_field: 10.01005}
    dll = _FakeAptDll(ignore_velocity_writes=10, **readbacks)
    motor = _AptDllMotor("70001234", dll=dll, settle_time=0.0)
    try:
        with pytest.raises(RuntimeError, match="did not apply the requested velocity parameters"):
            motor.setup_velocity(acceleration=10.0, max_velocity=10.0)
    finally:
        motor.close()


def test_home_applies_direction_without_overwriting_other_home_parameters():
    dll = _FakeAptDll()
    motor = _AptDllMotor("70001234", dll=dll, settle_time=0.0)
    try:
        motor.home(MotorMoveDirection.COUNTERCLOCKWISE)

        assert dll.home_direction == 2
        assert dll.home_limit_switch == 1
        assert dll.home_velocity == pytest.approx(3.0)
        assert dll.calls[-2][0] == "MOT_SetHomeParams"
        assert dll.calls[-1] == ("MOT_MoveHome", 70001234, 0)
    finally:
        motor.close()


def test_move_is_reissued_when_controller_does_not_start():
    dll = _FakeAptDll(ignore_move_commands=1)
    motor = _AptDllMotor("70001234", dll=dll, settle_time=0.0)
    try:
        motor.move_to(45.0)
        moves = [call for call in dll.calls if call[0] == "MOT_MoveAbsoluteEx"]
        assert len(moves) == 2
        assert moves[-1][2] == pytest.approx(45.0)
        assert motor.is_moving() is True
    finally:
        motor.close()


def test_move_failure_is_reported_after_bounded_retries():
    dll = _FakeAptDll(ignore_move_commands=10)
    motor = _AptDllMotor("70001234", dll=dll, settle_time=0.0)
    try:
        with pytest.raises(RuntimeError, match="did not start"):
            motor.move_to(45.0)
    finally:
        motor.close()


def test_relative_move_uses_dll_and_confirms_motion_started():
    dll = _FakeAptDll(position=10.0)
    motor = _AptDllMotor("70001234", dll=dll, settle_time=0.0)
    try:
        motor.move_relative(-2.5)
        move = [call for call in dll.calls if call[0] == "MOT_MoveRelativeEx"][-1]
        assert move[2] == pytest.approx(-2.5)
        assert move[3] == 0
    finally:
        motor.close()


def test_position_reference_is_applied_as_a_software_offset():
    dll = _FakeAptDll(position=30.0)
    motor = _AptDllMotor("70001234", dll=dll, settle_time=0.0)
    try:
        motor.set_position_reference(5.0)
        assert motor.get_position() == pytest.approx(5.0)
        motor.move_to(15.0)
        move = [call for call in dll.calls if call[0] == "MOT_MoveAbsoluteEx"][-1]
        assert move[2] == pytest.approx(40.0)
    finally:
        motor.close()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
