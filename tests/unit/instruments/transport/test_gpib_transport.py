"""Tests for PyVISA-backed GPIB transports."""

from __future__ import annotations

import pytest

from stoner_measurement.instruments.errors import InstrumentError
from stoner_measurement.instruments.keithley.k2182 import Keithley2182A
from stoner_measurement.instruments.protocol import LakeshoreProtocol, OxfordProtocol
from stoner_measurement.instruments.transport import (
    BaseTransport,
    GpibTransport,
    PassThroughGpibTransport,
)


@pytest.mark.parametrize("factory", [
    GpibTransport.from_resource_string, BaseTransport.from_uri, PassThroughGpibTransport.from_resource_string,
])
@pytest.mark.parametrize("resource,canonical,secondary", [
    ("GPIB0::25::1::INSTR", "GPIB0::25::1::INSTR", 1),
    (" gpib::25::0::instr ", "GPIB0::25::0::INSTR", 0),
    ("GPIB2::30::30", "GPIB2::30::30::INSTR", 30),
    ("GPIB::25", "GPIB0::25::INSTR", None),
    ("GPIB0::25::INSTR", "GPIB0::25::INSTR", None),
])
def test_gpib_resource_round_trip(factory, resource, canonical, secondary):
    transport = factory(resource)
    assert transport.resource_string == canonical
    assert transport.secondary_address == secondary
    assert factory(transport.resource_string).resource_string == canonical


@pytest.mark.parametrize("factory", [GpibTransport.from_resource_string, BaseTransport.from_uri])
@pytest.mark.parametrize("resource", [
    "GPIB0::31::INSTR", "GPIB0::25::31::INSTR", "GPIB0::25::-1::INSTR",
    "GPIB0::25::1::2::INSTR", "GPIB0::25::SOCKET", "GPIB0::INTFC", "GPIB0::25::INSTR::junk",
])
def test_invalid_gpib_instrument_resource_rejected(factory, resource):
    with pytest.raises(ValueError):
        factory(resource)


