"""Tests for constant-rate and zone-based temperature ramp estimates."""

from dataclasses import replace

import pytest

from stoner_measurement.instruments.simulated import SimulatedTemperatureController
from stoner_measurement.instruments.temperature_controller import ControlMode, ZoneEntry
from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
from stoner_measurement.temperature_control.references import LoopRef


@pytest.fixture
def rig(qapp):
    engine = TemperatureControllerEngine()
    engine.set_polling_rate(0)
    try:
        yield engine
    finally:
        engine.shutdown()


@pytest.mark.parametrize(
    ("current", "target", "seconds"),
    [(5.0, 25.0, 435.0), (25.0, 5.0, 660.0), (10.0, 15.0, 150.0), (5.0, 9.0, 48.0)],
)
def test_zone_estimate_uses_live_rate_then_entered_zone_rates(rig, monkeypatch, current, target, seconds):
    driver = SimulatedTemperatureController()
    caps = replace(driver.get_capabilities(), has_zone=True, has_zone_ramp_rate=True)
    zones = [ZoneEntry(bound, 0, 0, 0, rate, 1, 0) for bound, rate in [(10, 1), (20, 2), (30, 4), (0, 1)]]
    monkeypatch.setattr(driver, "get_capabilities", lambda: caps)
    monkeypatch.setattr(driver, "get_temperature", lambda channel: current)
    monkeypatch.setattr(driver, "get_num_zones", lambda loop: len(zones))
    monkeypatch.setattr(driver, "get_zone", lambda loop, index: zones[index - 1])
    driver.set_loop_mode(1, ControlMode.ZONE)
    driver.set_ramp_rate(1, 5.0)
    rig.connect_instrument(driver)
    rig.read_controller_state()

    assert rig.estimate_transition_seconds(target) == pytest.approx(seconds)


def test_estimate_uses_the_owning_control_loop_and_ramp_enable(rig, monkeypatch):
    primary = SimulatedTemperatureController()
    secondary = SimulatedTemperatureController()
    monkeypatch.setattr(secondary, "get_temperature", lambda channel: {"B": 10.0}.get(channel, 30.0))
    rig.connect_instrument(primary)
    rig.connect_instrument(secondary, controller_id="secondary")
    loop = LoopRef("secondary", 2)
    rig.set_ramp(loop, 2.0, True)
    rig.read_controller_state()

    assert rig.estimate_transition_seconds(20.0, loop=loop) == pytest.approx(300.0)
    rig.set_ramp(loop, 2.0, False)
    assert rig.estimate_transition_seconds(20.0, loop=loop) == 0.0
    assert rig.estimate_transition_seconds(20.0) == pytest.approx(1680.0)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
