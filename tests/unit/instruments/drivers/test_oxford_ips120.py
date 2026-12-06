"""Focused tests for the Oxford IPS120 magnet controller driver."""

from __future__ import annotations

import pytest

from stoner_measurement.instruments.errors import InstrumentError
from stoner_measurement.instruments.magnet_controller import (
    HeaterState,
    MagnetLimits,
    MagnetState,
    MagnetStatus,
)
from stoner_measurement.instruments.oxford import OxfordIPS120
from stoner_measurement.instruments.protocol import OxfordProtocol
from stoner_measurement.instruments.transport import NullTransport


def _null(responses=None):
    """Return an open NullTransport pre-loaded with *responses*."""
    transport = NullTransport(responses=responses or [])
    transport.open()
    return transport


class TestOxfordIPS120:
    def test_connect_closes_transport_when_remote_ack_is_invalid(self):
        t = _null([b"VIPS120-10 3.07\r", b"?C1\r"])
        with pytest.raises(InstrumentError, match="unrecognised command"):
            OxfordIPS120(t).connect()
        assert not t.is_open

    def test_default_protocol_is_oxford(self):
        m = OxfordIPS120(transport=NullTransport())
        assert isinstance(m.protocol, OxfordProtocol)

    def test_identity_parsing(self):
        t = _null(
            responses=[
                b"VIPS120-10 3.07\r",
                b"VIPS120-10 3.07\r",
                b"VIPS120-10 3.07\r",
            ]
        )
        m = OxfordIPS120(transport=t)
        assert m.identify() == "IPS120-10 3.07"
        assert m.get_model() == "IPS120-10"
        assert m.get_firmware_version() == "3.07"

    def test_reading_properties_send_correct_commands(self):
        t = _null(responses=[b"R2.5\r", b"R0.75\r", b"R1.2\r"])
        m = OxfordIPS120(transport=t)
        assert m.current == pytest.approx(2.5)
        assert m.field == pytest.approx(0.75)
        assert m.voltage == pytest.approx(1.2)
        assert t.write_log == [b"R0\r", b"R7\r", b"R1\r"]

    def test_set_target_and_ramp_commands(self):
        t = _null([b"I\r", b"S\r", b"A\r"])
        m = OxfordIPS120(transport=t)
        m.set_target_current(3.0)
        m.set_ramp_rate_current(0.2)
        m.ramp_to_target()
        assert t.write_log == [b"I3.0\r", b"S0.2\r", b"A1\r"]

    def test_heater_methods_and_property(self):
        t = _null(responses=[b"H\r", b"H\r", b"X00A0C0H1P0\r"])
        m = OxfordIPS120(transport=t)
        m.heater_on()
        m.heater_off()
        assert m.heater is True
        assert t.write_log == [b"H1\r", b"H0\r", b"X\r"]

    def test_status_maps_state(self):
        t = _null(
            responses=[
                b"X00A0C0H2M00P00\r",
                b"R1.1\r",
                b"R0.3\r",
                b"R0.2\r",
                b"R1.0\r",
                b"R1.1\r",
                b"R1.1\r",
                b"R0.1\r",
            ]
        )
        m = OxfordIPS120(transport=t)
        status = m.status
        assert status.state.value == "standby"
        assert status.at_target is True
        assert status.current == pytest.approx(1.1)
        assert status.field == pytest.approx(0.3)
        assert status.voltage == pytest.approx(0.2)
        assert status.heater_on is False
        assert status.persistent is True
        assert status.persistent_current == pytest.approx(1.0)
        assert status.persistent_field == pytest.approx(1.1)
        assert t.write_log == [b"X\r", b"R0\r", b"R7\r", b"R1\r", b"R16\r", b"R18\r", b"R0\r", b"R6\r"]

    def test_status_reads_persistent_current_for_heater_off_at_field(self):
        t = _null(
            responses=[
                b"X00A0C0H2M00P00\r",
                b"R1.1\r",
                b"R0.3\r",
                b"R0.2\r",
                b"R1.05\r",
                b"R1.1\r",
                b"R1.1\r",
                b"R0.1\r",
            ]
        )
        m = OxfordIPS120(transport=t)
        m.set_magnet_constant(0.5)

        status = m.status

        assert status.persistent is True
        assert status.heater_state is HeaterState.OFF
        assert status.persistent_current == pytest.approx(1.05)
        assert status.persistent_field == pytest.approx(1.1)
        assert t.write_log == [b"X\r", b"R0\r", b"R7\r", b"R1\r", b"R16\r", b"R18\r", b"R0\r", b"R6\r"]

    def test_zero_field_status_reads_measured_and_demand_current_without_unused_register(self):
        t = _null(
            responses=[
                b"X00A0C0H0M00P00\r",
                b"R0.0\r",
                b"R0.0\r",
                b"R0.0\r",
                b"R0.0\r",
                b"R0.1\r",
            ]
        )
        m = OxfordIPS120(transport=t)

        status = m.status

        assert status.current == pytest.approx(0.0)
        assert status.persistent is False
        assert t.write_log == [b"X\r", b"R0\r", b"R7\r", b"R1\r", b"R0\r", b"R6\r"]

    def test_limits_read_hardware_safe_current_registers(self):
        t = _null(responses=[b"R-115.0\r", b"R120.0\r"])
        m = OxfordIPS120(transport=t)
        m.set_magnet_constant(0.075)
        m.set_limits(MagnetLimits(max_current=0.0, max_ramp_rate=0.8))

        limits = m.limits

        assert limits.max_current == pytest.approx(120.0)
        assert limits.max_field == pytest.approx(9.0)
        assert limits.max_ramp_rate == pytest.approx(0.8)
        assert t.write_log == [b"R21\r", b"R22\r"]

    def test_target_and_ramp_rate_read_correct_registers(self):
        t = _null(responses=[b"R12.5\r", b"R1.25\r", b"R0.25\r", b"R0.025\r"])
        m = OxfordIPS120(transport=t)

        assert m.target_current == pytest.approx(12.5)
        assert m.target_field == pytest.approx(1.25)
        assert m.ramp_rate_current == pytest.approx(0.25)
        assert m.ramp_rate_field == pytest.approx(0.025)
        assert t.write_log == [b"R0\r", b"R8\r", b"R6\r", b"R9\r"]

    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            (0, HeaterState.OFF),
            (1, HeaterState.ON),
            (2, HeaterState.OFF),
            (5, HeaterState.FAULT),
            (8, HeaterState.NOT_FITTED),
            (None, HeaterState.UNKNOWN),
        ],
    )
    def test_heater_status_codes_follow_ips120_status_format(self, code, expected):
        assert OxfordIPS120._decode_heater_state(code) is expected

    def test_set_magnet_constant_validation(self):
        m = OxfordIPS120(transport=_null())
        with pytest.raises(ValueError, match="positive"):
            m.set_magnet_constant(0.0)
        with pytest.raises(ValueError, match="positive"):
            m.set_magnet_constant(-1.0)
        m.set_magnet_constant(0.5)
        assert m.magnet_constant == pytest.approx(0.5)

    def test_set_target_field_uses_native_field_command(self):
        t = _null([b"J\r"])
        m = OxfordIPS120(transport=t)
        m.set_magnet_constant(0.5)
        m.set_target_field(1.0)
        assert t.write_log == [b"J1.0\r"]

    def test_set_ramp_rate_field_uses_native_field_command(self):
        t = _null([b"T\r"])
        m = OxfordIPS120(transport=t)
        m.set_magnet_constant(0.5)
        m.set_ramp_rate_field(0.1)
        assert t.write_log == [b"T0.1\r"]

    def test_query_float_raises_for_unparseable_numeric_response(self):
        t = _null(responses=[b"Rnot-a-float\r"])
        m = OxfordIPS120(transport=t)
        with pytest.raises(ValueError, match=r"Invalid numeric response for R0"):
            _ = m.current

    def test_wait_for_ramp_raises_timeout_when_stuck_ramping(self, monkeypatch):
        m = OxfordIPS120(transport=_null())

        def _always_ramping(_self):
            return MagnetStatus(
                state=MagnetState.RAMPING,
                current=0.0,
                field=0.0,
                voltage=0.0,
                persistent=False,
                heater_on=False,
                heater_state=HeaterState.OFF,
                at_target=False,
                message="X00A1C0H0P0",
            )

        monkeypatch.setattr(OxfordIPS120, "status", property(_always_ramping))
        with pytest.raises(TimeoutError):
            m._wait_for_ramp_complete(timeout=0.01, poll_period=0.0)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