class TestGpibProtocolTermination:
    @staticmethod
    def _make_fake_gpib_resource_manager():
        class _FakeResource:
            def __init__(self):
                self.timeout = None
                self.read_termination = None
                self.send_end = None
                self.trigger_count = 0

            def close(self):
                pass

            def read_stb(self):
                return 0x00

            def write_raw(self, _data):
                pass

            def read_raw(self, _num_bytes=4096):
                return b""

            def assert_trigger(self):
                self.trigger_count += 1

        class _FakeResourceManager:
            def __init__(self, resource):
                self._resource = resource

            def open_resource(self, _resource_string):
                return self._resource

            def close(self):
                pass

        resource = _FakeResource()
        return resource, lambda: _FakeResourceManager(resource)

    def test_gpib_protocol_applied_before_open_configures_resource(self, monkeypatch):
        pytest.importorskip("pyvisa")
        import pyvisa

        resource, rm_factory = self._make_fake_gpib_resource_manager()
        monkeypatch.setattr(pyvisa, "ResourceManager", rm_factory)

        transport = GpibTransport(address=22)
        transport.set_protocol(LakeshoreProtocol())
        transport.open()
        assert resource.read_termination == "\r\n"
        assert resource.send_end is True
        transport.close()

    def test_gpib_protocol_set_after_open_updates_read_termination(self, monkeypatch):
        pytest.importorskip("pyvisa")
        import pyvisa

        resource, rm_factory = self._make_fake_gpib_resource_manager()
        monkeypatch.setattr(pyvisa, "ResourceManager", rm_factory)

        transport = GpibTransport(address=22)
        transport.open()
        transport.set_protocol(OxfordProtocol())
        assert resource.read_termination == "\r"
        assert resource.send_end is True
        transport.close()

    def test_gpib_send_group_execute_trigger(self, monkeypatch):
        pytest.importorskip("pyvisa")
        import pyvisa

        resource, rm_factory = self._make_fake_gpib_resource_manager()
        monkeypatch.setattr(pyvisa, "ResourceManager", rm_factory)

        transport = GpibTransport(address=22)
        transport.open()
        transport.send_group_execute_trigger()
        assert resource.trigger_count == 1
        transport.close()

    @pytest.mark.parametrize("complete_mask", [None, 2])
    def test_read_times_out_when_mav_never_appears(self, monkeypatch, complete_mask):
        pytest.importorskip("pyvisa")
        import pyvisa

        resource, rm_factory = self._make_fake_gpib_resource_manager()
        resource.read_stb = lambda: 11
        monkeypatch.setattr(pyvisa, "ResourceManager", rm_factory)
        transport = GpibTransport(address=8, timeout=0.0, command_complete_mask=complete_mask)
        transport.open()

        with pytest.raises(TimeoutError, match=r"MAV.*STB=11"):
            transport.read()

        transport.close()

    def test_read_times_out_when_mav_never_clears(self, monkeypatch):
        import pyvisa

        import stoner_measurement.instruments.transport.gpib_transport as gpib_module
        resource, rm_factory = self._make_fake_gpib_resource_manager()
        resource.read_stb = lambda: 16
        resource.read_raw = lambda count: b"partial"
        monkeypatch.setattr(pyvisa, "ResourceManager", rm_factory)
        clock = [0.0]
        monkeypatch.setattr(gpib_module, "perf_counter", lambda: clock[0])
        monkeypatch.setattr(gpib_module, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + 0.1))
        transport = GpibTransport(address=8, timeout=0.05)
        transport.open()
        try:
            with pytest.raises(TimeoutError, match="Timeout reading.*GPIB address 8"):
                transport.read()
        finally:
            transport.close()

    def test_read_does_not_consume_timeout_while_command_is_executing(self, monkeypatch):
        pytest.importorskip("pyvisa")
        import pyvisa

        import stoner_measurement.instruments.transport.gpib_transport as gpib_module
        resource, rm_factory = self._make_fake_gpib_resource_manager()
        statuses = iter((0, 0, 18, 18, 0))
        resource.read_stb = lambda: next(statuses)
        resource.read_raw = lambda _num_bytes=4096: b"done\n"
        monkeypatch.setattr(pyvisa, "ResourceManager", rm_factory)
        times = iter((0.0, 100.0, 100.0, 200.0, 200.0, 200.0))
        monkeypatch.setattr(gpib_module, "perf_counter", lambda: next(times))
        monkeypatch.setattr(gpib_module, "sleep", lambda _seconds: None)
        transport = GpibTransport(address=8, timeout=1.0, command_complete_mask=2)
        transport.open()

        assert transport.read() == b"done\n"

        transport.close()

    def test_command_complete_status_is_opt_in(self):
        transport = GpibTransport(address=22)

        assert transport._command_complete_mask is None

    def test_close_leaves_shared_resource_manager_and_other_resources_open(self, monkeypatch):
        pytest.importorskip("pyvisa")
        import pyvisa

        class _FakeResource:
            def __init__(self):
                self.closed = False
                self.timeout = None
                self.read_termination = None
                self.send_end = None

            def close(self):
                self.closed = True

        class _SharedResourceManager:
            def __init__(self):
                self.resources = {}
                self.close_calls = 0

            def open_resource(self, resource_string):
                return self.resources.setdefault(resource_string, _FakeResource())

            def close(self):
                self.close_calls += 1
                for resource in self.resources.values():
                    resource.close()

        manager = _SharedResourceManager()
        monkeypatch.setattr(pyvisa, "ResourceManager", lambda: manager)
        first = GpibTransport(address=22)
        second = GpibTransport(address=2)
        first.open()
        second.open()

        first.close()

        assert manager.close_calls == 0
        assert manager.resources["GPIB0::22::INSTR"].closed is True
        assert manager.resources["GPIB0::2::INSTR"].closed is False
        assert second.is_open is True
        second.close()


