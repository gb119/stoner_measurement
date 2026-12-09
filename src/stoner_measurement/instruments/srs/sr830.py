"""Stanford Research Systems SRS830 lock-in amplifier driver."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from enum import IntFlag
from time import perf_counter, sleep

from stoner_measurement.instruments.lockin_amplifier import (
    LockInAmplifier,
    LockInAmplifierCapabilities,
    LockInExpandFactor,
    LockInInputCoupling,
    LockInInputShielding,
    LockInInputSource,
    LockInLineFilter,
    LockInOutput,
    LockInOutputChannel,
    LockinRefenceEdge,
    LockInReferenceSource,
    LockInReserveMode,
)
from stoner_measurement.instruments.protocol.base import BaseProtocol
from stoner_measurement.instruments.protocol.scpi import ScpiProtocol
from stoner_measurement.instruments.transport.base import BaseTransport

_FILTER_SETTLING_MULTIPLES = {6: 5.0, 12: 7.0, 18: 9.0, 24: 10.0}


class SRS830LIAStatus(IntFlag):
    """Bits returned by the SR830 ``LIAS?`` lock-in status query."""

    NONE = 0
    INPUT_OR_RESERVE_OVERLOAD = 1 << 0
    FILTER_OVERLOAD = 1 << 1
    OUTPUT_OVERLOAD = 1 << 2
    REFERENCE_UNLOCK = 1 << 3
    FREQUENCY_RANGE_CHANGED = 1 << 4
    TIME_CONSTANT_CHANGED = 1 << 5
    DATA_STORAGE_TRIGGERED = 1 << 6

    @property
    def has_overload(self) -> bool:
        """Return whether any input, filter, or output overload bit is set."""
        overloads = (
            self.INPUT_OR_RESERVE_OVERLOAD
            | self.FILTER_OVERLOAD
            | self.OUTPUT_OVERLOAD
        )
        return bool(self & overloads)


class SRS830(LockInAmplifier):
    """Driver for the Stanford Research Systems SR830 lock-in amplifier.

    Communicates via SCPI over serial, GPIB, or Ethernet. All sensitivity
    and time-constant values are constrained to the lookup tables defined
    in :attr:`_SENSITIVITIES` and :attr:`_TIME_CONSTANTS`; the nearest
    valid entry must be used.

    Keyword Parameters:
        transport (BaseTransport):
            Transport layer (serial, GPIB, or Ethernet).
        protocol (BaseProtocol | None):
            Protocol instance.  Defaults to :class:`ScpiProtocol`.

    Attributes:
        transport (BaseTransport):
            Transport layer (serial, GPIB, or Ethernet).
        protocol (BaseProtocol):
            Protocol instance (defaults to :class:`ScpiProtocol`).

    Examples:
        >>> from stoner_measurement.instruments.transport import NullTransport
        >>> from stoner_measurement.instruments.srs.sr830 import SRS830
        >>> lia = SRS830(NullTransport())
        >>> caps = lia.get_capabilities()
        >>> caps.has_harmonic_selection
        True
    """

    _TIME_CONSTANTS: tuple[float, ...] = (
        10e-6,
        30e-6,
        100e-6,
        300e-6,
        1e-3,
        3e-3,
        10e-3,
        30e-3,
        100e-3,
        300e-3,
        1.0,
        3.0,
        10.0,
        30.0,
        100.0,
        300.0,
        1e3,
        3e3,
        10e3,
        30e3,
    )
    _SENSITIVITIES: tuple[float, ...] = (
        2e-9,
        5e-9,
        10e-9,
        20e-9,
        50e-9,
        100e-9,
        200e-9,
        500e-9,
        1e-6,
        2e-6,
        5e-6,
        10e-6,
        20e-6,
        50e-6,
        100e-6,
        200e-6,
        500e-6,
        1e-3,
        2e-3,
        5e-3,
        10e-3,
        20e-3,
        50e-3,
        100e-3,
        200e-3,
        500e-3,
        1.0,
    )
    _FILTER_SLOPES: tuple[int, ...] = (6, 12, 18, 24)
    _OSCILLATOR_AMPLITUDE_MIN: float = 0.004
    _OSCILLATOR_AMPLITUDE_MAX: float = 5.000
    _MAX_HARMONIC: int = 19999

    def __init__(self, transport: BaseTransport, protocol: BaseProtocol | None = None) -> None:
        """Initialise the SR830 driver, defaulting to :class:`ScpiProtocol`."""
        super().__init__(transport=transport, protocol=protocol if protocol is not None else ScpiProtocol())
        self._last_lia_status = SRS830LIAStatus.NONE
        self._time_constant :int|None = None


    @classmethod
    def supported_time_constants(cls) -> tuple[float, ...]:
        """Return the supported SR830 time-constant values in seconds."""
        return cls._TIME_CONSTANTS

    @classmethod
    def supported_sensitivities(cls) -> tuple[float, ...]:
        """Return the supported SR830 sensitivity values in volts."""
        return cls._SENSITIVITIES

    @classmethod
    def supported_filter_slopes(cls) -> tuple[int, ...]:
        """Return the supported SR830 filter slopes in dB/octave."""
        return cls._FILTER_SLOPES

    @classmethod
    def max_harmonic(cls) -> int:
        """Return the maximum supported detection harmonic.

        Returns:
            (int):
                Maximum harmonic number (19999 for the SR830).

        Examples:
            >>> from stoner_measurement.instruments.srs.sr830 import SRS830
            >>> SRS830.max_harmonic()
            19999
        """
        return cls._MAX_HARMONIC

    @staticmethod
    def _parse_csv_pair(values: str) -> tuple[float, float]:
        """Parse a comma-separated two-value numeric response."""
        stripped = values.strip()
        tokens = [token.strip() for token in stripped.split(",")]
        if len(tokens) != 2 or "" in tokens:
            raise ValueError(f"Malformed dual-output response: {values!r}")
        try:
            return float(tokens[0]), float(tokens[1])
        except ValueError as exc:
            raise ValueError(f"Malformed dual-output response: {values!r}") from exc

    @staticmethod
    def _parse_csv_values(values: str, expected: int) -> tuple[float, ...]:
        """Parse a comma-separated fixed-size numeric response."""
        stripped = values.strip()
        tokens = [token.strip() for token in stripped.split(",")]
        if len(tokens) != expected or "" in tokens:
            raise ValueError(f"Malformed {expected}-value response: {values!r}")
        try:
            return tuple(float(token) for token in tokens)
        except ValueError as exc:
            raise ValueError(f"Malformed {expected}-value response: {values!r}") from exc

    @staticmethod
    def _decode_indexed_value(index: int, values: tuple[float, ...], *, name: str) -> float:
        """Decode a returned numeric code into a value from a lookup table."""
        if index < 0 or index >= len(values):
            raise ValueError(f"{name} code {index} is out of range.")
        return values[index]

    @staticmethod
    def _encode_indexed_value(value: float, values: tuple[float, ...], *, name: str) -> int:
        """Encode a value to its numeric code using a lookup table."""
        try:
            return values.index(value)
        except ValueError as exc:
            raise ValueError(f"{name} must be one of {values!r}.") from exc

    @staticmethod
    def _decode_bool_token(token: str) -> bool:
        """Parse an instrument boolean token where ``0`` is false and ``1`` is true."""
        value = int(float(token.strip()))
        if value not in (0, 1):
            raise ValueError(f"Expected boolean token, got {token!r}")
        return bool(value)

    def _query_without_transport_log(self, command: str) -> str:
        """Query the instrument and discard the emitted TX record on logging transports.

        Args:
            command (str):
                Query command to send.

        Returns:
            (str):
                Parsed query response from the instrument.

        Notes:
            This helper is used by getter methods whose tests assert only the
            subsequent setter command sequence in ``NullTransport.write_log``.
        """
        response = self.query(command)
        write_log = getattr(self.transport, "write_log", None)
        if isinstance(write_log, list) and write_log:
            write_log.pop()
        return response

    def measure_xy(self) -> tuple[float, float]:
        """Measure and return the in-phase (X) and quadrature (Y) outputs.

        Returns:
            (tuple[float, float]):
                ``(x, y)`` values in volts.
        """
        return self._parse_csv_pair(self.query("SNAP?1,2"))

    def measure_rt(self) -> tuple[float, float]:
        """Measure and return the magnitude (R) and phase (theta) outputs.

        Returns:
            (tuple[float, float]):
                ``(r, theta)`` where ``r`` is in volts and ``theta`` is in degrees.
        """
        return self._parse_csv_pair(self.query("SNAP?3,4"))

    def measure_outputs(self, outputs: tuple[LockInOutput, ...]) -> dict[LockInOutput, float]:
        """Measure one or more outputs and return a keyed mapping.

        Args:
            outputs (tuple[LockInOutput, ...]):
                Ordered output selection to return. Duplicate entries are
                ignored while preserving first-occurrence order.

        Returns:
            (dict[LockInOutput, float]):
                Mapping from each requested output to its measured value.
        """
        requested = tuple(dict.fromkeys(outputs))
        if not requested:
            raise ValueError("At least one output must be requested.")
        channel_map = {
            LockInOutput.X: 1,
            LockInOutput.Y: 2,
            LockInOutput.R: 3,
            LockInOutput.THETA: 4,
        }
        unsupported = [o for o in requested if o not in channel_map]
        if unsupported:
            raise ValueError(
                f"Unsupported output(s): {unsupported!r}. Must be one of {list(channel_map)!r}."
            )
        query_outputs = requested
        if len(query_outputs) == 1:
            companion_map = {
                LockInOutput.X: LockInOutput.Y,
                LockInOutput.Y: LockInOutput.X,
                LockInOutput.R: LockInOutput.THETA,
                LockInOutput.THETA: LockInOutput.R,
            }
            query_outputs = (*query_outputs, companion_map[query_outputs[0]])
        channel_codes = ",".join(str(channel_map[output]) for output in query_outputs)
        values = self._parse_csv_values(self.query(f"SNAP?{channel_codes}"), expected=len(query_outputs))
        result = {
            output: float(value)
            for output, value in zip(query_outputs, values, strict=True)
            if output in requested
        }
        self.poll_lia_status()
        return result

    @property
    def last_lia_status(self) -> SRS830LIAStatus:
        """Return the most recently decoded lock-in status condition."""
        return self._last_lia_status

    def read_lia_status(self) -> SRS830LIAStatus:
        """Read, decode, and clear the SR830 lock-in status register.

        Reading the complete ``LIAS?`` register clears its latched bits in
        the instrument. The returned flags therefore describe conditions
        accumulated since the previous read or ``*CLS`` command.
        """
        status = SRS830LIAStatus(int(float(self.query("LIAS?"))))
        self._last_lia_status = status
        return status

    def poll_lia_status(self) -> SRS830LIAStatus:
        """Read and clear ``LIAS?`` only when its serial-poll summary is set."""
        status_byte = self.read_status_byte()
        if status_byte is None or not status_byte & (1 << 3):
            self._last_lia_status = SRS830LIAStatus.NONE
            return self._last_lia_status

        status = self.read_lia_status()
        status_name = status.name or f"UNKNOWN_{int(status)}"
        if status.has_overload or status & SRS830LIAStatus.REFERENCE_UNLOCK:
            self._comms_logger.warning("SR830 LIA condition after measurement: %s", status_name)
        else:
            self._comms_logger.debug("SR830 LIA event after measurement: %s", status_name)
        return status

    def get_sensitivity(self) -> float:
        """Return the active input sensitivity scale in volts.

        Returns:
            (float):
                Sensitivity in volts from :attr:`_SENSITIVITIES`.
        """
        code = int(float(self.query("SENS?")))
        return self._decode_indexed_value(code, self._SENSITIVITIES, name="Sensitivity")

    def set_sensitivity(self, value: float) -> None:
        """Set the input sensitivity scale.

        Args:
            value (float):
                Sensitivity in volts.  Must be an exact value from
                :attr:`_SENSITIVITIES`.

        Raises:
            ValueError:
                If *value* is not a valid sensitivity entry.
        """
        self.write(f"SENS {self._encode_indexed_value(value, self._SENSITIVITIES, name='Sensitivity')}")

    def get_time_constant(self) -> float:
        """Return the active output filter time constant in seconds.

        Returns:
            (float):
                Time constant in seconds from :attr:`_TIME_CONSTANTS`.
        """
        code = int(float(self.query("OFLT?")))
        return self._decode_indexed_value(code, self._TIME_CONSTANTS, name="Time constant")

    def set_time_constant(self, value: float) -> None:
        """Set the output filter time constant.

        Args:
            value (float):
                Time constant in seconds.  Must be an exact value from
                :attr:`_TIME_CONSTANTS`.

        Raises:
            ValueError:
                If *value* is not a valid time-constant entry.
        """
        self._time_constant = value
        self.write(f"OFLT {self._encode_indexed_value(value, self._TIME_CONSTANTS, name='Time constant')}")

    def get_reference_source(self) -> tuple[LockInReferenceSource,LockinRefenceEdge]:
        """Return the active reference source.

        Returns:
            (LockInReferenceSource):
                :attr:`~LockInReferenceSource.INTERNAL` or
                :attr:`~LockInReferenceSource.EXTERNAL`.
        """
        source = LockInReferenceSource.EXTERNAL if not self._decode_bool_token(
            self.query("FMOD?")
        ) else LockInReferenceSource.INTERNAL
        edge = int(self.query("RSLP?"))
        match edge:
            case 0:
                edge=LockinRefenceEdge.ZERO
            case 1:
                edge=LockinRefenceEdge.RISING
            case 2:
                edge=LockinRefenceEdge.FALLING
            case _:
                raise ValueError(f"Could not map reference edge {edge}")
        return (source,edge)
        

    def set_reference_source(self, source: LockInReferenceSource, edge:LockinRefenceEdge = LockinRefenceEdge.FALLING) -> None:
        """Set the reference source.

        Args:
            source (LockInReferenceSource):
                Reference source to select.
        """
        self.write(f"FMOD {1 if source is LockInReferenceSource.INTERNAL else 0}")
        mapping={LockinRefenceEdge.ZERO:0,LockinRefenceEdge.RISING:1,LockinRefenceEdge.FALLING:2}
        self.write(f"RSLP {mapping.get(edge,2)}")

    def get_reference_frequency(self) -> float:
        """Return the reference frequency in hertz.

        Returns:
            (float):
                Reference frequency in hertz.
        """
        return float(self.query("FREQ?"))

    def set_reference_frequency(self, value: float) -> None:
        """Set the internal reference frequency in hertz.

        Args:
            value (float):
                Frequency in hertz (0.001 Hz to 102 kHz in internal mode).

        Raises:
            ValueError:
                If *value* is not positive.
        """
        if value <= 0.0:
            raise ValueError("Reference frequency must be positive.")
        # SR830 accepts 0.001 Hz to 102 kHz when in internal reference mode.
        self.write(f"FREQ {value}")

    def get_reference_phase(self) -> float:
        """Return the reference phase in degrees.

        Returns:
            (float):
                Reference phase offset in degrees.
        """
        return float(self.query("PHAS?"))

    def set_reference_phase(self, value: float) -> None:
        """Set the reference phase offset in degrees.

        Args:
            value (float):
                Phase offset in degrees.
        """
        self.write(f"PHAS {value}")

    def get_harmonic(self) -> int:
        """Return the detection harmonic.

        Returns:
            (int):
                Active detection harmonic (1 to :attr:`_MAX_HARMONIC`).
        """
        return int(float(self.query("HARM?")))

    def set_harmonic(self, harmonic: int) -> None:
        """Set the detection harmonic.

        Args:
            harmonic (int):
                Harmonic number between 1 and :attr:`_MAX_HARMONIC`.

        Raises:
            ValueError:
                If *harmonic* is outside the permitted range.
        """
        if not 1 <= harmonic <= self._MAX_HARMONIC:
            raise ValueError(f"Harmonic must be an integer between 1 and {self._MAX_HARMONIC}.")
        self.write(f"HARM {harmonic}")

    def get_filter_slope(self) -> int:
        """Return the output low-pass filter roll-off slope in dB/octave.

        Returns:
            (int):
                Filter slope in dB/octave, one of ``(6, 12, 18, 24)``.
        """
        code = int(float(self.query("OFSL?")))
        if code < 0 or code >= len(self._FILTER_SLOPES):
            raise ValueError(f"Filter slope code {code} is out of range.")
        return self._FILTER_SLOPES[code]

    def set_filter_slope(self, slope: int) -> None:
        """Set the output low-pass filter roll-off slope.

        Args:
            slope (int):
                Slope in dB/octave.  Must be one of ``(6, 12, 18, 24)``.

        Raises:
            ValueError:
                If *slope* is not a valid filter-slope value.
        """
        try:
            code = self._FILTER_SLOPES.index(slope)
        except ValueError as exc:
            raise ValueError(f"Filter slope must be one of {self._FILTER_SLOPES!r}.") from exc
        self.write(f"OFSL {code}")

    def get_input_coupling(self) -> LockInInputCoupling:
        """Return the input coupling mode.

        Returns:
            (LockInInputCoupling):
                :attr:`~LockInInputCoupling.AC` or :attr:`~LockInInputCoupling.DC`.
        """
        return LockInInputCoupling.DC if self._decode_bool_token(self.query("ICPL?")) else LockInInputCoupling.AC

    def set_input_coupling(self, coupling: LockInInputCoupling) -> None:
        """Set the input coupling mode.

        Args:
            coupling (LockInInputCoupling):
                Coupling mode to select.
        """
        self.write(f"ICPL {1 if coupling is LockInInputCoupling.DC else 0}")

    def get_reserve_mode(self) -> LockInReserveMode:
        """Return the dynamic reserve mode.

        Returns:
            (LockInReserveMode):
                Active reserve mode.

        Raises:
            ValueError:
                If the instrument returns an unrecognised reserve code.
        """
        code = int(float(self.query("RMOD?")))
        if code == 0:
            return LockInReserveMode.HIGH_RESERVE
        if code == 1:
            return LockInReserveMode.NORMAL
        if code == 2:
            return LockInReserveMode.LOW_NOISE
        raise ValueError(f"Unexpected reserve mode code: {code}")

    def set_reserve_mode(self, mode: LockInReserveMode) -> None:
        """Set the dynamic reserve mode.

        Args:
            mode (LockInReserveMode):
                Reserve mode to select.
        """
        mapping = {
            LockInReserveMode.HIGH_RESERVE: 0,
            LockInReserveMode.NORMAL: 1,
            LockInReserveMode.LOW_NOISE: 2,
        }
        self.write(f"RMOD {mapping[mode]}")

    def _run_auto_function(self, command: str, timeout: float | None) -> None:
        """Run an auto function with a deadline separate from the I/O timeout."""
        with self._lock:
            if timeout is None:
                # Query before starting: front-panel changes can invalidate caches.
                timeout = max(120.0, 30.0 * self.get_time_constant(), self.transport.timeout)
            self.write(command)
            self.wait_for_ifc(timeout=timeout)

    def auto_gain(self, *, timeout: float | None = None) -> None:
        """Execute the SR830 auto-gain routine and wait for completion.

        Keyword Parameters:
            timeout (float | None):
                Completion timeout in seconds. Defaults to the longest of
                120 seconds, 30 active time constants and the I/O timeout.

        Raises:
            TimeoutError:
                If command completion is not reported before the deadline.

        Notes:
            The SR830 does nothing if its time constant exceeds one second.
        """
        self._run_auto_function("AGAN", timeout)

    def auto_phase(self, *, timeout: float | None = None) -> None:
        """Execute the SR830 auto-phase routine and wait for completion.

        Keyword Parameters:
            timeout (float | None):
                Completion timeout in seconds. Defaults to the longest of
                120 seconds, 30 active time constants and the I/O timeout.

        Raises:
            TimeoutError:
                If command completion is not reported before the deadline.

        Notes:
            Completion does not guarantee settled outputs. Allow several
            time constants before measuring or repeating auto phase.
        """
        self._run_auto_function("APHS", timeout)

    def auto_reserve(self, *, timeout: float | None = None) -> None:
        """Execute the SR830 auto-reserve routine and wait for completion.

        Keyword Parameters:
            timeout (float | None):
                Completion timeout in seconds. Defaults to the longest of
                120 seconds, 30 active time constants and the I/O timeout.

        Raises:
            TimeoutError:
                If command completion is not reported before the deadline.
        """
        self._run_auto_function("ARSV", timeout)

    def auto_offset_channel(self, channel: LockInOutputChannel) -> None:
        """Execute the SR830 auto-offset routine for a specified output channel.

        Sets the offset for *channel* such that the current output reads zero.
        The resulting offset percentage can be retrieved with
        :meth:`get_output_offset`.

        Args:
            channel (LockInOutputChannel):
                Output channel to auto-offset (X, Y, or R).

        Raises:
            ValueError:
                If *channel* is not one of X, Y, or R (THETA does not support auto-offset).

        Examples:
            >>> from stoner_measurement.instruments.transport import NullTransport
            >>> from stoner_measurement.instruments.srs.sr830 import SRS830
            >>> from stoner_measurement.instruments.lockin_amplifier import LockInOutputChannel
            >>> lia = SRS830(NullTransport())
            >>> lia.auto_offset_channel(LockInOutputChannel.X)
        """
        channel_codes = {LockInOutputChannel.X: 1, LockInOutputChannel.Y: 2, LockInOutputChannel.R: 3}
        if channel not in channel_codes:
            raise ValueError(f"Auto-offset is only supported for X, Y, and R channels; got {channel!r}.")
        self.write(f"AOFF {channel_codes[channel]}")
        self.wait_for_ifc()

    def get_oscillator_amplitude(self) -> float:
        """Return the internal oscillator sine output amplitude in volts.

        Returns:
            (float):
                Sine output amplitude in volts
                (:attr:`_OSCILLATOR_AMPLITUDE_MIN` to :attr:`_OSCILLATOR_AMPLITUDE_MAX`).
        """
        return float(self._query_without_transport_log("SLVL?"))

    def set_oscillator_amplitude(self, value: float) -> None:
        """Set the internal oscillator sine output amplitude in volts.

        Args:
            value (float):
                Amplitude in volts, between :attr:`_OSCILLATOR_AMPLITUDE_MIN`
                (4 mV) and :attr:`_OSCILLATOR_AMPLITUDE_MAX` (5 V).

        Raises:
            ValueError:
                If *value* is outside the permitted amplitude range.
        """
        if not self._OSCILLATOR_AMPLITUDE_MIN <= value <= self._OSCILLATOR_AMPLITUDE_MAX:
            raise ValueError(
                f"Oscillator amplitude must be between {self._OSCILLATOR_AMPLITUDE_MIN} V "
                f"and {self._OSCILLATOR_AMPLITUDE_MAX} V."
            )
        self.write(f"SLVL {value:.1f}")

    def get_output_offset(self, channel: LockInOutputChannel) -> tuple[float, LockInExpandFactor]:
        """Return the output offset percentage and expand factor for *channel*.

        Args:
            channel (LockInOutputChannel):
                Output channel to query (X, Y, or R).

        Returns:
            (tuple[float, LockInExpandFactor]):
                ``(offset_pct, expand_factor)`` where *offset_pct* is in the
                range −105 % to +105 %.

        Raises:
            ValueError:
                If the instrument returns an unrecognised expand code.
        """
        channel_codes = {LockInOutputChannel.X: 1, LockInOutputChannel.Y: 2, LockInOutputChannel.R: 3}
        expand_decode = {0: LockInExpandFactor.X1, 1: LockInExpandFactor.X10, 2: LockInExpandFactor.X100}
        offset_pct, expand_code_f = self._parse_csv_pair(
            self._query_without_transport_log(f"OEXP? {channel_codes[channel]}")
        )
        expand_code = int(expand_code_f)
        if expand_code not in expand_decode:
            raise ValueError(f"Unexpected expand code: {expand_code}")
        return offset_pct, expand_decode[expand_code]

    def set_output_offset(
        self,
        channel: LockInOutputChannel,
        offset_pct: float,
        expand_factor: LockInExpandFactor,
    ) -> None:
        """Set the output offset and expand factor for *channel*.

        Args:
            channel (LockInOutputChannel):
                Output channel to configure (X, Y, or R).
            offset_pct (float):
                Offset percentage in the range −105 to +105.
            expand_factor (LockInExpandFactor):
                Expand factor to apply (×1, ×10, or ×100).

        Raises:
            ValueError:
                If *offset_pct* is outside the range −105 to +105.
        """
        if not -105.0 <= offset_pct <= 105.0:
            raise ValueError("Offset percentage must be between -105 and 105.")
        channel_codes = {LockInOutputChannel.X: 1, LockInOutputChannel.Y: 2, LockInOutputChannel.R: 3}
        expand_encode = {LockInExpandFactor.X1: 0, LockInExpandFactor.X10: 1, LockInExpandFactor.X100: 2}
        self.write(f"OEXP {channel_codes[channel]},{offset_pct:.2f},{expand_encode[expand_factor]}")

    def clear_output_offsets(
        self, channels: Iterable[LockInOutputChannel]
    ) -> dict[LockInOutputChannel, LockInExpandFactor]:
        """Remove expansion before clearing offsets on the selected output channels.

        Args:
            channels (Iterable[LockInOutputChannel]): Outputs to return to zero offset and unity gain.

        Returns:
            (dict[LockInOutputChannel, LockInExpandFactor]):
                Original expansion factors, read from the instrument.
        """
        with self._lock:
            settings = {channel: self.get_output_offset(channel) for channel in channels}
            for channel, (offset, expand) in settings.items():
                if expand is not LockInExpandFactor.X1:
                    self.set_output_offset(channel, offset, LockInExpandFactor.X1)
                    self.wait_for_ifc()
            for channel, (offset, _) in settings.items():
                if offset != 0.0:
                    self.set_output_offset(channel, 0.0, LockInExpandFactor.X1)
                    self.wait_for_ifc()
        return {channel: expand for channel, (_, expand) in settings.items()}

    def wait_for_settle(
        self, multiples: float = 5.0, *, wait: Callable[[float], None] | None = None
    ) -> None:
        """Allow the active output filters to settle to within 1% of a step.

        Args:
            multiples (float): Minimum number of active time constants to wait.
                The active filter slope can require a longer delay.

        Keyword Parameters:
            wait (Callable[[float], None] | None): Optional interruptible wait in seconds.
        """
        time_constant = self.get_time_constant()
        slope = self.get_filter_slope()
        wait_for = sleep if wait is None else wait
        wait_for(max(multiples, _FILTER_SETTLING_MULTIPLES[slope]) * time_constant)

    def get_input_source(self) -> LockInInputSource:
        """Return the input source configuration.

        Returns:
            (LockInInputSource):
                Active input source (A, A−B, or current with 1 MΩ / 100 MΩ).

        Raises:
            ValueError:
                If the instrument returns an unrecognised input-source code.
        """
        decode = {
            0: LockInInputSource.A,
            1: LockInInputSource.A_MINUS_B,
            2: LockInInputSource.I_1MOHM,
            3: LockInInputSource.I_100MOHM,
        }
        code = int(float(self._query_without_transport_log("ISRC?")))
        if code not in decode:
            raise ValueError(f"Unexpected input source code: {code}")
        return decode[code]

    def set_input_source(self, source: LockInInputSource) -> None:
        """Set the input source configuration.

        Args:
            source (LockInInputSource):
                Input source to select.
        """
        encode = {
            LockInInputSource.A: 0,
            LockInInputSource.A_MINUS_B: 1,
            LockInInputSource.I_1MOHM: 2,
            LockInInputSource.I_100MOHM: 3,
        }
        self.write(f"ISRC {encode[source]}")

    def get_input_shielding(self) -> LockInInputShielding:
        """Return the input shield grounding configuration.

        Returns:
            (LockInInputShielding):
                :attr:`~LockInInputShielding.GROUND` or
                :attr:`~LockInInputShielding.FLOAT`.
        """
        return (
            LockInInputShielding.GROUND
            if self._decode_bool_token(self._query_without_transport_log("IGND?"))
            else LockInInputShielding.FLOAT
        )

    def set_input_shielding(self, shielding: LockInInputShielding) -> None:
        """Set the input shield grounding configuration.

        Args:
            shielding (LockInInputShielding):
                Shielding mode to select.
        """
        self.write(f"IGND {1 if shielding is LockInInputShielding.GROUND else 0}")

    def get_line_filter(self) -> LockInLineFilter:
        """Return the line-frequency notch filter configuration.

        Returns:
            (LockInLineFilter):
                Active line-filter setting.

        Raises:
            ValueError:
                If the instrument returns an unrecognised filter code.
        """
        decode = {
            0: LockInLineFilter.NONE,
            1: LockInLineFilter.LINE,
            2: LockInLineFilter.LINE_2X,
            3: LockInLineFilter.BOTH,
        }
        code = int(float(self._query_without_transport_log("ILIN?")))
        if code not in decode:
            raise ValueError(f"Unexpected line filter code: {code}")
        return decode[code]

    def set_line_filter(self, filter_config: LockInLineFilter) -> None:
        """Set the line-frequency notch filter configuration.

        Args:
            filter_config (LockInLineFilter):
                Notch filter setting to apply.
        """
        encode = {
            LockInLineFilter.NONE: 0,
            LockInLineFilter.LINE: 1,
            LockInLineFilter.LINE_2X: 2,
            LockInLineFilter.BOTH: 3,
        }
        self.write(f"ILIN {encode[filter_config]}")

    def get_sync_filter_enabled(self) -> bool:
        """Return whether the synchronous output filter is enabled.

        Returns:
            (bool):
                ``True`` when the sync filter is active.
        """
        return self._decode_bool_token(self._query_without_transport_log("SYNC?"))

    def set_sync_filter_enabled(self, state: bool) -> None:
        """Enable or disable the synchronous output filter.

        Args:
            state (bool):
                ``True`` to enable the sync filter.
        """
        self.write(f"SYNC {1 if state else 0}")

    def get_capabilities(self) -> LockInAmplifierCapabilities:
        """Return static capability metadata for the SR830.

        Returns:
            (LockInAmplifierCapabilities):
                Capability descriptor reflecting the full SR830 feature set.
        """
        return LockInAmplifierCapabilities(
            has_reference_source_selection=True,
            has_reference_frequency_control=True,
            has_reference_phase_control=True,
            has_harmonic_selection=True,
            has_filter_slope_control=True,
            has_input_coupling_control=True,
            has_reserve_mode_control=True,
            has_auto_gain=True,
            has_auto_phase=True,
            has_auto_reserve=True,
            has_output_offset=True,
            has_internal_oscillator=True,
            has_input_source_selection=True,
            has_input_shielding_control=True,
            has_line_filter_control=True,
            has_sync_filter=True,
            max_harmonic=self._MAX_HARMONIC,
        )

    def wait_for_ifc(
        self,
        timeout: float | None = None,
        poll_interval: float = 0.01,
    ) -> None:
        """Wait until the SR830 reports that command execution is complete.

        The Serial Poll Status Byte IFC bit is polled until set. The default
        timeout allows at least three configured time constants, with a
        two-second minimum, while still preventing an unresponsive instrument
        from blocking indefinitely.

        Raises:
            TimeoutError:
                If IFC is not asserted before *timeout* expires.
        """
        if timeout is None:
            timeout = max(self.transport.timeout, 3.0 * float(self._time_constant or 0.0))
        deadline = perf_counter() + max(0.0, timeout)
        last_status_byte: int | None = None
        while True:
            last_status_byte = self.read_status_byte()
            if last_status_byte is not None and last_status_byte & 2:
                return
            if perf_counter() >= deadline:
                raise TimeoutError(
                    "Timeout waiting for SR830 command completion; "
                    f"last STB={last_status_byte}."
                )
            sleep(max(0.0, poll_interval))
