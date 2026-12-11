"""A read-only controller query gets one retry after a GPIB timeout."""

from collections import deque

import pytest
from pyvisa.constants import StatusCode
from pyvisa.errors import VisaIOError

from stoner_measurement.instruments.base_instrument import BaseInstrument
from stoner_measurement.instruments.errors import ReadTimeoutError, WriteTimeoutError
from stoner_measurement.instruments.oxford.ips120 import OxfordIPS120
from stoner_measurement.instruments.oxford.temperature_controllers import OxfordITC503
from stoner_measurement.instruments.protocol import ScpiProtocol
from stoner_measurement.instruments.simulated import SimulatedTemperatureController
from stoner_measurement.instruments.transport import GpibTransport
from stoner_measurement.instruments.transport import gpib_transport as gpib_module
from stoner_measurement.magnet_control.engine import MagnetControllerEngine
from stoner_measurement.plugins.state_sweep import (
    MagnetControllerSweepPlugin,
    TemperatureControllerSweepPlugin,
)
from stoner_measurement.temperature_control import engine as temperature_engine_module
from stoner_measurement.temperature_control.engine import TemperatureControllerEngine

_POLL_INTERVAL = 0.01


class _VisaResource:
    def __init__(self, status_reply, replies):
        self.status_reply = status_reply
        self.replies = replies
        self.pending = deque()
        self.fault_command = None
        self.read_errors = deque()
        self.write_faults = deque()
        self.partial_command = b""
        self.clear_count = 0
        self.cleared_replies = []
        self.commands = []
        self.now = 0.0
        self.ready_at = 0.0
        self.reply_at = 0.0
        self.first_writes_after_clear = []
        self.recovery_frames = deque()
        self._just_cleared = False
        self._reading_probe = False

    def write_raw(self, command):
        assert self.now >= self.ready_at, "The device is still processing Device Clear."
        assert not self.partial_command, "Partial input would corrupt the next command."
        assert not self.pending, "The next command would leave a stale reply queued."
        self.commands.append(command)
        self.reply_at = self.now
        if self._just_cleared:
            self.first_writes_after_clear.append(command)
        self._reading_probe = self._just_cleared and command == b"X\r"
        self._just_cleared = False
        if command == self.fault_command and self.write_faults:
            fault = self.write_faults.popleft()
            if fault == "send-timeout":
                self.partial_command = command[:-1]
                raise VisaIOError(StatusCode.error_timeout)
            if fault == "dropped-query":
                # VISA returns successfully but the device silently loses the command.
                return
            # The device has accepted the command but will miss the reply deadline.
            self.reply_at += 0.2
        self.pending.append(command)

    def advance_time(self, seconds):
        self.now += seconds

    def read_stb(self):
        return 16 if self.pending and self.now >= self.reply_at else 0

    def read_raw(self, _size):
        command = self.pending[0]
        if command == self.fault_command and self.read_errors:
            # Leave the original response in the device buffer after the VISA timeout.
            raise VisaIOError(self.read_errors.popleft())
        if self._reading_probe and self.recovery_frames:
            self.reply_at = self.now + 2 * _POLL_INTERVAL
            return self.recovery_frames.popleft()
        self.pending.popleft()
        if command == b"X\r":
            return self.status_reply
        if command.startswith((b"J", b"A")):
            return command[:1] + b"\r"
        return f"R{self.replies[command]:+g}\r".encode("ascii")

    def clear(self):
        self.clear_count += 1
        self.partial_command = b""
        self.cleared_replies.extend(self.pending)
        self.pending.clear()
        self._just_cleared = True
        self.ready_at = self.now + _POLL_INTERVAL


@pytest.fixture(params=["magnet", "temperature-primary", "temperature-secondary"])
def rig(request, monkeypatch, qapp):
    transport = GpibTransport(address=25, timeout=0.05, poll_time=_POLL_INTERVAL)
    if request.param == "magnet":
        driver = OxfordIPS120(transport)
        controller = MagnetControllerEngine()
        plugin = MagnetControllerSweepPlugin()
        resource = _VisaResource(
            b"X00A1C1H1M00P00\r",
            {b"R0\r": 1, b"R1\r": 0.1, b"R6\r": 0.5, b"R7\r": 0.25, b"R8\r": 1, b"R9\r": 0.05},
        )
        fault_command, sample_command, new_value = b"R7\r", b"R7\r", 0.5
    else:
        monkeypatch.setattr(temperature_engine_module, "load_temperature_controller_config", dict)
        driver = OxfordITC503(transport)
        controller = TemperatureControllerEngine()
        plugin = TemperatureControllerSweepPlugin()
        resource = _VisaResource(
            b"X0A3C1S0H1L0\r",
            {b"R0\r": 300, b"R1\r": 295, b"R2\r": 296, b"R3\r": 297, b"R5\r": 1, b"R7\r": 2},
        )
        fault_command, sample_command, new_value = b"R2\r", b"R1\r", 298.0

    monkeypatch.setattr(transport, "_resource", resource)
    monkeypatch.setattr(gpib_module, "perf_counter", lambda: resource.now)
    monkeypatch.setattr(gpib_module, "sleep", resource.advance_time)
    controller.set_polling_rate(0)
    session = controller
    try:
        if request.param == "temperature-secondary":
            controller.connect_instrument(SimulatedTemperatureController())
            session = controller.controller("secondary")
            plugin.controller_id = "secondary"
        monkeypatch.setattr(plugin, "_engine", lambda: session)
        with monkeypatch.context() as patch:
            patch.setattr(session, "_driver", driver)
            assert session.read_controller_state().engine_status.value == "polling"
            resource.replies[sample_command] = new_value
            resource.fault_command = fault_command
            yield controller, session, plugin, resource, new_value
    finally:
        controller.shutdown()


