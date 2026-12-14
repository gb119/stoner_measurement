"""NI-DAQmx tasks and a simulator for a single-axis magnet supply."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack
from threading import Event
from time import monotonic
from typing import Protocol

import numpy as np

from stoner_measurement.core.run_operations import RunCancelled
from stoner_measurement.instruments.daq_magnet_profile import MagnetProfile, Reversal
from stoner_measurement.instruments.daq_reservations import DaqResource


class DaqMagnetBackend(Protocol):
    """All methods run on the owning magnet worker."""

    def open(self) -> None:
        """Open the backend's channels."""

    def close(self) -> None:
        """Release the backend's resources."""

    def read(self) -> tuple[float, ...]:
        """Read the configured inputs in channel order."""
        ...

    def contacts(self) -> tuple[bool, int]:
        """Read the reversal permission and polarity position."""
        ...

    def switch(self, polarity: int, cancelled: Event) -> None:
        """Switch polarity and verify its position."""

    def waveform(
        self, volts: np.ndarray, cancelled: Event
    ) -> Iterator[tuple[int, float, np.ndarray]]:
        """Generate the demand waveform and yield synchronised readback batches."""
        ...


def magnet_resources(profile: MagnetProfile) -> tuple[DaqResource, ...]:
    """Describe the channels, timing engines and clock routes held by a magnet."""
    output = DaqResource.physical(profile.output)
    inputs = tuple(DaqResource.physical(item.channel) for item in profile.inputs)
    resources = {output, *inputs, DaqResource(output.device, "timing", "ao")}
    resources.update(DaqResource(item.device, "timing", "ai") for item in inputs)
    clock = profile.sample_clock or f"/{profile.output.split('/')[0]}/ao/SampleClock"
    resources.add(DaqResource.route(clock))
    if profile.reversal is not None:
        reversal = profile.reversal
        lines = (reversal.output, reversal.permission, reversal.position, reversal.negative_output)
        resources.update(DaqResource.physical(line) for line in lines if line is not None)
    return tuple(resources)


class SimulatedMagnetBackend:
    """Apply timed samples with deterministic calibration and simulated contacts."""

    def __init__(self, profile: MagnetProfile) -> None:
        self.profile = profile
        self.command = profile.voltage_offset
        self.permitted = True
        self.polarity = 1
        self.field_offset = 0.0

    def open(self) -> None:
        """The simulated supply retains its last programming voltage."""

    def close(self) -> None:
        """Retain the simulated programming voltage on disconnect."""

    def read(self) -> tuple[float, ...]:
        profile = self.profile
        field = profile.demand_from_voltage(self.command, self.polarity)
        current = field / profile.tesla_per_amp if profile.tesla_per_amp else field
        readings = (
            (profile.feedback, self.command),
            (profile.field, field + self.field_offset),
            (profile.current, current),
            (profile.voltage, current),
        )
        return tuple(
            (value - channel.offset) / channel.gain for channel, value in readings if channel
        )

    def contacts(self) -> tuple[bool, int]:
        return self.permitted, self.polarity

    def switch(self, polarity: int, cancelled: Event) -> None:
        if cancelled.is_set():
            raise RunCancelled("Polarity transition cancelled.")
        if not self.permitted:
            raise RuntimeError("Simulated polarity permission withdrawn.")
        self.polarity = polarity

    def waveform(
        self, volts: np.ndarray, cancelled: Event
    ) -> Iterator[tuple[int, float, np.ndarray]]:
        """Generate at the configured rate regardless of sequence child execution."""
        rate = self.profile.sample_rate
        started = monotonic()
        for index, command in enumerate(volts):
            deadline = started + index / rate
            # A Windows timed wait can return before the monotonic clock reaches its deadline.
            while (remaining := deadline - monotonic()) > 0:
                if cancelled.wait(remaining):
                    break
            if cancelled.is_set():
                raise RunCancelled("Field generation cancelled.")
            self.command = float(command)
            yield index, started, np.asarray([self.read()], dtype=float)


