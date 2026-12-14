"""Tests for estimating the time to ramp a magnet field."""

import pytest

from stoner_measurement.instruments.simulated import SimulatedMagnetController
from stoner_measurement.magnet_control.engine import MagnetControllerEngine


def test_field_transition_estimate_converts_tesla_per_minute_to_seconds(qapp, monkeypatch):
    engine = MagnetControllerEngine()
    engine.set_polling_rate(0)
    driver = SimulatedMagnetController()
    monkeypatch.setattr(driver, "_simulate_io_delay", lambda: None)
    try:
        assert engine.estimate_transition_seconds(-1.0) is None
        engine.connect_instrument(driver)
        engine.set_ramp_rate_field(0.25)
        engine.read_controller_state()

        assert engine.estimate_transition_seconds(-1.0) == pytest.approx(240.0)
    finally:
        engine.shutdown()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
