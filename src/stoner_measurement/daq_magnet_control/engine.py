"""Application-scoped NI-DAQmx magnet control and operation tracking."""

from __future__ import annotations

import logging
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from operator import attrgetter
from queue import Empty, Queue
from threading import Condition, Event, Lock, Thread
from time import monotonic
from uuid import uuid4

import numpy as np
from qtpy.QtCore import QObject, Signal

from stoner_measurement.core.run_operations import RunCancelled, RunOperations
from stoner_measurement.instruments.daq_magnet_backend import (
    DaqMagnetBackend,
    NidaqmxMagnetBackend,
    SimulatedMagnetBackend,
    magnet_resources,
)
from stoner_measurement.instruments.daq_magnet_profile import FieldSegment, MagnetProfile
from stoner_measurement.instruments.daq_reservations import DAQ_RESERVATIONS, DaqReservations

logger = logging.getLogger(__name__)


class FieldOperationState(StrEnum):
    """Observable stages of a field operation."""

    QUEUED = "queued"
    GENERATING = "generating"
    SETTLING = "settling"
    STOPPING = "stopping"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    UNSETTLED = "unsettled"
    FAULT = "fault"


class FieldSettleTimeout(TimeoutError):
    """The output is verified, but the field failed to settle before its deadline."""


@dataclass(frozen=True)
class FieldSample:
    """A timestamped field and supply observation from one DAQ sample."""

    operation_id: str | None
    index: int
    segment: int
    monotonic_time: float
    timestamp: datetime
    demand: float
    output_voltage: float
    field: float
    supply_current: float
    supply_voltage: float
    source: str
    raw_volts: tuple[float, ...]
    clock: str


@dataclass(frozen=True)
class DaqMagnetState:
    """Cached controller state for a provider panel, monitor, or display."""

    connection: str = "disconnected"
    sample: FieldSample | None = None
    owner: str | None = None
    phase: FieldOperationState | None = None
    output_confirmed: bool = False
    message: str = ""


class FieldOperation:
    """A thread-safe cancellation handle with samples retained for association."""

    def __init__(self, owner: str, run: RunOperations | None) -> None:
        self.operation_id = uuid4().hex
        self.owner = owner
        self.run = run
        self.cancelled = Event()
        self._terminal = Event()
        self._changed = Condition()
        self._samples: list[FieldSample] = []
        self.state = FieldOperationState.QUEUED
        self.error: BaseException | None = None

    def __repr__(self) -> str:
        return f"FieldOperation({self.operation_id}, {self.state.value})"

    def request_cancel(self) -> None:
        """Wake the provider's worker without invoking the DAQ driver."""
        self.cancelled.set()
        with self._changed:
            self._changed.notify_all()

    def wait_terminal(self, timeout: float) -> bool:
        """Wait for output verification or handover to fault recovery."""
        return self._terminal.wait(timeout)

    @property
    def terminal(self) -> bool:
        """Return whether the operation has finished its hardware cleanup."""
        return self._terminal.is_set()

    def result(self, timeout: float | None = None) -> FieldSample:
        """Return the final sample or raise the operation's terminal error."""
        if not self._terminal.wait(timeout):
            raise TimeoutError("DAQ field operation has not completed.")
        if self.error is not None:
            raise self.error
        return self._samples[-1]

    def samples(self, start: float = -np.inf, end: float = np.inf) -> tuple[FieldSample, ...]:
        """Return samples with host monotonic timestamps in the closed interval."""
        with self._changed:
            key = attrgetter("monotonic_time")
            first = bisect_left(self._samples, start, key=key)
            last = bisect_right(self._samples, end, key=key)
            return tuple(self._samples[first:last])

    def next_sample(self, after: float, timeout: float) -> FieldSample | None:
        """Wait for the next sample after a host time, or for operation completion."""
        with self._changed:
            index = bisect_right(self._samples, after, key=lambda sample: sample.monotonic_time)
            self._changed.wait_for(
                lambda: len(self._samples) > index or self.terminal or self.cancelled.is_set(),
                timeout,
            )
            if self.cancelled.is_set():
                raise RunCancelled("DAQ field operation cancelled.")
            if len(self._samples) > index:
                return self._samples[index]
            if self.error is not None:
                raise self.error
            return None

    def _append(self, sample: FieldSample) -> None:
        with self._changed:
            self._samples.append(sample)
            self._changed.notify_all()

    def _finish(self, state: FieldOperationState, error: BaseException | None = None) -> None:
        with self._changed:
            self.state = state
            self.error = error
            self._terminal.set()
            self._changed.notify_all()
        if self.run is not None:
            self.run.retire(self)