class NidaqmxMagnetBackend:
    """Own finite AO-master and clocked AI tasks for a verified NI profile."""

    def __init__(self, profile: MagnetProfile) -> None:
        self.profile = profile
        self._input = None
        self._digital_input = None
        self._stack = ExitStack()

    def open(self) -> None:
        """Open passive readback tasks without writing an output."""
        import nidaqmx
        from nidaqmx import constants

        self._ni = nidaqmx
        self._constants = constants
        with ExitStack() as stack:
            digital = None
            if self.profile.reversal:
                digital = stack.enter_context(self._ni.Task())
                digital.di_channels.add_di_chan(self.profile.reversal.permission)
                digital.di_channels.add_di_chan(self.profile.reversal.position)
            self._input, self._digital_input = self._new_input(), digital
            self._stack = stack.pop_all()

    def close(self) -> None:
        """Close owned tasks after operation cleanup and output verification."""
        try:
            self._close_input()
        finally:
            self._stack.close()
            self._digital_input = None

    def _close_input(self) -> None:
        if self._input is not None:
            self._input.close()
            self._input = None

    def _new_input(self):
        with ExitStack() as stack:
            task = stack.enter_context(self._ni.Task())
            for item in self.profile.inputs:
                task.ai_channels.add_ai_voltage_chan(
                    item.channel,
                    min_val=item.limits[0],
                    max_val=item.limits[1],
                    terminal_config=getattr(self._constants.TerminalConfiguration, item.terminal),
                )
            stack.pop_all()
        return task

    def read(self) -> tuple[float, ...]:
        if self._input is None:
            self._input = self._new_input()
        values = self._input.read(timeout=0.2)
        return tuple(float(value) for value in np.atleast_1d(values))

    def contacts(self) -> tuple[bool, int]:
        reversal = self.profile.reversal
        if reversal is None:
            return True, 1
        permission, position = self._digital_input.read(timeout=0.2)
        return (
            permission == reversal.permission_level,
            1 if position == reversal.positive_feedback else -1,
        )

    def switch(self, polarity: int, cancelled: Event) -> None:
        reversal = self.profile.reversal
        if reversal is None:
            raise RuntimeError("This profile has no reversing output.")
        line = (
            reversal.output
            if polarity > 0 or reversal.negative_output is None
            else reversal.negative_output
        )
        with self._ni.Task() as task:
            task.do_channels.add_do_chan(
                line, line_grouping=self._constants.LineGrouping.CHAN_PER_LINE
            )
            if cancelled.is_set():
                raise RunCancelled("Polarity transition cancelled before switching.")
            if reversal.negative_output is None:
                task.write(reversal.positive_level == (polarity > 0), timeout=0.2)
            else:
                self._pulse(task, reversal, cancelled)

    @staticmethod
    def _pulse(task, reversal: Reversal, cancelled: Event) -> None:
        try:
            task.write(reversal.positive_level, timeout=0.2)
            if cancelled.wait(reversal.pulse_seconds):
                raise RunCancelled("Polarity pulse cancelled.")
        finally:
            task.write(not reversal.positive_level, timeout=0.2)

    def waveform(
        self, volts: np.ndarray, cancelled: Event
    ) -> Iterator[tuple[int, float, np.ndarray]]:
        """Arm field acquisition before starting the AO sample clock."""
        self._close_input()
        profile = self.profile
        with self._new_input() as inputs, self._ni.Task() as output:
            output.ao_channels.add_ao_voltage_chan(
                profile.output, min_val=profile.output_limits[0], max_val=profile.output_limits[1]
            )
            clock = profile.sample_clock or f"/{profile.output.split('/')[0]}/ao/SampleClock"
            mode = self._constants.AcquisitionType.FINITE
            count = len(volts)
            output.timing.cfg_samp_clk_timing(
                profile.sample_rate, sample_mode=mode, samps_per_chan=count
            )
            inputs.timing.cfg_samp_clk_timing(
                profile.sample_rate, source=clock, sample_mode=mode, samps_per_chan=count
            )
            verify = self._constants.TaskMode.TASK_VERIFY
            inputs.control(verify)
            output.control(verify)
            output.out_stream.regen_mode = self._constants.RegenerationMode.DONT_ALLOW_REGENERATION
            inputs.control(self._constants.TaskMode.TASK_COMMIT)
            output.control(self._constants.TaskMode.TASK_COMMIT)
            output.write(volts.tolist(), auto_start=False, timeout=0.2)
            complete = False
            try:
                if cancelled.is_set():
                    raise RunCancelled("Field generation cancelled before arming.")
                inputs.start()
                started = monotonic()
                output.start()
                yield from self._read_waveform(inputs, count, started, cancelled)
                output.wait_until_done(timeout=0.2)
                complete = True
            finally:
                self._finish_tasks(output, inputs, complete)

    def _read_waveform(self, inputs, count, started, cancelled):
        deadline = started + count / self.profile.sample_rate + 2.0
        index = 0
        while index < count:
            if cancelled.is_set():
                raise RunCancelled("Field generation cancelled.")
            available = min(int(inputs.in_stream.avail_samp_per_chan), count - index, 4096)
            if available:
                values = (
                    np.asarray(inputs.read(available, timeout=0.2))
                    .reshape(len(self.profile.inputs), available)
                    .T
                )
                yield index, started, values
                index += len(values)
            elif monotonic() >= deadline:
                raise TimeoutError("The DAQ magnet sample clock stopped or did not start.")
            else:
                cancelled.wait(0.01)

    def _finish_tasks(self, output, inputs, complete):
        errors = []
        for task in (output, inputs):
            try:
                if complete:
                    task.stop()
                else:
                    task.control(self._constants.TaskMode.TASK_ABORT)
            except Exception as error:
                errors.append(error)
        if errors:
            raise ExceptionGroup("Could not confirm DAQ task stop", errors)
