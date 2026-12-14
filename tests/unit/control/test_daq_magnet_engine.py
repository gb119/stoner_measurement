"""Simulator-backed tests for DAQ magnet ownership and output verification."""

from dataclasses import replace
from threading import Event

import numpy as np
import pytest

from stoner_measurement.core.run_operations import RunCancelled, RunOperations
from stoner_measurement.daq_magnet_control.engine import DaqMagnetService, FieldOperationState
from stoner_measurement.instruments import daq_magnet_backend
from stoner_measurement.instruments.daq_magnet_backend import SimulatedMagnetBackend
from stoner_measurement.instruments.daq_magnet_profile import (
    AnalogueInput,
    FieldSegment,
    MagnetProfile,
    Reversal,
)
from stoner_measurement.instruments.daq_reservations import (
    DaqReservations,
    DaqResource,
    DaqResourceBusy,
)


def test_simulated_waveform_waits_until_each_sample_timestamp(monkeypatch):
    class EarlyTimer(Event):
        now = 0.0

        def wait(self, timeout=None):
            if timeout is None:
                return super().wait()
            self.now += min(timeout, 0.06)
            return self.is_set()

    timer = EarlyTimer()
    monkeypatch.setattr(daq_magnet_backend, "monotonic", lambda: timer.now)
    profile = MagnetProfile.from_settings({"sample_rate": 10.0})
    backend = SimulatedMagnetBackend(profile)

    for index, started, _ in backend.waveform(np.zeros(3), timer):
        assert timer.now >= started + index / profile.sample_rate


def test_duplicate_daq_plans_fail_atomically_and_allow_disjoint_devices():
    broker = DaqReservations()
    original = broker.acquire(
        "field control",
        [
            DaqResource.physical("/Dev1/ao0"),
            DaqResource("dev1", "timing", "ao"),
            DaqResource.physical("dev1/port0"),
        ],
    )
    free = DaqResource.physical("dev2/ai0")
    for conflict in (
        DaqResource.physical("dev1/AO0"),
        DaqResource("dev1", "timing", "ao"),
        DaqResource.physical("Dev1/port0/line1"),
    ):
        with pytest.raises(DaqResourceBusy, match="field control"):
            broker.acquire("measurement", [free, conflict])
        broker.acquire("other measurement", [free]).release()
    original.release()
    broker.acquire("measurement", [DaqResource.physical("DEV1/ao0")]).release()


def test_cancelled_move_keeps_partial_samples_verifies_hold_and_can_restart(qapp):
    profile = MagnetProfile.from_settings({})
    started = Event()

    class Gate(SimulatedMagnetBackend):
        def waveform(self, volts, cancelled):
            if not started.is_set():
                yield next(super().waveform(volts, cancelled))
                started.set()
                assert cancelled.wait(2)
                raise RunCancelled()
            yield from super().waveform(volts, cancelled)

    service = DaqMagnetService(profile, Gate(profile))
    try:
        service.connect().result(2)
        run = RunOperations()
        operation = service.begin([FieldSegment(0.1, 0.5)], run=run)
        assert started.wait(2)
        assert not run.can_pause
        run.request_cancel()
        with pytest.raises(RunCancelled):
            operation.result(2)
        assert operation.state is FieldOperationState.CANCELLED
        assert operation.samples()
        assert service.state.output_confirmed
        assert run.can_pause
        following = service.begin([FieldSegment(0.025, 0.5)])
        assert following.result(2).field == pytest.approx(0.025)
        assert following.operation_id != operation.operation_id
    finally:
        service.shutdown()


def test_reversing_supply_checks_a_confirmed_transition(qapp):
    profile = replace(
        MagnetProfile.from_settings({}),
        current=AnalogueInput("SimulatedMagnet/ai2"),
        reversal=Reversal(
            "SimulatedMagnet/port0/line0",
            "SimulatedMagnet/port0/line1",
            "SimulatedMagnet/port0/line2",
            True,
            True,
            True,
            0.01,
            0.1,
        ),
    )
    profile.validate()

    class Relay(SimulatedMagnetBackend):
        refuse_reversal = False

        def switch(self, polarity, cancelled):
            assert self.command == pytest.approx(0)
            if not self.refuse_reversal:
                super().switch(polarity, cancelled)

    backend = Relay(profile)
    service = DaqMagnetService(profile, backend)
    try:
        service.connect().result(2)
        recipe = [FieldSegment(0.02, 0.5), FieldSegment(-0.02, 0.5)]
        assert service.begin(recipe).result(2).field == pytest.approx(-0.02)
        assert backend.polarity == -1
        backend.refuse_reversal = True
        faulted = service.begin([FieldSegment(0.02, 0.5)])
        with pytest.raises(RuntimeError, match="did not confirm"):
            faulted.result(2)
        assert not service.state.output_confirmed
        with pytest.raises(RuntimeError, match="Connect and verify"):
            service.begin([FieldSegment(0.02, 0.5)])
        service.recover().result(2)
        assert service.state.output_confirmed
    finally:
        service.shutdown()
