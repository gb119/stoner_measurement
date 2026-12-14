"""Tests for the motor engine's published angle and direction state."""

from __future__ import annotations

import pytest

from stoner_measurement.instruments.motor_controller import MotorMoveDirection
from stoner_measurement.instruments.simulated import SimulatedMotorController
from stoner_measurement.motor_control.engine import MotorControllerEngine


def test_make_safe_sends_motor_home_by_shortest_direction(qapp, monkeypatch):
    engine = MotorControllerEngine()
    engine.set_polling_rate(0)
    driver = SimulatedMotorController()
    engine.connect_instrument(driver)
    monkeypatch.setattr(driver, "get_position", lambda: 42.0)
    directions = []

    def move_home(*, direction):
        directions.append(direction)

    monkeypatch.setattr(driver, "move_home", move_home)
    try:
        engine.make_safe()
        assert directions == [MotorMoveDirection.COUNTERCLOCKWISE]
        assert engine.get_engine_state().direction_mode == "shortest"
    finally:
        engine.shutdown()


def test_make_safe_requires_home_readback_and_is_cleared_by_new_settings(qapp):
    engine = MotorControllerEngine()
    engine.set_polling_rate(0)
    driver = SimulatedMotorController()
    engine.connect_instrument(driver)
    try:
        engine.set_home(15.0)
        driver._position = 42.0  # noqa: SLF001
        engine.make_safe()
        engine.read_controller_state()
        assert not engine.is_safe

        driver._position = 15.0  # noqa: SLF001
        engine.read_controller_state()
        assert engine.is_safe

        engine.set_velocity(5.0)
        engine.read_controller_state()
        assert not engine.is_safe
    finally:
        engine.shutdown()


@pytest.mark.parametrize("base_rate", [0.0, 2.5, 10.0])
def test_motor_polling_boost_is_temporary_and_shared_by_nested_scopes(qapp, base_rate):
    engine = MotorControllerEngine()
    try:
        engine.set_polling_rate(base_rate)
        engine.connect_instrument(SimulatedMotorController())
        previous = engine.configuration_dict()

        with engine.boosted_polling():
            assert engine.effective_polling_rate_hz == 10.0
            assert engine._timer.interval() == 100  # noqa: SLF001
            assert engine._timer.isActive()  # noqa: SLF001
            assert engine.configuration_dict() == previous
            with engine.boosted_polling():
                assert engine.effective_polling_rate_hz == 10.0
            assert engine.effective_polling_rate_hz == 10.0

        assert engine.effective_polling_rate_hz == base_rate
        assert engine._timer.interval() == previous["poll_interval_ms"]  # noqa: SLF001
        assert engine._timer.isActive() == (base_rate > 0)  # noqa: SLF001
    finally:
        engine.shutdown()


def test_engine_publishes_signed_angle_from_wrapped_controller_reading(qapp):
    """A controller's 270-degree reading represents -90 degrees to scan clients."""
    engine = MotorControllerEngine()
    driver = SimulatedMotorController()
    engine.connect_instrument(driver)
    driver._position = 270.0  # noqa: SLF001

    state = engine.read_controller_state()

    assert state is not None
    assert state.reading is not None
    assert state.reading.angle == pytest.approx(-90.0)
    engine.shutdown()


def test_engine_separates_requested_direction_mode_from_resolved_direction(qapp):
    """Shortest remains the requested mode after resolving an actual clockwise move."""
    engine = MotorControllerEngine()
    driver = SimulatedMotorController()
    engine.connect_instrument(driver)

    engine.move_to_angle(90.0, direction=MotorMoveDirection.SHORTEST)
    state = engine.get_engine_state()

    assert state.direction_mode == "shortest"
    assert state.move_direction == "clockwise"
    engine.shutdown()


def test_engine_preserves_negative_180_branch_for_following_shortest_move(qapp):
    """A wrapped +180 reading must remain -180 after a command to -180."""
    engine = MotorControllerEngine()
    driver = SimulatedMotorController()
    engine.connect_instrument(driver)
    engine._target_angle = -180.0  # noqa: SLF001
    driver._position = 180.0  # noqa: SLF001
    driver._target_position = 180.0  # noqa: SLF001

    state = engine.read_controller_state()
    engine.move_to_angle(-178.0, direction=MotorMoveDirection.SHORTEST)

    assert state is not None
    assert state.reading is not None
    assert state.reading.angle == pytest.approx(-180.0)
    assert driver.get_target_position() == pytest.approx(182.0)
    assert engine.get_engine_state().move_direction == "clockwise"
    engine.shutdown()


def test_transition_estimate_uses_motor_velocity_and_direction(qapp):
    engine = MotorControllerEngine()
    engine.set_polling_rate(0)
    driver = SimulatedMotorController()
    engine.connect_instrument(driver)
    try:
        engine.set_home(175.0)
        engine.set_velocity(5.0)
        engine.read_controller_state()

        assert engine.estimate_transition_seconds(-175.0) == pytest.approx(2.0)
        assert engine.estimate_transition_seconds(
            -175.0, direction=MotorMoveDirection.COUNTERCLOCKWISE
        ) == pytest.approx(70.0)
        engine.set_velocity(0.0)
        assert engine.estimate_transition_seconds(-175.0) is None
    finally:
        engine.shutdown()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