class DaqMagnetPublisher(QObject):
    """Notifications delivered to Qt receivers on their owning thread."""

    updated = Signal(object)
    activity = Signal()


class DaqMagnetService:
    """Own DAQ tasks and field output for one configured magnet instance."""

    def __init__(
        self,
        profile: MagnetProfile,
        backend: DaqMagnetBackend | None = None,
        *,
        reservations: DaqReservations = DAQ_RESERVATIONS,
    ) -> None:
        self.profile = profile
        backend_type = (
            NidaqmxMagnetBackend if profile.backend == "nidaqmx" else SimulatedMagnetBackend
        )
        self._backend = backend if backend is not None else backend_type(profile)
        self._resolve_profile = profile.needs_resolution
        self._reservations = reservations
        self._lease = None
        self._state = DaqMagnetState()
        self._polarity = 1
        self._held_voltage: float | None = None
        self.publisher = DaqMagnetPublisher()
        self._lock = Lock()
        self._jobs: Queue = Queue()
        self._closed = False
        self._active: FieldOperation | None = None
        self._thread = Thread(target=self._worker, name=f"DAQ magnet {profile.output}", daemon=True)
        self._thread.start()

    @property
    def state(self) -> DaqMagnetState:
        """Return the last published state without accessing hardware."""
        return self._state

    @property
    def is_safe(self) -> bool:
        """Return whether fresh verified readback confirms the configured safe field."""
        state = self.state
        return (
            state.connection == "connected"
            and state.output_confirmed
            and state.owner is None
            and state.sample is not None
            and monotonic() - state.sample.monotonic_time <= self.profile.max_sample_age
            and abs(state.sample.field - self.profile.safe_field) <= self.profile.settle_tolerance
        )

    def _publish(self, **updates) -> None:
        self._state = replace(self._state, **updates)
        self.publisher.updated.emit(self._state)

    def _submit(self, work) -> Future:
        with self._lock:
            if self._closed:
                raise RuntimeError("The DAQ magnet service has shut down.")
            result = Future()
            self._jobs.put((work, result))
            return result

    def _worker(self) -> None:
        while True:
            try:
                job = self._jobs.get(timeout=min(0.1, self.profile.max_sample_age / 2))
            except Empty:
                self._poll()
                continue
            if job is None:
                return
            work, result = job
            if not result.set_running_or_notify_cancel():
                continue
            try:
                result.set_result(work())
            except BaseException as error:
                result.set_exception(error)

    def _poll(self) -> None:
        if self.state.connection == "connected":
            try:
                sample = self._sample_idle()
                self._check_held_voltage(sample)
                self._publish(sample=sample)
                self.publisher.activity.emit()
            except Exception as error:
                self._fault(error)

    def connect(self) -> Future:
        """Request passive connection; no field output is written at startup."""
        return self._submit(self._connect)

    def _connect(self) -> None:
        if self.state.connection == "connected":
            return
        if self._lease is not None:
            raise RuntimeError("Recover and verify the existing DAQ output before reconnecting.")
        self._publish(connection="connecting", message="")
        try:
            if self._resolve_profile:
                self.profile = self._backend.resolve_profile()
            self._lease = self._reservations.acquire(
                f"DAQ magnet {self.profile.output}", magnet_resources(self.profile)
            )
            self._backend.open()
            sample = self._sample_idle()
        except Exception as error:
            try:
                self._close_tasks()
            finally:
                self._fault(error)
            raise
        self._held_voltage = sample.output_voltage
        self._publish(connection="connected", sample=sample, output_confirmed=True)

    def _close_tasks(self) -> None:
        if self._lease is not None:
            self._backend.close()
            self._lease.release()
            self._lease = None

    def disconnect(self) -> Future:
        """Stop current work and release tasks after confirming the held output."""
        self.stop()
        return self._submit(self._disconnect)

    def _disconnect(self) -> None:
        if self._lease is not None:
            if self.state.connection == "error":
                raise RuntimeError("Recover the uncertain DAQ output before disconnecting.")
            try:
                self._verify_hold(self._held_voltage)
                self._close_tasks()
            except Exception as error:
                self._fault(error)
                raise
        self._held_voltage = None
        self._publish(connection="disconnected", output_confirmed=False)

    def recover(self) -> Future:
        """Verify supplies and contacts before clearing a latched fault."""
        return self._submit(self._recover)

    def _recover(self) -> None:
        if self._lease is None:
            self._connect()
            return
        try:
            sample = self._verify_hold()
        except Exception as error:
            self._fault(error)
            raise
        self._held_voltage = sample.output_voltage
        self._publish(connection="connected", sample=sample, message="", output_confirmed=True)

    def stop(self) -> None:
        """Request cancellation of the active field operation, if any."""
        with self._lock:
            operation = self._active
        if operation is not None:
            operation.request_cancel()

    def shutdown(self) -> None:
        """Cancel work and close the worker within a bounded deadline."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            operation = self._active
            result = Future()
            self._jobs.put((self._close_for_exit, result))
            self._jobs.put(None)
        if operation is not None:
            operation.request_cancel()
        self._thread.join(timeout=6.0)
        if self._thread.is_alive():
            raise TimeoutError("DAQ magnet worker did not stop during shutdown.")
        result.result()

    def _close_for_exit(self) -> None:
        if self._lease is not None and self.state.connection == "error":
            self._backend.close()
            raise RuntimeError("DAQ output remains unverified; the reservation has been retained.")
        self._disconnect()

    def make_safe(self) -> None:
        """Cancel active work and ramp to the profile's configured safe field."""
        with self._lock:
            active = self._active
        if active is not None:
            active.request_cancel()
            if not active.wait_terminal(5.0):
                raise TimeoutError("Active field operation did not stop before Make Safe.")
        if self.state.connection == "disconnected" or self.is_safe:
            return
        operation = self.begin(
            (FieldSegment(self.profile.safe_field, self.profile.maximum_rate),),
            owner="Make Safe",
            settle_timeout=30.0,
        )
        try:
            operation.result(35.0)
        finally:
            if not operation.terminal:
                operation.request_cancel()

    def begin(
        self,
        recipe: Sequence[FieldSegment],
        *,
        run: RunOperations | None = None,
        owner: str = "Manual",
        settle_timeout: float = 30.0,
    ) -> FieldOperation:
        """Acquire exclusive write ownership and enqueue an asynchronous field operation."""
        recipe = tuple(recipe)
        if not recipe or not 0 < settle_timeout < np.inf:
            raise ValueError("A field recipe and finite positive settling timeout are required.")
        operation = FieldOperation(run.run_id if run is not None else owner, run)
        with self._lock:
            if self._closed or self.state.connection != "connected":
                raise RuntimeError(
                    "Connect and verify the DAQ magnet before starting an operation."
                )
            if self._active is not None:
                raise RuntimeError(f"The DAQ field is owned by {self._active.owner}.")
            for segment in recipe:
                self.profile.command_voltage(segment.target)
                if not 0 < segment.rate <= self.profile.maximum_rate:
                    raise ValueError("Requested field slew rate exceeds the profile limits.")
            if run is not None:
                run.register(operation, pausable=False)
            self._active = operation
            try:
                self._jobs.put((lambda: self._execute(operation, recipe, settle_timeout), Future()))
            except BaseException as error:
                self._active = None
                operation._finish(FieldOperationState.CANCELLED, error)
                raise
        return operation

    def _sample_idle(self) -> FieldSample:
        raw = self._backend.read()
        permitted, polarity = self._backend.contacts()
        if not permitted:
            raise RuntimeError("The field supply or reversing unit withdrew hardware permission.")
        self._polarity = polarity
        volts = self.profile.feedback.value(raw[0])
        demand = self.profile.demand_from_voltage(volts, polarity)
        return self._decode(
            raw, operation=None, index=-1, segment=-1, demand=demand, sampled=monotonic()
        )

    def _decode(
        self,
        raw,
        *,
        operation,
        index,
        segment,
        demand,
        sampled,
        timestamp=None,
        clock="host polling",
    ) -> FieldSample:
        profile = self.profile
        raw = tuple(float(value) for value in raw)
        values = dict(zip(profile.inputs, raw, strict=True))
        current = (
            profile.current.value(values[profile.current]) if profile.current else float("nan")
        )
        voltage = (
            profile.voltage.value(values[profile.voltage]) if profile.voltage else float("nan")
        )
        if profile.field:
            field = profile.field.value(values[profile.field])
            source = "measured"
        else:
            field = profile.field_from_current(current)
            source = "coil-current estimate"
        low, high = profile.field_limits
        if not low - profile.settle_tolerance <= field <= high + profile.settle_tolerance:
            raise RuntimeError(f"Measured field {field:g} T is outside the profile limits.")
        return FieldSample(
            operation.operation_id if operation else None,
            index,
            segment,
            sampled,
            timestamp or datetime.now(UTC),
            demand,
            profile.feedback.value(raw[0]),
            field,
            current,
            voltage,
            source,
            raw,
            clock,
        )

    def _fault(self, error: BaseException) -> None:
        logger.error("DAQ magnet %s: %s", self.profile.output, error)
        self._publish(connection="error", output_confirmed=False, message=str(error))

    def _verify_hold(self, expected: float | None = None) -> FieldSample:
        first = self._sample_idle()
        second = self._sample_idle()
        check = first.output_voltage if expected is None else expected
        if abs(second.output_voltage - check) > self.profile.feedback_tolerance:
            raise RuntimeError(
                "Programming output could not be confirmed after stopping DAQ generation."
            )
        return second

    def _check_held_voltage(self, sample: FieldSample) -> None:
        if (
            self._held_voltage is not None
            and abs(sample.output_voltage - self._held_voltage) > self.profile.feedback_tolerance
        ):
            raise RuntimeError("The programming output changed while it was supposed to be held.")

    def _execute(
        self, operation: FieldOperation, recipe: tuple[FieldSegment, ...], timeout: float
    ) -> None:
        terminal = FieldOperationState.COMPLETE
        failure = None
        confirmed = False
        try:
            self._check_cancel(operation)
            self._phase(operation, FieldOperationState.GENERATING)
            initial = self._sample_idle()
            self._check_held_voltage(initial)
            start = initial.demand
            self._generate(operation, start, recipe)
            self._phase(operation, FieldOperationState.SETTLING)
            target = recipe[-1].target
            self._held_voltage = self._verify_hold(
                self.profile.command_voltage(target)
            ).output_voltage
            confirmed = True
            self._settle(operation, target, timeout)
        except FieldSettleTimeout as error:
            terminal, failure = FieldOperationState.UNSETTLED, error
        except RunCancelled as error:
            terminal, failure = FieldOperationState.CANCELLED, error
            self._phase(operation, FieldOperationState.STOPPING)
            try:
                sample = self._verify_hold()
                self._held_voltage = sample.output_voltage
                self._publish(sample=sample)
                confirmed = True
            except Exception as fault:
                terminal, failure = FieldOperationState.FAULT, fault
                self._fault(fault)
        except Exception as error:
            terminal, failure = FieldOperationState.FAULT, error
            confirmed = False
            self._fault(error)
        finally:
            with self._lock:
                self._active = None
            self._publish(
                owner=None,
                phase=terminal,
                output_confirmed=confirmed,
                message=str(failure) if failure is not None else "",
            )
            operation._finish(terminal, failure)

    def _phase(self, operation: FieldOperation, phase: FieldOperationState) -> None:
        operation.state = phase
        self._publish(owner=operation.owner, phase=phase, output_confirmed=False)

    @staticmethod
    def _check_cancel(operation: FieldOperation) -> None:
        if operation.cancelled.is_set():
            raise RunCancelled("DAQ field operation cancelled.")

    def _generate(
        self, operation: FieldOperation, start: float, recipe: tuple[FieldSegment, ...]
    ) -> None:
        demands, stages = self.profile.segments(start, recipe)
        if self.profile.reversal is None:
            self._generate_block(operation, demands, stages)
            return
        self._generate_reversing(operation, start, recipe)

    def _generate_block(
        self, operation: FieldOperation, demands: np.ndarray, stages: np.ndarray, offset: int = 0
    ) -> None:
        volts = np.asarray([self.profile.command_voltage(field) for field in demands])
        clock = self.profile.sample_clock or f"/{self.profile.output.split('/')[0]}/ao/SampleClock"
        utc_anchor = datetime.now(UTC)
        time_anchor = monotonic()
        from contextlib import closing

        with closing(self._backend.waveform(volts, operation.cancelled)) as waveform:
            for base, started, raw in waveform:
                permitted, polarity = self._backend.contacts()
                if not permitted or polarity != self._polarity:
                    raise RuntimeError(
                        "Reversal permission or position changed during a field waveform."
                    )
                for idx, voltages in enumerate(raw, base):
                    sampled = started + idx / self.profile.sample_rate
                    sample = self._decode(
                        voltages,
                        operation=operation,
                        index=idx + offset,
                        segment=int(stages[idx]),
                        demand=float(demands[idx]),
                        sampled=sampled,
                        timestamp=utc_anchor + timedelta(seconds=sampled - time_anchor),
                        clock=clock,
                    )
                    operation._append(sample)
                self._publish(sample=sample)
                self.publisher.activity.emit()
        self._check_cancel(operation)

    def _generate_reversing(self, operation, start, recipe) -> None:
        offset = 0
        for stage, segment in enumerate(recipe):
            polarity = self._polarity if segment.target == 0 else (1 if segment.target > 0 else -1)
            targets = [segment.target] if polarity == self._polarity else [0.0, segment.target]
            for target in targets:
                if start == 0 and target != 0 and polarity != self._polarity:
                    self._reverse(polarity, operation)
                demands, _ = self.profile.segments(start, (FieldSegment(target, segment.rate),))
                indices = np.full(len(demands), -1 if target == 0 and len(targets) > 1 else stage)
                self._generate_block(operation, demands, indices, offset)
                offset += len(demands)
                start = target

    def _reverse(self, polarity: int, operation: FieldOperation) -> None:
        reversal = self.profile.reversal
        deadline = monotonic() + reversal.settle_seconds
        while True:
            self._check_cancel(operation)
            sample = self._verify_hold(self.profile.command_voltage(0.0))
            if (
                abs(sample.field) <= self.profile.settle_tolerance
                and abs(sample.supply_current) <= reversal.max_switch_current
            ):
                break
            if monotonic() >= deadline:
                raise RuntimeError(
                    "Could not verify the zero-field and current conditions for reversal."
                )
            operation.cancelled.wait(0.02)
        try:
            self._backend.switch(polarity, operation.cancelled)
        except RunCancelled as error:
            raise RuntimeError(
                "Reversal was interrupted before its position was confirmed."
            ) from error
        deadline = monotonic() + reversal.settle_seconds
        while True:
            if operation.cancelled.is_set():
                raise RuntimeError("Reversal was interrupted before its position was confirmed.")
            permitted, confirmed = self._backend.contacts()
            if not permitted:
                raise RuntimeError("Reversal permission was withdrawn before confirmation.")
            if confirmed == polarity:
                self._polarity = confirmed
                return
            if monotonic() >= deadline:
                raise RuntimeError("The reversing unit did not confirm its requested position.")
            operation.cancelled.wait(0.02)

    def _settle(self, operation: FieldOperation, target: float, timeout: float) -> None:
        deadline = monotonic() + timeout
        stable_since = None
        while True:
            self._check_cancel(operation)
            sample = replace(
                self._sample_idle(), operation_id=operation.operation_id, demand=target
            )
            self._check_held_voltage(sample)
            operation._append(sample)
            self._publish(sample=sample)
            now = sample.monotonic_time
            if abs(sample.field - target) <= self.profile.settle_tolerance:
                stable_since = now if stable_since is None else stable_since
                if now - stable_since >= self.profile.settle_dwell:
                    return
            else:
                stable_since = None
            if now >= deadline:
                raise FieldSettleTimeout(
                    "The DAQ field did not settle before the configured deadline."
                )
            operation.cancelled.wait(min(0.02, self.profile.max_sample_age / 2))