@pytest.mark.parametrize("refresh", [True, False], ids=["on-demand", "after-poll"])
@pytest.mark.parametrize("timeout_count", [1, 2])
@pytest.mark.parametrize("fault", ["reply-timeout", "late-reply", "dropped-query", "send-timeout"])
def test_sweep_sequence_retries_query_timeout(rig, engine, qtbot, refresh, timeout_count, fault):
    controller, session, plugin, resource, new_value = rig
    resource.commands.clear()
    if fault == "reply-timeout":
        resource.read_errors.extend([StatusCode.error_timeout] * timeout_count)
    else:
        resource.write_faults.extend([fault] * timeout_count)

    def sweep_point():
        value, _timestamp = plugin.read_sweep_sample(refresh=refresh)
        yield 0, value, 0, True

    plugin.sweep_generator = sweep_point()
    engine.add_plugin("sweep", plugin)
    plugin.engine_namespace.update(controller=controller, steps=[])
    finished, failures = [], []
    engine.script_finished.connect(lambda: finished.append(True))
    engine.script_failed.connect(failures.append)
    poll = "" if refresh else "controller.read_controller_state()\n"
    engine.run_script(f"{poll}if next(sweep):\n    steps.append(sweep.readback)\nsteps.append('after sweep')")
    qtbot.waitUntil(lambda: bool(finished or failures), timeout=5000)

    assert not resource.read_errors and not resource.write_faults
    assert resource.clear_count == timeout_count
    assert resource.first_writes_after_clear == [b"X\r"]
    assert resource.commands.count(resource.fault_command) == 2
    queued_reply = fault in {"reply-timeout", "late-reply"}
    assert resource.cleared_replies == ([resource.fault_command] * timeout_count if queued_reply else [])
    if timeout_count == 1:
        assert finished and not failures
        assert engine.namespace["steps"] == [new_value, "after sweep"]
        if isinstance(controller, TemperatureControllerEngine):
            assert [value for _timestamp, value in session._history["A"]] == [295.0, new_value]
    else:
        assert not finished and "is error" in failures[0].message
        assert engine.namespace["steps"] == []
    if session is not controller:
        assert controller.get_engine_state().controller_statuses["primary"].value == "polling"


@pytest.mark.parametrize("unrelated_count", [2, 3])
def test_evaluate_oxford_status_probe_before_retrying(rig, unrelated_count):
    _controller, session, _plugin, resource, _new_value = rig
    resource.commands.clear()
    resource.read_errors.append(StatusCode.error_timeout)
    resource.recovery_frames.extend([b"R+999\r", b"Xinvalid\r", b"H\r"][:unrelated_count])

    state = session.read_controller_state() or session.get_engine_state()

    assert resource.first_writes_after_clear == [b"X\r"]
    assert not resource.recovery_frames
    if unrelated_count == 2:
        assert state.engine_status.value == "polling"
        assert resource.commands.count(resource.fault_command) == 2
    else:
        assert state.engine_status.value == "error"
        assert resource.commands.count(resource.fault_command) == 1
        assert resource.clear_count == 2


def test_base_instrument_uses_transport_reset_without_probe(monkeypatch):
    transport = GpibTransport(address=25, poll_time=0)
    resource = _VisaResource(b"", {})
    resource.pending.append(b"stale\r")
    monkeypatch.setattr(transport, "_resource", resource)

    assert BaseInstrument(transport, ScpiProtocol()).recover_query_timeout()
    assert resource.cleared_replies == [b"stale\r"]
    assert resource.commands == []


@pytest.mark.parametrize("rig", ["magnet"], indirect=True)
def test_ramp_start_retries_read_only_heater_check(rig):
    controller, _session, _plugin, resource, _new_value = rig
    resource.fault_command = b"X\r"
    resource.read_errors.append(StatusCode.error_timeout)

    controller.ramp_to_field(0.5, require_heater_on=True)

    assert resource.cleared_replies == [b"X\r"]
    assert resource.commands[-2:] == [b"J0.5\r", b"A1\r"]
    assert resource.commands.count(b"A1\r") == 1


@pytest.mark.parametrize("rig", ["magnet"], indirect=True)
@pytest.mark.parametrize("expected", [ReadTimeoutError, WriteTimeoutError])
def test_ramp_start_timeout_does_not_replay_command(rig, expected):
    controller, _session, _plugin, resource, _new_value = rig
    resource.fault_command = b"A1\r"
    if expected is ReadTimeoutError:
        resource.read_errors.append(StatusCode.error_timeout)
    else:
        resource.write_faults.append("send-timeout")

    with pytest.raises(expected):
        controller.ramp_to_field(0.5, require_heater_on=True)

    assert resource.commands[-2:] == [b"J0.5\r", b"A1\r"]
    assert resource.commands.count(b"A1\r") == 1
    assert resource.clear_count == 0


@pytest.mark.parametrize("rig", ["magnet"], indirect=True)
def test_other_visa_read_error_is_not_retried(rig):
    controller, _session, _plugin, resource, _new_value = rig
    resource.commands.clear()
    resource.read_errors.append(StatusCode.error_io)

    assert controller.read_controller_state() is None
    assert controller.get_engine_state().engine_status.value == "error"
    assert resource.commands.count(resource.fault_command) == 1
    assert resource.cleared_replies == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
