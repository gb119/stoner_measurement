"""SCPI reset recovery over the real GPIB transport with a fake VISA resource."""

import logging
from collections import deque

import pytest

from stoner_measurement.instruments.base_instrument import BaseInstrument
from stoner_measurement.instruments.errors import InstrumentError
from stoner_measurement.instruments.keithley import Keithley2182A, Keithley6221
from stoner_measurement.instruments.protocol import ScpiProtocol
from stoner_measurement.instruments.transport import GpibTransport


class _QueuedResource:
    def __init__(self, errors, reset_errors=()):
        self.errors = deque(errors)
        self.reset_errors = reset_errors
        self.writes = []
        self.reply = b""

    def read_stb(self):
        return (4 if self.errors else 0) | (16 if self.reply else 0)

    def write_raw(self, data):
        self.writes.append(data)
        command = data.strip()
        if command == b"SYST:ERR?":
            self.reply = self.errors.popleft() if self.errors else b'+0,"No error"\n'
        elif command in (b"*RST", b"*RST;*OPC?"):
            self.errors.extend(self.reset_errors)
            if command.endswith(b"?"):
                self.reply = b"1\n"
        elif command == b"*CLS":
            self.errors.clear()

    def read_raw(self, _size=4096):
        reply, self.reply = self.reply, b""
        return reply


def _instrument(cls, errors, reset_errors=()):
    resource = _QueuedResource(errors, reset_errors)
    transport = GpibTransport(address=13)
    transport._resource = resource
    transport._is_open = True
    instrument = (
        BaseInstrument(transport, ScpiProtocol()) if cls is BaseInstrument else cls(transport)
    )
    return instrument, resource


@pytest.mark.parametrize("cls", [BaseInstrument, Keithley6221, Keithley2182A])
@pytest.mark.parametrize("auto_check", [False, True])
def test_reset_drains_and_logs_old_and_reset_time_errors(cls, auto_check, caplog, monkeypatch):
    monkeypatch.setattr(
        "stoner_measurement.instruments.transport.gpib_transport.sleep", lambda _: None
    )
    instrument, resource = _instrument(
        cls,
        [b'-113,"Old header error"\n', b'-222,"Old range error"\n'],
        [b'-221,"Reset event"\n'],
    )
    instrument.auto_check_errors = auto_check
    with caplog.at_level(logging.ERROR, logger="stoner_measurement.sequence.comms"):
        instrument.reset()
    assert not resource.errors
    assert instrument.auto_check_errors is auto_check
    assert instrument.transport._status_error_mask == 4
    assert resource.writes[:3] == [b"SYST:ERR?\n"] * 3
    assert "Old header error" in caplog.text
    assert "Old range error" in caplog.text
    assert "Reset event" in caplog.text
    resource.errors.append(b'-113,"New command failure"\n')
    with pytest.raises(InstrumentError, match="STB="):
        instrument.write("BAD")


@pytest.mark.parametrize("response", [b"garbage\n", b"\n"])
def test_malformed_error_reply_fails_reset_and_restores_checks(response):
    instrument, resource = _instrument(BaseInstrument, [response])
    with pytest.raises(InstrumentError):
        instrument.reset()
    assert instrument.auto_check_errors
    assert instrument.transport._status_error_mask == 4
    assert b"*RST\n" not in resource.writes


def test_nonempty_queue_is_bounded_and_does_not_start_reset():
    instrument, resource = _instrument(BaseInstrument, [b'-113,"Persistent error"\n'] * 70)
    with pytest.raises(InstrumentError, match="65 polls"):
        instrument.reset()
    assert len(resource.writes) == 65
    assert instrument.auto_check_errors
    assert instrument.transport._status_error_mask == 4


def test_ordinary_error_polling_can_read_queue_with_stb_four():
    instrument, resource = _instrument(BaseInstrument, [b'-113,"Bad header"\n'])
    with pytest.raises(InstrumentError, match="Bad header") as error:
        instrument.check_for_errors(command="BAD")
    assert error.value.error_code == -113
    assert not resource.errors
    assert instrument.transport._status_error_mask == 4


def test_error_queue_io_failure_propagates_and_restores_checks(monkeypatch):
    instrument, resource = _instrument(BaseInstrument, [b'-113,"Old error"\n'])

    def fail():
        raise TimeoutError("Error query timed out")

    monkeypatch.setattr(instrument, "_query_error_queue_once", fail)
    with pytest.raises(TimeoutError, match="Error query timed out"):
        instrument.reset()
    assert instrument.auto_check_errors
    assert instrument.transport._status_error_mask == 4
    assert b"*RST\n" not in resource.writes


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