class TestPassThroughGpibTransport:
    class _FakeResource:
        def __init__(self, responses=None):
            self._responses = list(responses or [])
            self.write_log = []
            self.timeout = None
            self.read_termination = None
            self.send_end = None

        def write_raw(self, data):
            self.write_log.append(data)

        def read_raw(self, _num_bytes=4096):
            if self._responses:
                return self._responses.pop(0)
            return b""

        def read_stb(self):
            return 0x00

    def test_write_wraps_command_for_6221_serial_send(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"0\n\n"])
        transport._resource = resource

        transport.write(b"*IDN?")

        assert resource.write_log == [b'SYST:COMM:SER:SEND "*IDN?;*STB?";ENT?']
        assert transport.last_stb == 0

    def test_status_error_check_can_be_suppressed_for_recovery_command(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"4\n\n"])
        transport._resource = resource

        with transport.suppress_status_error_check():
            transport.write(b"*CLS")

        assert transport.last_stb == 4
        assert transport._status_error_mask == 4

    def test_status_error_still_raises_outside_recovery_command(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"4\n\n"])
        transport._resource = resource

        with pytest.raises(InstrumentError, match="STB=4"):
            transport.write(b"BAD")

        assert resource.write_log == [b'SYST:COMM:SER:SEND "BAD;*STB?";ENT?']

    @pytest.mark.parametrize("malformed", [b"stale reply", b"1", b"1;256"])
    def test_keithley_query_drains_relay_retries_and_allows_following_query(self, malformed):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(
            responses=[
                malformed + b"\n\n",
                b"stale fragment\n",
                b"0\n\n",
                b"\r\n\n",
                b"10;0\n\n",
                b"1;0\n\n",
            ]
        )
        transport._resource = resource
        meter = Keithley2182A(transport)

        assert meter.get_range() == 10.0
        assert meter.get_nplc() == 1.0
        assert resource.write_log == [
            b'SYST:COMM:SER:SEND ":SENS:VOLT:RANG?;*STB?";ENT?',
            b"SYST:COMM:SER:ENT?",
            b"SYST:COMM:SER:ENT?",
            b"SYST:COMM:SER:ENT?",
            b'SYST:COMM:SER:SEND ":SENS:VOLT:RANG?;*STB?";ENT?',
            b'SYST:COMM:SER:SEND ":SENS:VOLT:NPLC?;*STB?";ENT?',
        ]

    def test_write_recovers_status_without_repeating_meter_command(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"stale reply\n\n", b"\n\n", b"4\n\n"])
        transport._resource = resource

        with pytest.raises(InstrumentError, match="STB=4"):
            transport.write(b":INIT")

        assert resource.write_log == [
            b'SYST:COMM:SER:SEND ":INIT;*STB?";ENT?',
            b"SYST:COMM:SER:ENT?",
            b'SYST:COMM:SER:SEND "*STB?";ENT?',
        ]

    def test_slow_query_preserves_payload_and_retries_only_status(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"1\n\n", b"stale reply\n\n", b"\n", b"0\n\n"])
        transport._resource = resource

        assert transport.query(b"*RST;*OPC?", slow=0) == b"1"
        assert resource.write_log == [
            b'SYST:COMM:SER:SEND "*RST;*OPC?"',
            b"SYST:COMM:SER:ENT?",
            b'SYST:COMM:SER:SEND "*STB?";ENT?',
            b"SYST:COMM:SER:ENT?",
            b'SYST:COMM:SER:SEND "*STB?";ENT?',
        ]

    def test_fast_query_reports_missing_status_after_one_retry(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"stale reply\n\n", b"\n", b"other reply\n\n"])
        transport._resource = resource

        with pytest.raises(InstrumentError, match="status byte"):
            transport.query(b"*IDN?", slow=None)

        assert resource.write_log == [
            b'SYST:COMM:SER:SEND "*IDN?;*STB?";ENT?',
            b"SYST:COMM:SER:ENT?",
            b'SYST:COMM:SER:SEND "*IDN?;*STB?";ENT?',
        ]

    @pytest.mark.parametrize("command", [b"*RST;*OPC?", b":SYST:ERR?"])
    def test_fast_query_drains_but_does_not_replay_queries_with_side_effects(self, command):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"stale reply\n\n", b"\n"])
        transport._resource = resource

        with pytest.raises(InstrumentError, match="status byte"):
            transport.query(command, slow=None)

        assert resource.write_log == [b'SYST:COMM:SER:SEND "' + command + b';*STB?";ENT?', b"SYST:COMM:SER:ENT?"]

    def test_failed_split_query_drains_without_hiding_the_lost_reply(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"stale reply\n\n", b"\n", b"1;0\n\n"])
        transport._resource = resource

        with pytest.raises(InstrumentError, match="status byte"):
            transport.write(b":SYST:ERR?")
        assert transport.query(b":SENS:VOLT:NPLC?", slow=None) == b"1"

        assert resource.write_log == [
            b'SYST:COMM:SER:SEND ":SYST:ERR?;*STB?";ENT?',
            b"SYST:COMM:SER:ENT?",
            b'SYST:COMM:SER:SEND ":SENS:VOLT:NPLC?;*STB?";ENT?',
        ]

    def test_failed_standalone_read_drains_for_the_next_query(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"stale reply\n\n", b"\n", b"1;0\n\n"])
        transport._resource = resource

        with pytest.raises(InstrumentError, match="status byte"):
            transport.read()
        assert transport.query(b":SENS:VOLT:NPLC?", slow=None) == b"1"

        assert resource.write_log == [
            b'SYST:COMM:SER:SEND "*STB?";ENT?',
            b"SYST:COMM:SER:ENT?",
            b'SYST:COMM:SER:SEND ":SENS:VOLT:NPLC?;*STB?";ENT?',
        ]

    def test_drain_limit_prevents_retry_on_nonempty_relay_buffer(self):
        transport = PassThroughGpibTransport(address=22, max_read_chunks=2)
        resource = self._FakeResource(responses=[b"stale reply\n\n", b"more\n\n", b"more\n\n"])
        transport._resource = resource

        with pytest.raises(InstrumentError, match="serial relay did not empty after 2 reads"):
            transport.query(b"*IDN?", slow=None)

        assert resource.write_log == [
            b'SYST:COMM:SER:SEND "*IDN?;*STB?";ENT?',
            b"SYST:COMM:SER:ENT?",
            b"SYST:COMM:SER:ENT?",
        ]

    def test_serial_entry_retries_a_temporarily_empty_response(self, monkeypatch):
        import stoner_measurement.instruments.transport.gpib_transport as gpib_module
        monkeypatch.setattr(gpib_module, "sleep", lambda _seconds: None)
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"\n\n", b"1\n\n"])
        transport._resource = resource

        assert transport._read_serial_entry_chunk() == b"1"
        assert resource.write_log == [b"SYST:COMM:SER:ENT?"]

    def test_read_queries_ent_and_returns_payload_bytes(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(responses=[b"1.23\r\n;0\n\n"])
        transport._resource = resource

        value = transport.read()

        assert value == b"1.23\r\n"
        assert resource.write_log == [b'SYST:COMM:SER:SEND "*STB?";ENT?']
        assert transport.last_stb == 0

    def test_slow_query_collects_trace_before_requesting_status_byte(self, monkeypatch):
        import stoner_measurement.instruments.transport.gpib_transport as gpib_module
        monkeypatch.setattr(gpib_module, "sleep", lambda _seconds: None)
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(
            responses=[b"1.0,2.0,", b"3.0\r\n\n", b"16\n\n"]
        )
        transport._resource = resource

        value = transport.query(b"TRAC:DAA?", slow=False)

        assert value == b"1.0,2.0,3.0"
        assert resource.write_log == [
            b'SYST:COMM:SER:SEND "TRAC:DAA?"',
            b"SYST:COMM:SER:ENT?",
            b"SYST:COMM:SER:ENT?",
            b'SYST:COMM:SER:SEND "*STB?";ENT?',
        ]
        assert transport.last_stb == 16

    def test_slow_query_preserves_binary_whitespace_bytes(self, monkeypatch):
        import stoner_measurement.instruments.transport.gpib_transport as gpib_module
        monkeypatch.setattr(gpib_module, "sleep", lambda _seconds: None)
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource(
            responses=[b"#0\x00 \n", b"\r\x01\n\n", b"16\n\n"]
        )
        transport._resource = resource

        value = transport.query(b"TRAC:DATA?", slow=False)

        assert value == b"#0\x00 \r\x01"
        assert transport.last_stb == 16

    def test_read_status_byte_returns_cached_last_stb(self):
        transport = PassThroughGpibTransport(address=22)
        resource = self._FakeResource()
        transport._resource = resource
        transport.last_stb = 4

        value = transport.read_status_byte()

        assert value == 4
        assert resource.write_log == []
