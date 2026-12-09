"""Focused tests for the Oxford Mercury iPS magnet controller driver."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from stoner_measurement.instruments.errors import InstrumentError
from stoner_measurement.instruments.magnet_controller import (
    HeaterState,
    MagnetState,
    MagnetStatus,
)
from stoner_measurement.instruments.oxford import OxfordMercuryIPS, mercury_ips
from stoner_measurement.instruments.protocol.mercury import MercuryIPSProtocol
from stoner_measurement.instruments.transport import NullTransport


def _null(responses=None):
    """Return an open NullTransport pre-loaded with *responses*."""
    class AcknowledgedTransport(NullTransport):
        def write(self, data, slow=None):
            result = super().write(data, slow=slow)
            if data.startswith(b"SET:"):
                self._responses.appendleft(b"STAT:" + data[4:].rstrip() + b":VALID\n")
            return result

    transport = AcknowledgedTransport(responses=responses or [])
    transport.open()
    return transport


class TestOxfordMercuryIPS:
    def test_engine_selects_native_protocol(self, qapp):
        from stoner_measurement.magnet_control.engine import MagnetControllerEngine

        engine = MagnetControllerEngine()
        try:
            assert isinstance(engine._build_protocol("OxfordMercuryIPS"), MercuryIPSProtocol)
        finally:
            engine.shutdown()

    def test_native_identity_connect_and_disconnect(self):
        transport = NullTransport(responses=[b"IDN:OXFORD INSTRUMENTS:MERCURY iPS:12345:2.7.0\n"])
        driver = OxfordMercuryIPS(transport)
        driver.connect()
        assert driver.is_connected
        driver.disconnect()
        assert not driver.is_connected
        assert transport.write_log == [b"*IDN?\n"]

    @pytest.mark.parametrize("firmware", ["2.7.0", "2.2.6.20", "3.1.12.4"])
    def test_native_model_and_firmware(self, firmware):
        identity = f"IDN:OXFORD INSTRUMENTS:MERCURY IPS:12355001:{firmware}\n".encode()
        driver = OxfordMercuryIPS(_null([identity] * 2))
        assert driver.get_model() == "MERCURY IPS"
        assert driver.get_firmware_version() == firmware

    @pytest.mark.parametrize("reply", [
        b"STAT:DEV:GRPZ:PSU:SIG:FSET:INVALID\n",
        b"STAT:DEV:GRPZ:PSU:SIG:RFST:1.000000:VALID\n",
        b"\n",
    ])
    def test_rejected_or_mismatched_set_does_not_start_ramp(self, reply):
        transport = NullTransport(responses=[b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n", reply])
        transport.open()
        driver = OxfordMercuryIPS(transport)
        with pytest.raises(InstrumentError):
            driver.ramp_to_field(1)
        assert transport.write_log == [
            b"READ:DEV:GRPZ:PSU:ACTN\n",
            b"SET:DEV:GRPZ:PSU:SIG:FSET:1.000000\n",
        ]

    def test_rejected_hold_stops_before_programming_target(self):
        transport = NullTransport(responses=[
            b"STAT:DEV:GRPZ:PSU:ACTN:RTOS\n",
            b"STAT:DEV:GRPZ:PSU:STAT:00000000\n",
            b"STAT:SET:DEV:GRPZ:PSU:ACTN:HOLD:DENIED\n",
        ])
        transport.open()
        driver = OxfordMercuryIPS(transport)

        with pytest.raises(InstrumentError, match="DENIED"):
            driver.ramp_to_field(1.0)

        assert transport.write_log == [
            b"READ:DEV:GRPZ:PSU:ACTN\n",
            b"READ:DEV:GRPZ:PSU:STAT\n",
            b"SET:DEV:GRPZ:PSU:ACTN:HOLD\n",
        ]

    def test_retarget_does_not_hold_a_faulted_supply(self):
        transport = _null([
            b"STAT:DEV:GRPZ:PSU:ACTN:RTOS\n",
            b"STAT:DEV:GRPZ:PSU:STAT:00000100\n",
        ])
        driver = OxfordMercuryIPS(transport)

        with pytest.raises(InstrumentError, match="fault"):
            driver.ramp_to_field(1.0)

        assert transport.write_log == [b"READ:DEV:GRPZ:PSU:ACTN\n", b"READ:DEV:GRPZ:PSU:STAT\n"]

    def test_retarget_times_out_when_hold_is_acknowledged_but_never_reported(self, monkeypatch):
        transport = _null([
            b"STAT:DEV:GRPZ:PSU:ACTN:RTOS\n",
            b"STAT:DEV:GRPZ:PSU:STAT:00000000\n",
            b"STAT:DEV:GRPZ:PSU:ACTN:RTOS\n",
            b"STAT:DEV:GRPZ:PSU:ACTN:RTOS\n",
        ])
        clock = Mock()
        clock.monotonic.side_effect = [0.0, 0.1, 3.0]
        monkeypatch.setattr(mercury_ips, "time", clock)

        with pytest.raises(TimeoutError, match="did not report HOLD.*RTOS"):
            OxfordMercuryIPS(transport).ramp_to_field(1.0)

        assert transport.write_log == [
            b"READ:DEV:GRPZ:PSU:ACTN\n",
            b"READ:DEV:GRPZ:PSU:STAT\n",
            b"SET:DEV:GRPZ:PSU:ACTN:HOLD\n",
            b"READ:DEV:GRPZ:PSU:ACTN\n",
            b"READ:DEV:GRPZ:PSU:ACTN\n",
        ]

    def test_set_acknowledgement_is_consumed_before_read(self):
        transport = _null([b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n", b"STAT:DEV:GRPZ:PSU:SIG:FLD:0.5T\n"])
        driver = OxfordMercuryIPS(transport)
        driver.set_target_field(1)
        assert driver.field == pytest.approx(0.5)
        assert not transport._responses

    @pytest.mark.parametrize("reply,expected", [(b"1.5mT", 0.0015), (b"1.5T", 1.5), (b"2e-3T", 0.002)])
    def test_field_readback_applies_native_si_prefix(self, reply, expected):
        driver = OxfordMercuryIPS(_null([b"STAT:DEV:GRPZ:PSU:SIG:FLD:" + reply + b"\n"]))
        assert driver.field == pytest.approx(expected)

    @pytest.mark.parametrize("reply", [b"1A", b"NaN", b"1e999T"])
    def test_field_readback_rejects_wrong_units_or_nonfinite_values(self, reply):
        driver = OxfordMercuryIPS(_null([b"STAT:DEV:GRPZ:PSU:SIG:FLD:" + reply + b"\n"]))
        with pytest.raises(ValueError, match="FLD"):
            _ = driver.field

    @pytest.mark.parametrize("alarm", [
        "00000001", "00000002", "00000004", "00000008",
        "00000010", "00000020", "00000040", "00000080",
        "00000100", "00000200", "00001000", "00002000",
        "00004000", "00008000", "00010000", "00020000",
        "40000100", "FFFFFFFF",
    ])
    def test_native_alarm_flags_are_reported_as_fault(self, alarm):
        transport = _null([
            b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n", f"STAT:DEV:GRPZ:PSU:STAT:{alarm}\n".encode(),
            b"STAT:DEV:GRPZ:PSU:SIG:FLD:1T\n", b"STAT:DEV:GRPZ:PSU:SIG:CURR:1A\n",
            b"STAT:DEV:GRPZ:PSU:SIG:VOLT:0V\n", b"STAT:DEV:GRPZ:PSU:SIG:FSET:1T\n",
            b"STAT:DEV:GRPZ:PSU:SIG:SWHT:ON\n", b"STAT:DEV:GRPZ:PSU:SIG:RFST:0.1T/m\n",
        ])
        status = OxfordMercuryIPS(transport).status
        assert status.state is MagnetState.FAULT
        assert not status.at_target

    def test_gpib_engine_connection_does_not_require_ieee_status(self, monkeypatch, qapp):
        import pyvisa

        from stoner_measurement.magnet_control.engine import MagnetControllerEngine

        class Resource:
            def write_raw(self, data):
                assert data == b"*IDN?\n"

            def read_stb(self):
                return 0x04

            def read_raw(self, count):
                return b"IDN:OXFORD INSTRUMENTS:MERCURY IPS:12355001:2.2.6.20\n"

            def clear(self):
                pass

            def close(self):
                pass

        class Manager:
            def open_resource(self, address):
                assert address == "GPIB0::25::1::INSTR"
                return Resource()

        monkeypatch.setattr(pyvisa, "ResourceManager", Manager)
        engine = MagnetControllerEngine()
        engine.set_polling_rate(0)
        try:
            engine.connect_driver("OxfordMercuryIPS", "GPIB", "GPIB0::25::1::INSTR")
            driver = engine.connected_driver
            assert isinstance(driver, OxfordMercuryIPS)
            assert driver.is_connected
            assert driver.transport._use_mav is False
        finally:
            engine.shutdown()

    def test_wrong_identity_closes_connection_without_magnet_commands(self):
        transport = NullTransport(responses=[b"IDN:OXFORD INSTRUMENTS:MERCURY iTC:123:1.0\n"])
        driver = OxfordMercuryIPS(transport)
        with pytest.raises(InstrumentError, match="Unexpected instrument identity"):
            driver.connect()
        assert not driver.is_connected
        assert transport.write_log == [b"*IDN?\n"]

    def test_default_protocol_is_native(self):
        m = OxfordMercuryIPS(transport=NullTransport())
        assert isinstance(m.protocol, MercuryIPSProtocol)

    def test_default_uid(self):
        m = OxfordMercuryIPS(transport=NullTransport())
        assert m._uid == "GRPZ"

    def test_custom_uid(self):
        m = OxfordMercuryIPS(transport=NullTransport(), device_uid="PSU.M2")
        assert m._uid == "PSU.M2"

    def test_identity_and_model_and_firmware(self):
        t = _null(
            responses=[
                b"Oxford Instruments,Mercury iPS,12345,2.7.0\n",
                b"Oxford Instruments,Mercury iPS,12345,2.7.0\n",
                b"Oxford Instruments,Mercury iPS,12345,2.7.0\n",
            ]
        )
        m = OxfordMercuryIPS(transport=t)
        assert m.identify() == "Oxford Instruments,Mercury iPS,12345,2.7.0"
        assert m.get_model() == "Mercury iPS"
        assert m.get_firmware_version() == "2.7.0"

    def test_field_current_voltage_properties(self):
        uid = "GRPZ"
        t = _null(
            responses=[
                b"STAT:DEV:GRPZ:PSU:SIG:FLD:+1.50000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:CURR:+2.00000A\n",
                b"STAT:DEV:GRPZ:PSU:SIG:VOLT:+0.12345V\n",
            ]
        )
        m = OxfordMercuryIPS(transport=t)
        assert m.field == pytest.approx(1.5)
        assert m.current == pytest.approx(2.0)
        assert m.voltage == pytest.approx(0.12345)
        assert t.write_log == [
            f"READ:DEV:{uid}:PSU:SIG:FLD\n".encode(),
            f"READ:DEV:{uid}:PSU:SIG:CURR\n".encode(),
            f"READ:DEV:{uid}:PSU:SIG:VOLT\n".encode(),
        ]

    def test_heater_property_on(self):
        t = _null(responses=[b"STAT:DEV:GRPZ:PSU:SIG:SWHT:ON\n"])
        m = OxfordMercuryIPS(transport=t)
        assert m.heater is True

    def test_heater_property_off(self):
        t = _null(responses=[b"STAT:DEV:GRPZ:PSU:SIG:SWHT:OFF\n"])
        m = OxfordMercuryIPS(transport=t)
        assert m.heater is False

    @pytest.mark.parametrize("reply", [b"25000", b"25000ms"])
    def test_switch_opening_time_uses_group_configuration(self, reply):
        transport = _null([b"STAT:DEV:GRPZ:PSU:SWONT:" + reply + b"\n"])
        driver = OxfordMercuryIPS(transport)

        assert driver.heater_warmup_seconds == pytest.approx(25.0)
        assert transport.write_log == [b"READ:DEV:GRPZ:PSU:SWONT\n"]

    def test_invalid_switch_opening_time_is_rejected(self):
        driver = OxfordMercuryIPS(_null([b"STAT:DEV:GRPZ:PSU:SWONT:60001\n"]))

        with pytest.raises(ValueError, match="Invalid Mercury switch opening time"):
            _ = driver.heater_warmup_seconds

    def test_heater_on_off_commands(self):
        t = _null()
        m = OxfordMercuryIPS(transport=t)
        m.heater_on()
        m.heater_off()
        assert t.write_log == [
            b"SET:DEV:GRPZ:PSU:SIG:SWHT:ON\n",
            b"SET:DEV:GRPZ:PSU:SIG:SWHT:OFF\n",
        ]

    @pytest.mark.parametrize("action", [b"HOLD", b"CLMP"])
    def test_set_target_field_command(self, action):
        t = _null([b"STAT:DEV:GRPZ:PSU:ACTN:" + action + b"\n"])
        m = OxfordMercuryIPS(transport=t)
        m.set_target_field(1.0)
        assert t.write_log == [b"READ:DEV:GRPZ:PSU:ACTN\n", b"SET:DEV:GRPZ:PSU:SIG:FSET:1.000000\n"]

    def test_set_target_current_uses_magnet_constant(self):
        t = _null([b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n"])
        m = OxfordMercuryIPS(transport=t)
        m.set_magnet_constant(0.5)
        m.set_target_current(2.0)
        assert t.write_log == [b"READ:DEV:GRPZ:PSU:ACTN\n", b"SET:DEV:GRPZ:PSU:SIG:FSET:1.000000\n"]

    def test_invalid_target_sends_no_commands(self):
        transport = _null()
        driver = OxfordMercuryIPS(transport)

        with pytest.raises(ValueError, match="must be finite"):
            driver.ramp_to_field(float("nan"))

        assert transport.write_log == []

    def test_set_ramp_rate_field_command(self):
        t = _null()
        m = OxfordMercuryIPS(transport=t)
        m.set_ramp_rate_field(0.1)
        assert t.write_log == [b"SET:DEV:GRPZ:PSU:SIG:RFST:0.100000\n"]

    def test_set_ramp_rate_current_uses_magnet_constant(self):
        t = _null()
        m = OxfordMercuryIPS(transport=t)
        m.set_magnet_constant(0.5)
        m.set_ramp_rate_current(0.2)
        assert t.write_log == [b"SET:DEV:GRPZ:PSU:SIG:RFST:0.100000\n"]

    def test_set_ramp_rate_negative_raises(self):
        m = OxfordMercuryIPS(transport=_null())
        with pytest.raises(ValueError, match="non-negative"):
            m.set_ramp_rate_field(-0.1)
        with pytest.raises(ValueError, match="non-negative"):
            m.set_ramp_rate_current(-0.1)

    def test_ramp_to_target_command(self):
        t = _null()
        m = OxfordMercuryIPS(transport=t)
        m.ramp_to_target()
        assert t.write_log == [b"SET:DEV:GRPZ:PSU:ACTN:RTOS\n"]

    def test_pause_ramp_command(self):
        t = _null()
        m = OxfordMercuryIPS(transport=t)
        m.pause_ramp()
        assert t.write_log == [b"SET:DEV:GRPZ:PSU:ACTN:HOLD\n"]

    def test_abort_ramp_command(self):
        t = _null()
        m = OxfordMercuryIPS(transport=t)
        m.abort_ramp()
        assert t.write_log == [b"SET:DEV:GRPZ:PSU:ACTN:HOLD\n"]

    def test_ramp_to_field_sends_correct_commands(self):
        t = _null([b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n"])
        m = OxfordMercuryIPS(transport=t)
        m.ramp_to_field(1.5)
        assert t.write_log == [
            b"READ:DEV:GRPZ:PSU:ACTN\n",
            b"SET:DEV:GRPZ:PSU:SIG:FSET:1.500000\n",
            b"SET:DEV:GRPZ:PSU:ACTN:RTOS\n",
        ]

    def test_ramp_to_current_sends_correct_commands(self):
        t = _null([
            b"STAT:DEV:GRPZ:PSU:ACTN:RTOZ\n",
            b"STAT:DEV:GRPZ:PSU:STAT:00000000\n",
            b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n",
        ])
        m = OxfordMercuryIPS(transport=t)
        m.set_magnet_constant(0.5)
        m.ramp_to_current(2.0)
        assert t.write_log == [
            b"READ:DEV:GRPZ:PSU:ACTN\n",
            b"READ:DEV:GRPZ:PSU:STAT\n",
            b"SET:DEV:GRPZ:PSU:ACTN:HOLD\n",
            b"READ:DEV:GRPZ:PSU:ACTN\n",
            b"SET:DEV:GRPZ:PSU:SIG:FSET:1.000000\n",
            b"SET:DEV:GRPZ:PSU:ACTN:RTOS\n",
        ]

    def test_engine_waits_for_hold_readback_before_starting_next_sweep_leg(self, qapp):
        from stoner_measurement.magnet_control.engine import MagnetControllerEngine

        transport = _null([
            b"STAT:DEV:GRPZ:PSU:ACTN:RTOS\n",
            b"STAT:DEV:GRPZ:PSU:STAT:40000000\n",
            b"STAT:DEV:GRPZ:PSU:SIG:FLD:0.100000T\n",
            b"STAT:DEV:GRPZ:PSU:SIG:CURR:0.100000A\n",
            b"STAT:DEV:GRPZ:PSU:SIG:VOLT:0V\n",
            b"STAT:DEV:GRPZ:PSU:SIG:FSET:0.100000T\n",
            b"STAT:DEV:GRPZ:PSU:SIG:SWHT:ON\n",
            b"STAT:DEV:GRPZ:PSU:SIG:RFST:0.100000T/m\n",
            b"STAT:DEV:GRPZ:PSU:ACTN:RTOS\n",
            b"STAT:DEV:GRPZ:PSU:STAT:40000000\n",
            b"STAT:DEV:GRPZ:PSU:ACTN:RTOS\n",
            b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n",
        ])
        engine = MagnetControllerEngine()
        engine.set_polling_rate(0)
        engine._driver = OxfordMercuryIPS(transport)
        try:
            engine.ramp_to_field(-0.1, require_heater_on=True)
        finally:
            engine.shutdown()

        hold_index = transport.write_log.index(b"SET:DEV:GRPZ:PSU:ACTN:HOLD\n")
        assert transport.write_log[hold_index:] == [
            b"SET:DEV:GRPZ:PSU:ACTN:HOLD\n",
            b"READ:DEV:GRPZ:PSU:ACTN\n",
            b"READ:DEV:GRPZ:PSU:ACTN\n",
            b"SET:DEV:GRPZ:PSU:SIG:FSET:-0.100000\n",
            b"SET:DEV:GRPZ:PSU:ACTN:RTOS\n",
        ]

    def test_set_magnet_constant_validation(self):
        m = OxfordMercuryIPS(transport=_null())
        with pytest.raises(ValueError, match="positive"):
            m.set_magnet_constant(0.0)
        with pytest.raises(ValueError, match="positive"):
            m.set_magnet_constant(-1.0)
        m.set_magnet_constant(0.5)
        assert m.magnet_constant == pytest.approx(0.5)

    def test_status_ramping(self):
        t = _null(
            responses=[
                b"STAT:DEV:GRPZ:PSU:ACTN:RTOS\n",
                b"STAT:DEV:GRPZ:PSU:STAT:0000\n",
                b"STAT:DEV:GRPZ:PSU:SIG:FLD:+0.50000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:CURR:+1.00000A\n",
                b"STAT:DEV:GRPZ:PSU:SIG:VOLT:+0.05000V\n",
                b"STAT:DEV:GRPZ:PSU:SIG:FSET:+2.00000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:SWHT:ON\n",
                b"STAT:DEV:GRPZ:PSU:SIG:RFST:+0.10000T/m\n",
            ]
        )
        m = OxfordMercuryIPS(transport=t)
        status = m.status
        assert status.state == MagnetState.RAMPING
        assert status.field == pytest.approx(0.5)
        assert status.current == pytest.approx(1.0)
        assert status.voltage == pytest.approx(0.05)
        assert status.at_target is False
        assert status.heater_on is True
        assert status.heater_state.value == "on"
        assert status.persistent is False

    @pytest.mark.parametrize("flags", ["00000000", "40000000", "00000C00", "FFFC0C00"])
    def test_status_at_target_when_hold_and_field_matches(self, flags):
        t = _null(
            responses=[
                b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n",
                f"STAT:DEV:GRPZ:PSU:STAT:{flags}\n".encode(),
                b"STAT:DEV:GRPZ:PSU:SIG:FLD:+1.00000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:CURR:+2.00000A\n",
                b"STAT:DEV:GRPZ:PSU:SIG:VOLT:+0.00001V\n",
                b"STAT:DEV:GRPZ:PSU:SIG:FSET:+1.00000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:SWHT:ON\n",
                b"STAT:DEV:GRPZ:PSU:SIG:RFST:+0.10000T/m\n",
            ]
        )
        m = OxfordMercuryIPS(transport=t)
        m.set_magnet_constant(0.5)
        status = m.status
        assert status.state == MagnetState.AT_TARGET
        assert status.at_target is True

    def test_status_standby_when_hold_but_field_differs(self):
        t = _null(
            responses=[
                b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n",
                b"STAT:DEV:GRPZ:PSU:STAT:0000\n",
                b"STAT:DEV:GRPZ:PSU:SIG:FLD:+0.50000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:CURR:+1.00000A\n",
                b"STAT:DEV:GRPZ:PSU:SIG:VOLT:+0.00001V\n",
                b"STAT:DEV:GRPZ:PSU:SIG:FSET:+2.00000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:SWHT:ON\n",
                b"STAT:DEV:GRPZ:PSU:SIG:RFST:+0.10000T/m\n",
            ]
        )
        m = OxfordMercuryIPS(transport=t)
        status = m.status
        assert status.state == MagnetState.STANDBY
        assert status.at_target is False

    def test_status_persistent_when_heater_off(self):
        t = _null(
            responses=[
                b"STAT:DEV:GRPZ:PSU:ACTN:HOLD\n",
                b"STAT:DEV:GRPZ:PSU:STAT:0000\n",
                b"STAT:DEV:GRPZ:PSU:SIG:FLD:+1.00000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:CURR:+0.00000A\n",
                b"STAT:DEV:GRPZ:PSU:SIG:VOLT:+0.00000V\n",
                b"STAT:DEV:GRPZ:PSU:SIG:FSET:+1.00000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:SWHT:OFF\n",
                b"STAT:DEV:GRPZ:PSU:SIG:PFLD:+1.00000T\n",
                b"STAT:DEV:GRPZ:PSU:SIG:PCUR:+2.00000A\n",
                b"STAT:DEV:GRPZ:PSU:SIG:RFST:+0.10000T/m\n",
            ]
        )
        m = OxfordMercuryIPS(transport=t)
        status = m.status
        assert status.persistent is True
        assert status.heater_on is False
        assert status.heater_state.value == "off"
        assert status.persistent_field == pytest.approx(1.0)
        assert status.persistent_current == pytest.approx(2.0)

    def test_read_sig_float_raises_on_invalid_response(self):
        t = _null(responses=[b"STAT:DEV:GRPZ:PSU:SIG:FLD:NOT_A_NUMBER\n"])
        m = OxfordMercuryIPS(transport=t)
        with pytest.raises(ValueError, match="FLD"):
            _ = m.field

    def test_wait_for_ramp_raises_timeout_when_stuck_ramping(self, monkeypatch):
        m = OxfordMercuryIPS(transport=_null())

        def _always_ramping(_self):
            return MagnetStatus(
                state=MagnetState.RAMPING,
                current=0.0,
                field=0.0,
                voltage=0.0,
                persistent=False,
                heater_on=True,
                heater_state=HeaterState.ON,
                at_target=False,
                persistent_field=None,
            )

        monkeypatch.setattr(OxfordMercuryIPS, "status", property(_always_ramping))
        with pytest.raises(TimeoutError):
            # Keep the test fast without turning the timeout loop into a busy-wait.
            m._wait_for_ramp_complete(timeout=0.05, poll_period=0.001)

    def test_custom_uid_in_commands(self):
        t = _null([b"STAT:DEV:PSU.M2:PSU:ACTN:HOLD\n"])
        m = OxfordMercuryIPS(transport=t, device_uid="PSU.M2")
        m.set_target_field(1.0)
        m.ramp_to_target()
        m.pause_ramp()
        m.heater_on()
        assert t.write_log == [
            b"READ:DEV:PSU.M2:PSU:ACTN\n",
            b"SET:DEV:PSU.M2:PSU:SIG:FSET:1.000000\n",
            b"SET:DEV:PSU.M2:PSU:ACTN:RTOS\n",
            b"SET:DEV:PSU.M2:PSU:ACTN:HOLD\n",
            b"SET:DEV:PSU.M2:PSU:SIG:SWHT:ON\n",
        ]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
