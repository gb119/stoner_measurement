"""Keithley 6221/2182A synchronous list-sweep trace plugin.

Drives a Keithley 6221 precision current source and a Keithley 2182A
nanovoltmeter in a synchronised list sweep.  The 6221 steps through a
current list programmed from the active scan generator; after each source
step it asserts a trigger-link pulse to start a 2182A measurement, and the
2182A asserts its meter-complete output to advance the 6221 to the next
point.  All measured voltages are stored in the 2182A's trace buffer and
retrieved as a block after the sweep completes.

The 2182A may be reached in two ways:

* **Via 6221 serial relay** — the 6221 relays RS-232 commands to the 2182A
  using ``SYST:COMM:SER:SEND`` / ``SYST:COMM:SER:ENT?``.  Only the 6221
  needs a GPIB connection.
* **Direct GPIB** — the 2182A has its own GPIB connection.  Both
  instruments must be given VISA resource strings.
"""

from __future__ import annotations

import enum
import logging
import math
import time
from collections.abc import Callable, Iterable
from functools import partial
from typing import Any, cast

import numpy as np
import pandas as pd
import pyvisa
from qtpy.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from stoner_measurement.core.plugin_outputs import (
    PluginOutputs,
)
from stoner_measurement.core.trace_data import COLUMN_ROLE_Y, COLUMN_ROLE_Z, TraceData
from stoner_measurement.instruments.current_source import CurrentSource
from stoner_measurement.instruments.errors import InstrumentError
from stoner_measurement.instruments.keithley import (
    Keithley2182A,
    KeithleyByteOrder,
    KeithleyDataFormat,
)
from stoner_measurement.instruments.keithley.k6221 import Keithley6221
from stoner_measurement.instruments.nanovoltmeter import (
    Nanovoltmeter,
    NanovoltmeterTriggerSource,
)
from stoner_measurement.instruments.transport.gpib_transport import (
    GpibTransport,
    PassThroughGpibTransport,
)
from stoner_measurement.instruments.transport.serial_transport import SerialTransport
from stoner_measurement.plugins.trace._differential import (
    modulate_current_sweep,
    reduce_differential_readings,
)
from stoner_measurement.plugins.trace._nanovoltmeter_support import (
    NANOVOLTMETER_DRIVER_LABELS as _NANOVOLTMETER_DRIVER_LABELS,
)
from stoner_measurement.plugins.trace._nanovoltmeter_support import (
    NANOVOLTMETER_DRIVERS as _NANOVOLTMETER_DRIVERS,
)
from stoner_measurement.plugins.trace.base import (
    TracePlugin,
    TraceStatus,
)
from stoner_measurement.scan import (
    FunctionScanGenerator,
    ListScanGenerator,
    SteppedScanGenerator,
)
from stoner_measurement.ui.font_aware_tabs import FontAwareTabWidget
from stoner_measurement.ui.widgets import (
    FILTER_GPIB,
    SIComboBox,
    SISpinBox,
    TimeIntervalSpinBox,
    VisaResourceComboBox,
)

#: Poll interval in seconds when waiting for the 2182A buffer to fill.
_POLL_INTERVAL: float = 0.1

#: Multiplier for the nominal sweep duration, allowing for instrument overhead.
_SWEEP_TIMEOUT_FACTOR: float = 2.0

#: Extra seconds per reading for each autoranging meter in the trigger chain.
_AUTORANGE_MARGIN: float = 0.25

#: Minimum timeout in seconds regardless of sweep duration.
_TIMEOUT_MIN: float = 10.0
_POST_SWEEP_DELAY_MIN: float = 0.05

#: Available fixed current output ranges for the 6221 (amps).
_6221_FIXED_RANGES: tuple[float, ...] = (
    1e-10,
    1e-9,
    1e-8,
    1e-7,
    1e-6,
    1e-5,
    1e-4,
    1e-3,
    1e-2,
    1e-1,
)

#: Available fixed voltage measurement ranges for the 2182A (volts).
_2182A_FIXED_RANGES = Keithley2182A.CAPABILITIES.fixed_voltage_ranges

#: Supported NPLC settings for the 2182A.
_2182A_NPLC_OPTIONS = Keithley2182A.CAPABILITIES.nplc_values

#: Supported display/data digits for the 2182A (number of digits integer, e.g. 4 → 4.5 digits, range 4–8).
_2182A_DIGITS_OPTIONS = Keithley2182A.CAPABILITIES.digit_values

#: Currents whose absolute value is below this threshold (in amps) are treated as
#: zero when computing R(t) = V/I.  The value is intentionally much smaller than
#: any realistic 6221 output (minimum non-zero range: 100 pA) so that it catches
#: only genuine zero-current points set by the scan generator.
_ZERO_CURRENT_THRESHOLD: float = 1e-30
_MIN_RELATIVE_CURRENT_STEP = 0.01

#: Maximum compliance voltage supported by the 6221 (volts).
_6221_MAX_COMPLIANCE_V: float = 10.5

_CLEANUP_EXCEPTIONS: tuple[type[Exception], ...] = (
    OSError,
    RuntimeError,
    pyvisa.Error,
)
_SECONDARY_IO_ERRORS = (InstrumentError, OSError, pyvisa.Error)

_LINE_PERIOD = 0.02


class _IncompleteMeterBuffer(RuntimeError):
    """The meter returned fewer readings than the sweep requires."""


class ConnectionMode(enum.Enum):
    """How the 2182A nanovoltmeter is connected to the system.

    Attributes:
        VIA_6221_SERIAL:
            The 2182A is connected to the RS-232 port of the 6221.  All
            commands to the 2182A are relayed via ``SYST:COMM:SER:SEND``
            and ``SYST:COMM:SER:ENT?`` on the 6221.
        DIRECT_GPIB:
            The 2182A has its own GPIB connection and is addressed
            independently via its own VISA resource string.
    """

    VIA_6221_SERIAL = "via_6221_serial"
    DIRECT_GPIB = "direct_gpib"


class ComplianceMode(enum.Enum):
    """Mode used to determine the compliance voltage for each sweep point.

    Attributes:
        VOLTAGE:
            A fixed compliance voltage in volts is applied to every point.
        RESISTANCE:
            The compliance voltage per point is calculated as
            ``|current| × compliance_resistance``, where
            *compliance_resistance* is set by the user.  This is programmed
            into the instrument as a per-point compliance list.
    """

    VOLTAGE = "voltage"
    RESISTANCE = "resistance"


class SourceRangeMode(enum.Enum):
    """Output current range selection mode for the 6221.

    Attributes:
        BEST:
            The instrument selects the best fixed range once before the sweep
            starts, based on the largest current in the list.
        AUTO:
            The instrument re-evaluates and changes the range at each point.
        FIXED:
            A specific fixed range is programmed via :attr:`_source_range`.
    """

    BEST = "BEST"
    AUTO = "AUTO"
    FIXED = "FIXED"


class DigitalFilterType(enum.Enum):
    """Digital-filter mode exposed by the 2182A measurement controls."""

    OFF = "off"
    REPEAT = "repeat"
    WINDOW = "window"


class SecondaryTriggerMode(enum.Enum):
    """Hardware trigger routing used by the optional second voltmeter."""

    PARALLEL = "parallel"
    DAISY_CHAIN = "daisy_chain"


class Keithley6221_2182APlugin(TracePlugin):  # pylint: disable=invalid-name
    """Measure an I-V sweep using a Keithley 6221 and 2182A.

    Use this plugin for current-driven transport measurements where a Keithley
    6221 sources a list of current values and a Keithley 2182A measures the
    corresponding voltage. It is intended for automated I-V acquisition with
    hardware-triggered synchronisation between the two instruments.

    In the configuration tabs you choose the instrument connection mode, GPIB
    resources, compliance behaviour, source delay, source range policy, 2182A
    integration and filtering settings, and trigger-link line assignments. The
    scan generator defines the current list that will be swept.

    The source/instrument tab therefore configures how the 6221 and 2182A are
    connected and triggered, while the scan tab defines the current points. The
    compliance controls select either a direct voltage limit or a resistance-
    based derived limit. Additional controls configure the 2182A integration
    time, voltage range, digital and analogue filtering, relative mode, and
    digit count. The Help/About tab uses this docstring to explain how those
    settings map to the automated I-V measurement.

    The result is a single trace channel named **IV**. Besides the measured
    voltage, the plugin also derives resistance and power columns for
    convenience. An optional, independently connected nanovoltmeter can buffer
    the same sweep and add a second prefixed V/R/P column set. Both meters use
    external trigger input. They may be wired in parallel, with the primary
    returning the meter-complete handshake, or daisy-chained so the primary
    triggers the secondary and the secondary advances the 6221.
    After Sweep Done, the wait before reading either buffer covers the sum of
    both estimated conversion times in daisy-chain wiring or the longer
    conversion time in parallel wiring, with a 50 ms minimum.

    In parallel wiring, a failed secondary 2182A acquisition is logged and
    its columns contain NaNs for that sweep. The primary results are kept,
    and the secondary is cleared for the next sweep. If clearing fails,
    recovery is attempted again before the secondary is armed.

    The sweep timeout allows 10 seconds plus twice the estimated duration,
    with an additional 0.25 seconds per point for each autoranging meter in
    the trigger handshake. The 6221's recorded sweep status confirms completion
    even if the GPIB service request was already acknowledged.

    For more technical use, the 6221 is programmed with the full current list
    derived from the active scan generator and trigger-link handshaking keeps
    the source and voltmeter synchronised. After acquisition, a single trace
    channel named ``"IV"`` is returned, backed by a
    :class:`~pandas.DataFrame` with:

    * **x** (data column) — programmed source current in amps.
    * **V** (:data:`~stoner_measurement.plugins.trace.base.COLUMN_ROLE_Y`) —
      measured voltage in volts.
    * **R** (:data:`~stoner_measurement.plugins.trace.base.COLUMN_ROLE_Z`) —
      resistance V/I in ohms (``float("nan")`` when I is effectively zero).
    * **P** (:data:`~stoner_measurement.plugins.trace.base.COLUMN_ROLE_Z`) —
      power I×V in watts.

    In ordinary I-V mode, **Report channel average and standard deviation
    outputs** calculates ``IV R mean`` and its standard error ``IV R sem``
    from signed ΔV/ΔI between successive readings, including the last-to-first pair. This
    cancels a constant voltage offset. Only finite slopes with nonzero current
    steps of at least 1% of the largest finite absolute step are included.
    The standard error assumes independent voltage readings of equal variance
    and accounts for slopes that share a voltage reading. It is NaN when
    there is insufficient information to estimate the uncertainty. The
    secondary meter uses the same rule with its own voltages. The ``IV R std``
    output gives the spread of the slopes for existing sequences.

    These columns describe ordinary I-V mode. The **Primary 6221 / 2182A**
    settings page also offers **Differential mode**, **Delta current** and
    a resistance/conductance choice. Differential acquisition alternates
    positive and negative delta-current offsets about nominal scan currents.
    It requires at least three points and a positive delta current. The x
    column retains nominal current; V is reduced from neighbouring readings,
    R becomes differential resistance (or G for conductance), and P is delta
    current times the reduced voltage change. Secondary results use the same
    reduction when enabled.

    Plot and transform channel selectors expose the full configured IV schema
    before acquisition, including enabled secondary channels and the R/G choice.
    ``configured_trace_data()`` returns these empty schemas by trace identifier.

    **Secondary nanovoltmeter** selects its driver, GPIB resource, result
    prefix, parallel/daisy-chain triggering and driver-supported integration,
    range, filtering and relative-mode settings.

    Attributes:
        _differential_mode (bool):
            Enable alternating delta-current acquisition; defaults to False.
        _delta_current (float | str):
            Positive modulation current in amperes or runtime expression.
        _differential_conductance (bool):
            Report differential conductance instead of resistance.
        _secondary_enabled (bool):
            Enable the independently connected secondary nanovoltmeter.
        _secondary_driver (str):
            Secondary driver identifier: keithley_182 or keithley_2182a.
        _secondary_resource (str):
            Secondary meter VISA/GPIB resource.
        _secondary_prefix (str):
            Prefix applied to secondary result columns.
        _secondary_trigger_mode (SecondaryTriggerMode):
            PARALLEL or DAISY_CHAIN trigger wiring and timing policy.
        _6221_resource (str):
            VISA resource string for the Keithley 6221 (e.g.
            ``"GPIB0::22::INSTR"``).
        _2182a_resource (str):
            VISA resource string for the Keithley 2182A, used only in
            ``DIRECT_GPIB`` mode (e.g. ``"GPIB0::7::INSTR"``).
        _connection_mode (ConnectionMode):
            Whether the 2182A is reached via 6221 serial relay or its own
            GPIB connection.
        _compliance_mode (ComplianceMode):
            Whether the compliance limit is expressed as a fixed voltage or
            as a resistance (per-point voltage = ``|I| × compliance_resistance``).
        _compliance (float):
            Compliance voltage in volts when :attr:`_compliance_mode` is
            :attr:`~ComplianceMode.VOLTAGE`.
        _compliance_resistance (float):
            Compliance resistance in ohms when :attr:`_compliance_mode` is
            :attr:`~ComplianceMode.RESISTANCE`.
        _source_delay (float):
            Source settling delay between output change and trigger to
            2182A, in seconds.
        _source_range_mode (SourceRangeMode):
            How the 6221 output range is selected during the sweep.
        _source_range (float):
            Fixed current range in amps, used when :attr:`_source_range_mode`
            is :attr:`~SourceRangeMode.FIXED`.
        _nplc (float):
            2182A integration time in power-line cycles.  Valid values are
            ``0.1``, ``1.0``, and ``10.0``.
        _voltage_range (float):
            Fixed voltage range in volts for the 2182A.  Set to ``0.0``
            for autorange.
        _filter_type (DigitalFilterType):
            Disabled, repeating, or moving-window digital filtering.
        _filter_count (int):
            Number of readings averaged by the 2182A digital filter.
        _trigger_delay (float):
            Delay between the external trigger and the 2182A conversion.
        _line_sync (bool):
            Synchronise 2182A A/D conversions to the power line.
        _autozero (bool):
            Enable automatic zero-reference measurements on the 2182A.
        _analog_filter (bool):
            Enable the 2182A low-pass analogue filter.
        _relative_enabled (bool):
            Enable the 2182A relative (REL) subtraction mode.
        _relative_value (float):
            Voltage reference subtracted while relative mode is enabled.
        _digits (int):
            Number of display and data digits for the 2182A (4–8).
        _output_tlink (int):
            Trigger-link line number (1–6) on which the 6221 outputs the
            "source ready" trigger pulse to the 2182A.
        _input_tlink (int):
            Trigger-link line number (1–6) on which the 6221 accepts the
            "meter complete" trigger pulse from the 2182A.
        instance_name (str):
            Inherited Python identifier for this instance in the Script tab and
            QtConsole.
        comment (str):
            Inherited optional note displayed beside this step.
        sequence_engine (SequenceEngine | None):
            Inherited owning engine and its live namespace; None while
            detached.
        scan_generator (BaseScanGenerator):
            Inherited generator defining acquisition source values.
        data (dict[str, TraceData]):
            Inherited latest trace tables, keyed by trace name; inspect each
            table through its df attribute.
        status (TraceStatus):
            Inherited acquisition status, including data availability and
            errors.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        With an instance named ``k6221_dc_iv`` in the sequence, use the
        QtConsole to inspect or edit it before running. Substitute your
        instance name if different; result data reflects completed steps::

            k6221_dc_iv._compliance = 5.0
            k6221_dc_iv._source_delay = 0.01
            k6221_dc_iv.data
    """

    _scan_generator_class = FunctionScanGenerator
    _scan_generator_classes = [
        FunctionScanGenerator,
        SteppedScanGenerator,
        ListScanGenerator,
    ]

    def __init__(self, parent=None) -> None:
        """Initialise the plugin with default instrument and measurement settings."""
        super().__init__(parent)
        self._log = logging.getLogger(__name__)
        self.scan_generator = FunctionScanGenerator(parent=self)
        self.scan_generator.units = "A"

        # Connection settings
        self._6221_resource: str = "GPIB0::13::INSTR"
        self._2182a_resource: str = "GPIB0::7::INSTR"
        self._connection_mode: ConnectionMode = ConnectionMode.VIA_6221_SERIAL

        # Optional independently connected nanovoltmeter.  Trigger-link routing
        # determines whether it runs in parallel or completes a daisy chain.
        self._secondary_enabled: bool = False
        self._secondary_driver: str = "keithley_2182a"
        self._secondary_resource: str = "GPIB0::8::INSTR"
        self._secondary_prefix: str = "secondary"
        self._secondary_trigger_mode: SecondaryTriggerMode = SecondaryTriggerMode.PARALLEL

        # Source settings
        self._compliance_mode: ComplianceMode = ComplianceMode.VOLTAGE
        self._compliance: float | str = 10.0
        self._compliance_resistance: float | str = 1000.0
        self._source_delay: float | str = 1e-3
        self._source_range_mode: SourceRangeMode = SourceRangeMode.BEST
        self._source_range: float | str = 1e-3
        self._differential_mode: bool = False
        self._differential_conductance: bool = False
        self._delta_current: float | str = 1e-6

        # 2182A measurement settings
        self._nplc: float = 1.0
        self._voltage_range: float = 0.0
        self._filter_type: DigitalFilterType = DigitalFilterType.OFF
        self._filter_count: int = 10
        self._trigger_delay: float | str = 0.0
        self._line_sync: bool = False
        self._autozero: bool = True
        self._analog_filter: bool = False
        self._relative_enabled: bool = False
        self._relative_value: float | str = 0.0
        self._digits: int = 8

        # Secondary nanovoltmeter measurement settings
        self._secondary_nplc: float = 1.0
        self._secondary_voltage_range: float = 0.0
        self._secondary_filter_type: str = "OFF"
        self._secondary_filter_count: int = 10
        self._secondary_trigger_delay: float | str = 0.0
        self._secondary_line_sync: bool = False
        self._secondary_autozero: bool = True
        self._secondary_analog_filter: bool = False
        self._secondary_relative_enabled: bool = False
        self._secondary_relative_value: float | str = 0.0
        self._secondary_digits: int = 8

        # Trigger-link line assignments
        # Match the factory 2182A wiring: EXT TRIG input is line 2 and
        # voltmeter-complete (VMC) output is line 1.
        self._output_tlink: int = 2
        self._input_tlink: int = 1

        # Runtime state — populated in connect()
        self._k6221: CurrentSource | None = None
        self._k2182a: Nanovoltmeter | None = None
        self._secondary_nanovoltmeter: Nanovoltmeter | None = None
        self._secondary_voltages: tuple[float, ...] | None = None
        self._secondary_needs_recovery = False
        self._sweep_values: np.ndarray | None = None
        self._nominal_sweep_values: np.ndarray | None = None
        self._resistance_voltage_columns: dict[str, str] = {}
        self._apply_initial_config()

    # ------------------------------------------------------------------
    # Plugin identity
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        """Unique identifier for the Keithley 6221 / 2182A plugin.

        Returns:
            (str):
                ``"k6221_dc_iv"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> Keithley6221_2182APlugin().name
            'k6221_dc_iv'
        """
        return "k6221_dc_iv"

    @property
    def x_label(self) -> str:
        """Axis label for the source current.

        Returns:
            (str):
                ``"I"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> Keithley6221_2182APlugin().x_label
            'I'
        """
        return "I"

    @property
    def y_label(self) -> str:
        """Axis label for the measured voltage.

        Returns:
            (str):
                ``"V"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> Keithley6221_2182APlugin().y_label
            'V'
        """
        return "V"

    @property
    def x_units(self) -> str:
        """Physical units for the source current axis.

        Returns:
            (str):
                ``"A"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> Keithley6221_2182APlugin().x_units
            'A'
        """
        return "A"

    @property
    def y_units(self) -> str:
        """Physical units for the voltage axis.

        Returns:
            (str):
                ``"V"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> Keithley6221_2182APlugin().y_units
            'V'
        """
        return "V"

    def declared_outputs(self) -> PluginOutputs:
        """Declare IV channels, schemas and optional column statistics together."""
        outputs = self._declare_column_trace_outputs("IV", self._build_iv_trace)
        if self._report_channel_statistics:
            for column in self._configured_resistance_voltage_columns():
                self._declare_statistics(outputs, f"IV {column}", "Ω", statistics=("sem",))
        return outputs

    def _configured_resistance_voltage_columns(self) -> dict[str, str]:
        """Map ordinary resistance columns to their source voltages for statistics."""
        if self._differential_mode:
            return {}
        columns = {"R": "V"}
        if self._secondary_enabled:
            voltage_column, resistance_column, _ = self._secondary_column_names()
            columns[resistance_column] = voltage_column
        return columns

    def _measure(self, parameters: dict[str, Any]) -> dict[str, TraceData]:
        """Acquire the sweep and return a single multicolumn ``"IV"`` trace.

        Runs the hardware sweep via :meth:`execute` to collect all ``(I, V)``
        pairs, then builds a :class:`~stoner_measurement.core.TraceData`
        backed by a :class:`~pandas.DataFrame` with x = source current and
        three dependent-variable columns:

        * **V** (:data:`~stoner_measurement.plugins.trace.base.COLUMN_ROLE_Y`) —
          measured voltage in volts.
        * **R** (:data:`~stoner_measurement.plugins.trace.base.COLUMN_ROLE_Z`) —
          resistance V/I in ohms (``float("nan")`` when I is effectively zero).
        * **P** (:data:`~stoner_measurement.plugins.trace.base.COLUMN_ROLE_Z`) —
          power I×V in watts.

        The result is stored as :attr:`data` and also returned.

        Args:
            parameters (dict[str, Any]):
                Step-specific overrides forwarded to :meth:`execute`.

        Returns:
            (dict[str, TraceData]):
                Single-entry mapping ``{"IV": trace_data}`` where
                *trace_data* carries columns V, R, and P keyed by their
                respective role constants.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> plugin = Keithley6221_2182APlugin()
            >>> # plugin.connect(); plugin.configure()
            >>> # result = plugin.measure({})  # requires real hardware
        """
        pairs = self._acquire_pairs(parameters)

        if pairs:
            i_arr = np.array([i for i, _ in pairs], dtype=float)
            v_arr = np.array([v for _, v in pairs], dtype=float)
        else:
            i_arr = np.array([], dtype=float)
            v_arr = np.array([], dtype=float)

        response_name = "R"
        if self._differential_mode:
            if self._nominal_sweep_values is None:
                raise RuntimeError("Differential sweep completed without nominal scan values.")
            reduced = reduce_differential_readings(
                self._nominal_sweep_values,
                v_arr,
                self.eval_float(self._delta_current),
                conductance=self._differential_conductance,
            )
            i_arr = reduced.current
            v_arr = reduced.voltage
            r_arr = reduced.response
            p_arr = reduced.power
            if self._differential_conductance:
                response_name = "G"
        else:
            with np.errstate(invalid="ignore", divide="ignore"):
                r_arr = np.where(
                    np.abs(i_arr) > _ZERO_CURRENT_THRESHOLD,
                    v_arr / i_arr,
                    float("nan"),
                )
            p_arr = i_arr * v_arr

        columns: dict[str, np.ndarray] = {
            "x": i_arr,
            "V": v_arr,
            response_name: r_arr,
            "P": p_arr,
        }
        if self._secondary_enabled:
            secondary = np.asarray(self._secondary_voltages or (), dtype=float)
            expected_secondary = (
                len(self._sweep_values)
                if self._differential_mode and self._sweep_values is not None
                else len(i_arr)
            )
            if len(secondary) != expected_secondary:
                raise RuntimeError(
                    "Secondary nanovoltmeter returned an unexpected number of readings."
                )
            if self._differential_mode:
                assert self._nominal_sweep_values is not None
                secondary_reduced = reduce_differential_readings(
                    self._nominal_sweep_values,
                    secondary,
                    self.eval_float(self._delta_current),
                    conductance=self._differential_conductance,
                )
                secondary = secondary_reduced.voltage
                secondary_r = secondary_reduced.response
                secondary_p = secondary_reduced.power
            else:
                with np.errstate(invalid="ignore", divide="ignore"):
                    secondary_r = np.where(
                        np.abs(i_arr) > _ZERO_CURRENT_THRESHOLD,
                        secondary / i_arr,
                        float("nan"),
                    )
                secondary_p = i_arr * secondary
            secondary_names = self._secondary_column_names(response_name=response_name)
            for column, values in zip(
                secondary_names,
                (secondary, secondary_r, secondary_p),
                strict=True,
            ):
                columns[column] = values

        trace = self._build_iv_trace(columns)
        self._resistance_voltage_columns = self._configured_resistance_voltage_columns()
        return {"IV": trace}

    def _column_statistics(self, trace_data: TraceData, column: str) -> dict[str, float]:
        """Report slope statistics with a standard error that accounts for shared readings."""
        voltage_column = self._resistance_voltage_columns.get(column)
        if voltage_column is None:
            return super()._column_statistics(trace_data, column)

        # These are the acquired column keys, even when the display axes are transposed.
        current = trace_data.df["x"].to_numpy(dtype=float)
        voltage = trace_data.df[voltage_column].to_numpy(dtype=float)
        with np.errstate(invalid="ignore", over="ignore"):
            delta_current = current - np.roll(current, 1)
            delta_voltage = voltage - np.roll(voltage, 1)
            step = np.abs(delta_current)
            finite_step = np.isfinite(step)
            largest_step = np.max(step, where=finite_step, initial=0.0)
            valid = (
                finite_step
                & (step > 0.0)
                & (step >= _MIN_RELATIVE_CURRENT_STEP * largest_step)
                & np.isfinite(delta_voltage)
            )
            pair_slopes = np.full_like(delta_voltage, np.nan)
            np.divide(delta_voltage, delta_current, out=pair_slopes, where=valid)
        accepted = np.isfinite(pair_slopes)
        slopes = pair_slopes[accepted]
        count = slopes.size
        if count == 0:
            return {"mean": float("nan"), "std": float("nan"), "sem": float("nan")}

        std = float(np.std(slopes))
        sem = float("nan")
        if count > 1 and current.size > 2:
            # Each slope weights its two voltages by opposite signed inverse steps.
            # Scale all weights equally to keep the squared sums well conditioned.
            pair_weights = np.zeros_like(delta_current)
            np.divide(largest_step, delta_current, out=pair_weights, where=accepted)
            mean_weights = (pair_weights - np.roll(pair_weights, -1)) / count
            mean_variance_factor = np.dot(mean_weights, mean_weights)
            slope_variance_factor = 2 * np.dot(pair_weights, pair_weights) / count
            # The observed spread estimates voltage noise after accounting for
            # the variance removed by centring the slopes on their shared mean.
            centred_variance_factor = slope_variance_factor - mean_variance_factor
            sem = float(std * np.sqrt(mean_variance_factor / centred_variance_factor))
        return {"mean": float(np.mean(slopes)), "std": std, "sem": sem}

    def _build_iv_trace(self, columns: dict[str, np.ndarray] | None = None) -> TraceData:
        """Build acquired or empty IV data using the same configured metadata."""
        response_name = "G" if self._differential_mode and self._differential_conductance else "R"
        response_unit = "S" if response_name == "G" else "Ω"
        column_roles = {
            "V": COLUMN_ROLE_Y,
            response_name: COLUMN_ROLE_Z,
            "P": COLUMN_ROLE_Z,
        }
        names = {
            "x": self.x_label,
            "V": "V",
            response_name: response_name,
            "P": "P",
        }
        units = {
            "x": self.x_units,
            "V": self.y_units,
            response_name: response_unit,
            "P": "W",
        }
        if self._secondary_enabled:
            for column, unit, role in zip(
                self._secondary_column_names(response_name=response_name),
                (self.y_units, response_unit, "W"),
                (COLUMN_ROLE_Y, COLUMN_ROLE_Z, COLUMN_ROLE_Z),
                strict=True,
            ):
                column_roles[column] = role
                names[column] = column
                units[column] = unit
        if columns is None:
            columns = {column: np.array([], dtype=float) for column in names}
        return TraceData(
            df=pd.DataFrame(columns), column_roles=column_roles, names=names, units=units
        )

    def _secondary_column_names(self, *, response_name: str | None = None) -> tuple[str, str, str]:
        """Return prefixed voltage, resistance, and power column names."""
        prefix = self._secondary_prefix.strip() or "secondary"
        if response_name is None:
            response_name = (
                "G" if self._differential_mode and self._differential_conductance else "R"
            )
        return (f"{prefix} V", f"{prefix} {response_name}", f"{prefix} P")

    # ------------------------------------------------------------------
    # Lifecycle API
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """Open connections to the 6221 and, in direct mode, the 2182A.

        Opens a GPIB connection to the 6221 using :attr:`_6221_resource`.
        When :attr:`_connection_mode` is :attr:`~ConnectionMode.DIRECT_GPIB`
        a second GPIB connection is opened to the 2182A using
        :attr:`_2182a_resource`.

        Raises:
            ConnectionError:
                If either instrument cannot be reached.
            RuntimeError:
                If the 6221 identity string does not contain ``"6221"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> plugin = Keithley6221_2182APlugin()
            >>> # plugin.connect()  # requires real hardware
        """
        self._set_status(TraceStatus.CONNECTING)
        transport_6221: GpibTransport | None = None
        transport_2182a: GpibTransport | None = None
        transport_secondary: GpibTransport | None = None
        try:
            # connect to 6221
            transport_6221 = GpibTransport.from_resource_string(self._6221_resource, timeout=10.0)
            self._k6221 = Keithley6221(transport_6221)
            self._k6221.connect()
            self._k6221.confirm_identity()
            # Setup transport for 2182 as passthru or direct
            if self._connection_mode is ConnectionMode.DIRECT_GPIB:
                transport_2182a = GpibTransport.from_resource_string(
                    self._2182a_resource, timeout=10.0
                )
            else:  # Via 6221
                transport_2182a = PassThroughGpibTransport.from_resource_string(
                    self._6221_resource, timeout=10.0
                )
            self._k2182a = Keithley2182A(transport_2182a)
            self._k2182a.connect()
            self._k2182a.confirm_identity()

            if self._secondary_enabled:
                driver_class = _NANOVOLTMETER_DRIVERS[self._secondary_driver]
                transport_secondary = GpibTransport.from_resource_string(
                    self._secondary_resource, timeout=10.0
                )
                self._secondary_nanovoltmeter = driver_class(transport_secondary)  # type: ignore[call-arg]
                self._secondary_nanovoltmeter.connect()
                self._secondary_nanovoltmeter.confirm_identity()

        except Exception as err:
            # Clean up any partially-opened transports to avoid leaking VISA sessions.
            self._log.debug(f"Connection error {err}")
            for transport in (transport_secondary, transport_2182a, transport_6221):
                if transport is not None:
                    try:
                        transport.close()
                    except _CLEANUP_EXCEPTIONS:
                        pass
            self._k6221 = None
            self._k2182a = None
            self._secondary_nanovoltmeter = None
            self._set_status(TraceStatus.ERROR)
            raise
        self._set_status(TraceStatus.IDLE)

    def configure(self) -> None:
        """Program the complete sweep into the 6221 and configure the 2182A.

        Reads the full list of source current values from the active scan
        generator and loads them as a ``LIST`` sweep into the 6221.  The
        2182A trace buffer is sized to match the point count and trigger-link
        handshaking is configured so that:

        * The 6221 outputs a trigger pulse on :attr:`_output_tlink` after
          each source step and settling delay.
        * The 6221 advances to the next point when it receives a trigger on
          :attr:`_input_tlink`.
        * The 2182A triggers on the external input (trigger-link line
          :attr:`_output_tlink`) and asserts meter-complete on
          :attr:`_input_tlink`.

        Compliance is programmed as per-point values: in
        :attr:`~ComplianceMode.VOLTAGE` mode every point uses
        :attr:`_compliance`; in :attr:`~ComplianceMode.RESISTANCE` mode each
        per-point voltage equals ``|I| × _compliance_resistance``.

        Measurement settings (NPLC, voltage range, trigger delay, line sync,
        autozero, digital filter, analogue filter, relative mode, and digits)
        are also applied to the 2182A. Once
        configuration completes successfully, the 6221 output is enabled and
        left on so successive :meth:`measure` calls can start fresh sweeps
        without reconfiguration. The output is disabled in :meth:`disconnect`.

        Raises:
            RuntimeError:
                If not connected (call :meth:`connect` first).
            ValueError:
                If the scan generator produces no points.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> plugin = Keithley6221_2182APlugin()
            >>> # plugin.connect(); plugin.configure()  # requires real hardware
        """
        source, primary, secondary = self._connected_instruments()

        self._set_status(TraceStatus.CONFIGURING)
        try:
            sweep_values = self._prepare_sweep_values()
            self._configure_current_source(source, sweep_values)
            self._configure_primary_nanovoltmeter(primary, len(sweep_values))
            if secondary is not None:
                self._configure_nanovoltmeter(secondary, len(sweep_values), prefix="_secondary_")
                self._secondary_needs_recovery = False
            source.sweep_abort()
            source.sweep_arm()

        except Exception as exc:
            self._log.error(f"{self.__class__.__name__}: Exception during configure {exc}")
            self._set_status(TraceStatus.ERROR)
            raise
        self._set_status(TraceStatus.IDLE)

    def _connected_instruments(
        self,
    ) -> tuple[Keithley6221, Keithley2182A, Nanovoltmeter | None]:
        """Return configured instruments or raise a clear connection error."""
        if self._k6221 is None:
            message = "Not connected — call connect() before execute()."
            self._log.error(f"{self.__class__.__name__}:{message}")
            raise RuntimeError(message)
        if self._k2182a is None:
            message = "DIRECT_GPIB mode selected but 2182A is not connected."
            self._log.error(f"{self.__class__.__name__}:{message}")
            raise RuntimeError(message)
        if self._secondary_enabled and self._secondary_nanovoltmeter is None:
            raise RuntimeError("Secondary nanovoltmeter is enabled but not connected.")
        return self._k6221, cast(Keithley2182A, self._k2182a), self._secondary_nanovoltmeter

    def _prepare_sweep_values(self) -> np.ndarray:
        """Generate and retain the physical current values for the next sweep."""
        nominal_values = np.asarray(self.scan_generator.generate(), dtype=float)
        if len(nominal_values) == 0:
            raise ValueError("Scan generator produced no points.")
        self._nominal_sweep_values = nominal_values
        self._sweep_values = (
            modulate_current_sweep(nominal_values, self.eval_float(self._delta_current))
            if self._differential_mode
            else nominal_values.copy()
        )
        overrun_warning = self._parallel_overrun_warning()
        if overrun_warning is not None:
            self._log.warning(overrun_warning)
        return self._sweep_values

    def _compliance_values(self, sweep_values: np.ndarray) -> list[float]:
        """Return the per-point voltage compliance values for *sweep_values*."""
        if self._compliance_mode is ComplianceMode.VOLTAGE:
            return [self.eval_float(self._compliance)] * len(sweep_values)
        resistance = self.eval_float(self._compliance_resistance)
        values = [abs(float(current)) * resistance for current in sweep_values]
        maximum = max(values)
        if maximum > _6221_MAX_COMPLIANCE_V:
            raise ValueError(
                f"Resistance-mode compliance would reach {maximum:.3g} V "
                f"(max {_6221_MAX_COMPLIANCE_V} V for the 6221). "
                "Reduce the compliance resistance or the sweep currents."
            )
        return values

    def _configure_current_source(self, source: Keithley6221, sweep_values: np.ndarray) -> None:
        """Configure the 6221 sweep, compliance, range, and trigger link."""
        source.reset()
        source.configure_custom_sweep(
            tuple(float(value) for value in sweep_values),
            delay=self.eval_float(self._source_delay),
        )
        source.configure_list_compliance(self._compliance_values(sweep_values))
        if self._source_range_mode is SourceRangeMode.FIXED:
            source.set_fixed_range(self.eval_float(self._source_range))
        else:
            source.set_sweep_range_mode(self._source_range_mode.name)
        source.set_sweep_count(1)
        source.configure_sweep_complete_srq()
        source.configure_arm()
        source.configure_trigger(
            source="TLIN",
            direction="SOUR",
            tlink_in=self._input_tlink,
            tlink_out=self._output_tlink,
            output="DEL",
        )

    def _configure_primary_nanovoltmeter(self, meter: Keithley2182A, count: int) -> None:
        """Configure the primary 2182A measurement, buffer, and trigger settings."""
        meter.reset()
        ascii_only = self._connection_mode is ConnectionMode.VIA_6221_SERIAL or isinstance(
            meter.transport, (PassThroughGpibTransport, SerialTransport)
        )
        meter.set_data_format(KeithleyDataFormat.ASCII if ascii_only else KeithleyDataFormat.SREAL)
        if not ascii_only:
            meter.set_byte_order(KeithleyByteOrder.native())
        meter.set_digits(self._digits)
        meter.set_nplc(self._nplc)
        meter.set_line_sync_enabled(self._line_sync)
        meter.set_autozero_enabled(self._autozero)
        meter.set_autorange(self._voltage_range <= 0.0)
        if self._voltage_range > 0.0:
            meter.set_range(self._voltage_range)
        filter_enabled = self._filter_type is not DigitalFilterType.OFF
        meter.set_filter_enabled(filter_enabled)
        if filter_enabled:
            meter.set_filter_count(self._filter_count)
            meter.set_filter_type(self._filter_type.name)
        meter.set_analog_filter_enabled(self._analog_filter)
        meter.set_relative_value(self.eval_float(self._relative_value))
        meter.set_relative_enabled(self._relative_enabled)
        meter.clear_buffer()
        meter.set_buffer_size(count)
        meter.set_buffer_feed_sense()
        meter.set_buffer_feed_continuous_next()
        meter.set_trigger_source(NanovoltmeterTriggerSource.EXT)
        meter.set_trigger_delay(self.eval_float(self._trigger_delay))
        meter.set_trigger_count(count)

    def _configure_nanovoltmeter(
        self,
        meter: Nanovoltmeter,
        count: int,
        *,
        prefix: str,
    ) -> None:
        """Apply one meter's measurement, buffer, and trigger settings."""

        def get(name: str) -> Any:
            value = getattr(self, f"{prefix}{name}")
            if name in {"relative_value", "trigger_delay"}:
                return self.eval_float(value)
            return value

        capabilities = meter.get_capabilities()
        if capabilities.supports_safe_reset:
            meter.reset()
        meter.set_digits(get("digits"))
        meter.set_nplc(get("nplc"))
        if capabilities.supports_line_sync:
            meter.set_line_sync_enabled(get("line_sync"))  # type: ignore[attr-defined]
        if capabilities.supports_autozero:
            meter.set_autozero_enabled(get("autozero"))  # type: ignore[attr-defined]
        voltage_range = get("voltage_range")
        meter.set_autorange(voltage_range <= 0.0)
        if voltage_range > 0.0:
            meter.set_range(voltage_range)
        filter_type = get("filter_type")
        filter_enabled = filter_type != "OFF"
        meter.set_filter_enabled(filter_enabled)
        if filter_enabled:
            if capabilities.supports_filter_count:
                meter.set_filter_count(get("filter_count"))
            meter.set_filter_type(filter_type)  # type: ignore[attr-defined]
        if capabilities.supports_analog_filter:
            meter.set_analog_filter_enabled(get("analog_filter"))
        if capabilities.supports_relative:
            meter.set_relative_value(get("relative_value"))  # type: ignore[attr-defined]
            meter.set_relative_enabled(get("relative_enabled"))
        if capabilities.max_buffer_points is not None and count > capabilities.max_buffer_points:
            raise ValueError(
                f"{type(meter).__name__} supports at most "
                f"{capabilities.max_buffer_points} buffered readings; requested {count}."
            )
        meter.clear_buffer()
        meter.set_buffer_size(count)
        meter.set_buffer_feed_sense()
        meter.set_buffer_feed_continuous_next()
        meter.set_trigger_source(NanovoltmeterTriggerSource.EXT)
        meter.set_trigger_delay(get("trigger_delay"))  # type: ignore[attr-defined]
        meter.set_trigger_count(count)

    def _acquire_pairs(self, parameters: dict[str, Any]) -> list[tuple[float, float]]:
        """Arm the sweep, collect the complete trace, and yield (I, V) pairs.

        Arms the 6221 sweep and initiates the 2182A trigger system. The 6221
        output is expected to have been enabled during :meth:`configure`, so
        this method just starts the programmed sweep. It then waits for the
        6221 sweep-complete service request, reads the 2182A buffer (retrying
        until all *n* readings are available), and yields the
        ``(source_current, voltage)`` pair for each scan point in order.

        Args:
            parameters (dict[str, Any]):
                Step-specific overrides.  Currently unused; present for
                compatibility with the :class:`~TracePlugin` interface.

        Yields:
            (tuple[float, float]):
                ``(current_A, voltage_V)`` pairs in scan order.

        Raises:
            RuntimeError:
                If :meth:`configure` has not been called, or if the sweep
                does not complete within the timeout.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> plugin = Keithley6221_2182APlugin()
            >>> # plugin.connect(); plugin.configure()
            >>> # pts = list(plugin.execute({}))  # requires real hardware
        """
        # ---- Check connected ok ----
        if self._k6221 is None:
            self._log.error(
                f"{self.__class__.__name__}:Not connected — call connect() before execute()."
            )
            raise RuntimeError("Not connected — call connect() before execute().")
        if self._k2182a is None:
            self._log.error(
                f"{self.__class__.__name__}:DIRECT_GPIB mode selected but 2182A is not connected."
            )
            raise RuntimeError("DIRECT_GPIB mode selected but 2182A is not connected.")
        if self._secondary_enabled and self._secondary_nanovoltmeter is None:
            raise RuntimeError("Secondary nanovoltmeter is enabled but not connected.")
        if self._sweep_values is None:
            self._log.error(
                f"{self.__class__.__name__}:Not configured — call configure() before execute()."
            )
            raise RuntimeError("Not configured — call configure() before execute().")

        n = len(self._sweep_values)
        timeout = self._sweep_timeout(n)
        post_sweep_delay = self._post_sweep_delay()
        secondary = self._secondary_nanovoltmeter if self._secondary_enabled else None
        self._secondary_voltages = (math.nan,) * n if secondary is not None else None

        try:
            self._k6221.clear_sweep_complete_event()
            # Give the secondary the primary meter's setup time before the first trigger.
            if secondary is not None and not self._arm_secondary_meter(secondary):
                secondary = None
            self._k2182a.set_buffer_feed_continuous_next()
            self._k2182a.initiate()

            # ---- Start sweep ----
            self._k6221.sweep_init()

            # ---- Wait for sweep to finish ----
            self._log.debug("Waiting up to %.1f s for the 6221 to sweep %d points", timeout, n)
            if not self._k6221.wait_for_sweep_complete_srq(timeout):
                raise RuntimeError(
                    f"6221 did not report Sweep Done for {n} points within {timeout:.1f} s."
                )

            # Allow the final meter readings to reach their buffers.
            time.sleep(post_sweep_delay)

            # ---- Read buffered data from both voltmeters. ----
            voltages = self._read_meter_buffer(
                self._k2182a, n, label="2182A", post_sweep_delay=post_sweep_delay
            )
            if secondary is not None:
                self._read_secondary_buffer(secondary, n, post_sweep_delay)
        except Exception as exc:
            # ---- Attempt a clean abort on any failure. ----
            self._log.error(f"{self.__class__.__name__}: Exception during execute loop {exc}")
            cleanup = [
                self._k6221.sweep_abort,
                partial(self._k6221.enable_output, False),
                self._k2182a.abort,
            ]
            if self._secondary_nanovoltmeter is not None:
                cleanup.append(self._secondary_nanovoltmeter.abort)
            for action in cleanup:
                try:
                    action()
                except (InstrumentError, *_CLEANUP_EXCEPTIONS) as cleanup_error:
                    self._log.error("6221/2182A sweep cleanup failed: %s", cleanup_error)
            raise

        return list(zip(self._sweep_values, voltages, strict=True))

    def _arm_secondary_meter(self, meter: Nanovoltmeter) -> bool:
        """Arm the secondary, retrying any outstanding recovery before use."""
        if self._secondary_needs_recovery and isinstance(meter, Keithley2182A):
            if not self._recover_secondary_meter(meter):
                return False
        try:
            meter.set_buffer_feed_continuous_next()
            meter.initiate()
        except _SECONDARY_IO_ERRORS as exc:
            if not self._handle_secondary_failure(meter, exc):
                raise
            return False
        return True

    def _read_secondary_buffer(self, meter: Nanovoltmeter, count: int, delay: float) -> None:
        """Publish a complete secondary buffer or retain the NaNs for this sweep."""
        try:
            self._secondary_voltages = self._read_meter_buffer(
                meter, count, label="Secondary nanovoltmeter", post_sweep_delay=delay
            )
        except (*_SECONDARY_IO_ERRORS, _IncompleteMeterBuffer, ValueError) as exc:
            if not self._handle_secondary_failure(meter, exc):
                raise

    def _handle_secondary_failure(self, meter: Nanovoltmeter, error: Exception) -> bool:
        """Recover the optional parallel 2182A without interrupting the primary sweep."""
        if self._secondary_trigger_mode is not SecondaryTriggerMode.PARALLEL or not isinstance(
            meter, Keithley2182A
        ):
            return False
        self._log.warning(
            "Secondary nanovoltmeter (%s) acquisition failed; recording NaNs for this sweep: %s",
            self._secondary_resource,
            error,
        )
        self._secondary_needs_recovery = True
        self._recover_secondary_meter(meter)
        return True

    def _recover_secondary_meter(self, meter: Keithley2182A) -> bool:
        """Clear the secondary 2182A and track whether it is ready to arm."""
        try:
            meter.recover_buffered_acquisition()
        except _SECONDARY_IO_ERRORS as exc:
            self._log.warning(
                "Secondary nanovoltmeter (%s) recovery failed; will retry before the next sweep: %s",
                self._secondary_resource,
                exc,
            )
            return False
        self._secondary_needs_recovery = False
        self._log.info("Secondary nanovoltmeter (%s) recovered.", self._secondary_resource)
        return True

    def _sweep_timeout(self, count: int) -> float:
        """Budget for all conversions and range changes that can hold up the source."""
        point_time = self.eval_float(self._source_delay) + self._primary_measurement_time()
        autorange_margin = _AUTORANGE_MARGIN if self._voltage_range <= 0.0 else 0.0
        if (
            self._secondary_enabled
            and self._secondary_trigger_mode is SecondaryTriggerMode.DAISY_CHAIN
        ):
            point_time += self._secondary_measurement_time()
            if self._secondary_voltage_range <= 0.0:
                autorange_margin += _AUTORANGE_MARGIN
        return _TIMEOUT_MIN + count * (_SWEEP_TIMEOUT_FACTOR * point_time + autorange_margin)

    def _read_meter_buffer(
        self,
        meter: Nanovoltmeter,
        count: int,
        *,
        label: str,
        post_sweep_delay: float,
    ) -> tuple[float, ...]:
        """Read a complete meter buffer, allowing its final reading to settle."""
        read_deadline = time.monotonic() + max(_TIMEOUT_MIN, post_sweep_delay * count)
        while True:
            readings = meter.read_buffer(count=count)
            if len(readings) == count:
                return readings
            if time.monotonic() > read_deadline:
                raise _IncompleteMeterBuffer(
                    f"{label} returned {len(readings)} readings but expected {count} "
                    f"after waiting {post_sweep_delay:.2f} s beyond sweep completion."
                )
            time.sleep(_POLL_INTERVAL)

    def _post_sweep_delay(self) -> float:
        """Allow time for the final readings in the configured trigger wiring."""
        primary_time = self._primary_measurement_time()
        if not self._secondary_enabled:
            return max(_POST_SWEEP_DELAY_MIN, primary_time)

        secondary_time = self._secondary_measurement_time()
        if self._secondary_trigger_mode is SecondaryTriggerMode.DAISY_CHAIN:
            return max(_POST_SWEEP_DELAY_MIN, primary_time + secondary_time)
        return max(_POST_SWEEP_DELAY_MIN, primary_time, secondary_time)

    def _primary_measurement_time(self) -> float:
        """Estimate the time for one primary reading, including enabled filtering."""
        filter_multiplier = (
            self._filter_count if self._filter_type is DigitalFilterType.REPEAT else 1
        )
        analog_multiplier = 2 if self._analog_filter else 1
        # After reset the 2182A uses two A/D cycles per reading (Front Autozero).
        line_sync_delay = _LINE_PERIOD if self._line_sync and self._nplc >= 1.0 else 0.0
        return (
            self.eval_float(self._trigger_delay)
            + line_sync_delay
            + 2 * self._nplc * _LINE_PERIOD * filter_multiplier * analog_multiplier
        )

    def _secondary_measurement_time(self) -> float:
        """Estimate the time for one secondary reading, including enabled filtering."""
        driver = _NANOVOLTMETER_DRIVERS[self._secondary_driver]
        capabilities = driver.CAPABILITIES
        filter_multiplier = (
            self._secondary_filter_count
            if self._secondary_filter_type in capabilities.counted_filter_types
            else 1
        )
        analog_multiplier = (
            capabilities.analog_filter_time_multiplier if self._secondary_analog_filter else 1.0
        )
        conversion_cycles = 2 if driver is Keithley2182A else 1
        line_sync_delay = (
            _LINE_PERIOD
            if (
                capabilities.supports_line_sync
                and self._secondary_line_sync
                and self._secondary_nplc >= 1.0
            )
            else 0.0
        )
        return (
            self.eval_float(self._secondary_trigger_delay)
            + line_sync_delay
            + conversion_cycles
            * self._secondary_nplc
            * _LINE_PERIOD
            * filter_multiplier
            * analog_multiplier
        )

    def _parallel_overrun_warning(self) -> str | None:
        """Return a warning when parallel secondary acquisition may overrun."""
        if (
            not self._secondary_enabled
            or self._secondary_trigger_mode is not SecondaryTriggerMode.PARALLEL
        ):
            return None
        secondary_time = self._secondary_measurement_time()
        trigger_interval = self._primary_measurement_time() + self.eval_float(self._source_delay)
        if secondary_time <= trigger_interval:
            return None
        return (
            "Potential secondary nanovoltmeter measurement overrun in parallel trigger mode: "
            f"the secondary conversion is estimated at {secondary_time:.4g} s, but only "
            f"{trigger_interval:.4g} s is available before the next trigger. Increase the "
            "primary integration/filter time or source delay, reduce the secondary "
            "integration/filter time, or use daisy-chain triggering."
        )

    def disconnect(self) -> None:
        """Disable the 6221 output and close all instrument connections.

        Always attempts to disable the 6221 output before closing
        connections, even if a previous operation failed.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> plugin = Keithley6221_2182APlugin()
            >>> plugin.disconnect()
            >>> plugin.status is TraceStatus.IDLE
            True
        """
        self._set_status(TraceStatus.DISCONNECTING)
        for instr in (self._k6221, self._k2182a, self._secondary_nanovoltmeter):
            if instr is not None:
                try:
                    if instr is self._k6221:
                        instr.enable_output(False)
                except _CLEANUP_EXCEPTIONS:
                    pass
                try:
                    instr.disconnect()
                except _CLEANUP_EXCEPTIONS:
                    pass
        self._k6221 = None
        self._k2182a = None
        self._secondary_nanovoltmeter = None
        self._secondary_voltages = None
        self._secondary_needs_recovery = False
        self._sweep_values = None
        self._nominal_sweep_values = None
        self._set_status(TraceStatus.IDLE)

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        """Serialise the plugin configuration to a JSON-compatible dict.

        Extends the base :meth:`~TracePlugin.to_json` dict with all
        instrument and measurement settings.

        Returns:
            (dict[str, Any]):
                JSON-serialisable configuration dictionary.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> plugin = Keithley6221_2182APlugin()
            >>> d = plugin.to_json()
            >>> d["compliance"]
            10.0
            >>> d["connection_mode"]
            'via_6221_serial'
        """
        data = super().to_json()
        data["resource_6221"] = self._6221_resource
        data["resource_2182a"] = self._2182a_resource
        data["connection_mode"] = self._connection_mode.value
        data["compliance_mode"] = self._compliance_mode.value
        data["compliance"] = self._compliance
        data["compliance_resistance"] = self._compliance_resistance
        data["source_delay"] = self._source_delay
        data["source_range_mode"] = self._source_range_mode.value
        data["source_range"] = self._source_range
        data["differential_mode"] = self._differential_mode
        if self._differential_mode:
            data["differential_conductance"] = self._differential_conductance
            data["delta_current"] = self._delta_current
        data["nplc"] = self._nplc
        data["voltage_range"] = self._voltage_range
        data["filter_type"] = self._filter_type.value
        # Retained so older readers can still interpret newly saved configs.
        data["filter_enabled"] = self._filter_type is not DigitalFilterType.OFF
        data["filter_count"] = self._filter_count
        data["trigger_delay"] = self._trigger_delay
        data["line_sync"] = self._line_sync
        data["autozero"] = self._autozero
        data["analog_filter"] = self._analog_filter
        data["relative_enabled"] = self._relative_enabled
        data["relative_value"] = self._relative_value
        data["digits"] = self._digits
        data["output_tlink"] = self._output_tlink
        data["input_tlink"] = self._input_tlink
        secondary: dict[str, Any] = {"enabled": self._secondary_enabled}
        if self._secondary_enabled:
            secondary.update(
                {
                    "driver": self._secondary_driver,
                    "resource": self._secondary_resource,
                    "prefix": self._secondary_prefix.strip() or "secondary",
                    "trigger_mode": self._secondary_trigger_mode.value,
                    "nplc": self._secondary_nplc,
                    "voltage_range": self._secondary_voltage_range,
                    "filter_type": self._secondary_filter_type.lower(),
                    "filter_count": self._secondary_filter_count,
                    "trigger_delay": self._secondary_trigger_delay,
                    "line_sync": self._secondary_line_sync,
                    "autozero": self._secondary_autozero,
                    "analog_filter": self._secondary_analog_filter,
                    "relative_enabled": self._secondary_relative_enabled,
                    "relative_value": self._secondary_relative_value,
                    "digits": self._secondary_digits,
                }
            )
        data["secondary_nanovoltmeter"] = secondary
        return data

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        """Restore plugin settings from *data*.

        Args:
            data (dict[str, Any]):
                Serialised plugin dict as produced by :meth:`to_json`.
        """
        super()._restore_from_json(data)
        self._restore_source_settings(data)
        self._restore_primary_meter_settings(data)
        self._restore_secondary_meter_settings(data.get("secondary_nanovoltmeter", {}))

    def _restore_source_settings(self, data: dict[str, Any]) -> None:
        """Restore connection, current-source, and trigger-link settings."""
        self._6221_resource = data.get("resource_6221", self._6221_resource)
        self._2182a_resource = data.get("resource_2182a", self._2182a_resource)
        self._connection_mode = self._saved_enum(
            data, "connection_mode", self._connection_mode, ConnectionMode
        )
        self._compliance_mode = self._saved_enum(
            data, "compliance_mode", self._compliance_mode, ComplianceMode
        )
        self._compliance = data.get("compliance", self._compliance)
        self._compliance_resistance = data.get("compliance_resistance", self._compliance_resistance)
        self._source_delay = data.get("source_delay", self._source_delay)
        self._source_range_mode = self._saved_enum(
            data, "source_range_mode", self._source_range_mode, SourceRangeMode
        )
        self._source_range = float(data.get("source_range", self._source_range))
        self._differential_mode = bool(data.get("differential_mode", self._differential_mode))
        if self._differential_mode:
            self._differential_conductance = bool(
                data.get("differential_conductance", self._differential_conductance)
            )
            self._delta_current = data.get("delta_current", self._delta_current)
        self._output_tlink = int(data.get("output_tlink", self._output_tlink))
        self._input_tlink = int(data.get("input_tlink", self._input_tlink))

    def _saved_enum(self, data: dict[str, Any], key: str, current: Any, enum_type: Any) -> Any:
        """Return a saved enum member, retaining *current* for an invalid value."""
        value = data.get(key, current.value)
        try:
            return enum_type(value)
        except ValueError:
            self._log.warning(
                "Unknown %s value %r in saved config; falling back to default (%s).",
                key,
                value,
                current.value,
            )
            return current

    def _restore_primary_meter_settings(self, data: dict[str, Any]) -> None:
        """Restore primary 2182A measurement settings."""
        self._nplc = float(data.get("nplc", self._nplc))
        self._voltage_range = float(data.get("voltage_range", self._voltage_range))
        filter_type_str = data.get("filter_type")
        if filter_type_str is None:
            self._filter_type = (
                DigitalFilterType.REPEAT
                if data.get("filter_enabled", False)
                else DigitalFilterType.OFF
            )
        else:
            try:
                restored_filter = DigitalFilterType(filter_type_str)
                if restored_filter not in {
                    DigitalFilterType.OFF,
                    DigitalFilterType.REPEAT,
                    DigitalFilterType.WINDOW,
                }:
                    raise ValueError(filter_type_str)
                self._filter_type = restored_filter
            except ValueError:
                self._log.warning(
                    "Unknown filter_type value %r in saved config; falling back to default (%s).",
                    filter_type_str,
                    self._filter_type.value,
                )
        self._filter_count = int(data.get("filter_count", self._filter_count))
        self._trigger_delay = data.get("trigger_delay", self._trigger_delay)
        self._line_sync = bool(data.get("line_sync", self._line_sync))
        self._autozero = bool(data.get("autozero", self._autozero))
        self._analog_filter = bool(data.get("analog_filter", self._analog_filter))
        self._relative_enabled = bool(data.get("relative_enabled", self._relative_enabled))
        self._relative_value = data.get("relative_value", self._relative_value)
        self._digits = int(data.get("digits", self._digits))

    def _restore_secondary_meter_settings(self, secondary: Any) -> None:
        """Restore the optional secondary nanovoltmeter settings."""
        if not isinstance(secondary, dict):
            self._log.warning("Ignoring invalid secondary_nanovoltmeter configuration.")
            return
        self._secondary_enabled = bool(secondary.get("enabled", False))
        if not self._secondary_enabled:
            return
        driver = str(secondary.get("driver", self._secondary_driver))
        if driver in _NANOVOLTMETER_DRIVERS:
            self._secondary_driver = driver
        else:
            self._log.warning(
                "Unknown secondary nanovoltmeter driver %r; falling back to %s.",
                driver,
                self._secondary_driver,
            )
        self._secondary_resource = str(secondary.get("resource", self._secondary_resource))
        self._secondary_prefix = (
            str(secondary.get("prefix", self._secondary_prefix)).strip() or "secondary"
        )
        self._secondary_trigger_mode = self._saved_enum(
            secondary, "trigger_mode", self._secondary_trigger_mode, SecondaryTriggerMode
        )
        self._secondary_nplc = float(secondary.get("nplc", self._secondary_nplc))
        self._secondary_voltage_range = float(
            secondary.get("voltage_range", self._secondary_voltage_range)
        )
        filter_type = str(secondary.get("filter_type", self._secondary_filter_type)).upper()
        supported_filter_types = _NANOVOLTMETER_DRIVERS[
            self._secondary_driver
        ].CAPABILITIES.filter_types
        if filter_type in supported_filter_types:
            self._secondary_filter_type = filter_type
        else:
            self._secondary_filter_type = (
                _NANOVOLTMETER_DRIVERS[self._secondary_driver].CAPABILITIES.default_filter_type
                or supported_filter_types[0]
            )
            self._log.warning(
                "Unknown secondary filter_type value %r; falling back to %s.",
                filter_type,
                self._secondary_filter_type,
            )
        self._secondary_filter_count = int(
            secondary.get("filter_count", self._secondary_filter_count)
        )
        self._secondary_trigger_delay = secondary.get(
            "trigger_delay", self._secondary_trigger_delay
        )
        self._secondary_line_sync = bool(secondary.get("line_sync", self._secondary_line_sync))
        self._secondary_autozero = bool(secondary.get("autozero", self._secondary_autozero))
        self._secondary_analog_filter = bool(
            secondary.get("analog_filter", self._secondary_analog_filter)
        )
        self._secondary_relative_enabled = bool(
            secondary.get("relative_enabled", self._secondary_relative_enabled)
        )
        self._secondary_relative_value = secondary.get(
            "relative_value", self._secondary_relative_value
        )
        self._secondary_digits = int(secondary.get("digits", self._secondary_digits))

    # ------------------------------------------------------------------
    # Configuration UI
    # ------------------------------------------------------------------

    def _plugin_config_tabs(self) -> QWidget:
        """Return a settings widget with all instrument and measurement controls.

        Returns a :class:`~PyQt6.QtWidgets.QWidget` with four group boxes:

        * **Connection** — connection mode selector and VISA resource fields.
          The mode combo and resource selectors are disabled while the plugin
          is connected (i.e. while :attr:`status` is not
          :attr:`~TraceStatus.IDLE` or :attr:`~TraceStatus.ERROR`) to prevent
          inconsistent runtime state.
        * **Source** — compliance mode and value, source delay, and current
          range drop-down (with SI-formatted range labels).
        * **Measurement** — NPLC combo (0.1 / 1.0 / 10.0 PLC), voltage range
          drop-down, display digits, digital filter, analogue filter, and
          relative mode controls.
        * **Trigger link** — output and input trigger-link line selectors.

        Returns:
            (QWidget):
                Configured settings widget for the *Settings* tab.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from qtpy.QtWidgets import QWidget
            >>> isinstance(Keithley6221_2182APlugin()._plugin_config_tabs(), QWidget)
            True
        """
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(4, 4, 4, 4)

        # ---- Connection group ----
        conn_group = QGroupBox("Connection")
        conn_form = QFormLayout(conn_group)

        mode_combo = QComboBox()
        mode_combo.addItem("Via 6221 serial port", ConnectionMode.VIA_6221_SERIAL)
        mode_combo.addItem("Direct GPIB", ConnectionMode.DIRECT_GPIB)
        mode_combo.setCurrentIndex(
            0 if self._connection_mode is ConnectionMode.VIA_6221_SERIAL else 1
        )

        res_6221 = VisaResourceComboBox(resource_filter=FILTER_GPIB)
        res_6221.setCurrentText(self._6221_resource)

        res_2182a = VisaResourceComboBox(resource_filter=FILTER_GPIB)
        res_2182a.setCurrentText(self._2182a_resource)
        res_2182a_label = QLabel("2182A GPIB resource:")
        res_2182a.setEnabled(self._connection_mode is ConnectionMode.DIRECT_GPIB)
        res_2182a_label.setEnabled(self._connection_mode is ConnectionMode.DIRECT_GPIB)

        connection_widgets = (mode_combo, res_6221, res_2182a)
        update_connection_controls = partial(
            self._update_primary_connection_controls,
            connection_widgets,
            res_2182a,
            res_2182a_label,
        )
        self.status_changed.connect(lambda _: update_connection_controls())
        mode_combo.currentIndexChanged.connect(
            lambda index: self._set_primary_connection_mode(
                mode_combo.itemData(index), res_2182a, res_2182a_label
            )
        )
        res_6221.currentTextChanged.connect(
            lambda text: setattr(self, "_6221_resource", text.strip())
        )
        res_2182a.currentTextChanged.connect(
            lambda text: setattr(self, "_2182a_resource", text.strip())
        )
        update_connection_controls()

        conn_form.addRow("Connection mode:", mode_combo)
        conn_form.addRow("6221 GPIB resource:", res_6221)
        conn_form.addRow(res_2182a_label, res_2182a)
        root_layout.addWidget(conn_group)

        # ---- Source group ----
        src_group = QGroupBox("Source (6221)")
        src_form = QFormLayout(src_group)

        # -- compliance mode selector --
        comp_mode_combo = QComboBox()
        comp_mode_combo.addItem("Fixed voltage", ComplianceMode.VOLTAGE)
        comp_mode_combo.addItem("Resistance (V = |I|×R)", ComplianceMode.RESISTANCE)
        comp_mode_combo.setCurrentIndex(0 if self._compliance_mode is ComplianceMode.VOLTAGE else 1)
        comp_mode_combo.setObjectName("compliance_mode")
        comp_mode_combo.setToolTip(
            "Voltage: a fixed compliance voltage is applied to every sweep point.\n"
            "Resistance: per-point compliance is |current| × compliance resistance."
        )

        is_voltage_compliance = self._compliance_mode is ComplianceMode.VOLTAGE
        compliance_level_label = QLabel("Level (V):" if is_voltage_compliance else "Level (Ω):")
        compliance_level_label.setObjectName("compliance_level_label")
        compliance_level_sb = SISpinBox(
            allow_expressions=True,
            suffix="V" if is_voltage_compliance else "Ω",
            value=self._compliance if is_voltage_compliance else self._compliance_resistance,
        )
        compliance_level_sb.setObjectName("compliance_level")
        compliance_level_sb.setMinimum(0.1)
        compliance_level_sb.setMaximum(105.0 if is_voltage_compliance else 1e9)

        compliance_group = QGroupBox("Compliance")
        compliance_group.setObjectName("compliance_group")
        compliance_layout = QHBoxLayout(compliance_group)
        compliance_layout.addWidget(QLabel("Mode:"))
        compliance_layout.addWidget(comp_mode_combo)
        compliance_layout.addWidget(compliance_level_label)
        compliance_layout.addWidget(compliance_level_sb)

        comp_mode_combo.currentIndexChanged.connect(
            lambda index: self._set_compliance_mode(
                comp_mode_combo.itemData(index), compliance_level_label, compliance_level_sb
            )
        )

        delay_sb = TimeIntervalSpinBox(value=self._source_delay, allow_expressions=True)
        delay_sb.setMinimum(1e-3)
        delay_sb.setMaximum(9999.0)
        delay_sb.setToolTip("Settling delay after each source step before triggering the 2182A.")

        # -- source range combo: stores (SourceRangeMode, float) tuples --
        src_range_combo = SIComboBox(unit="A")
        src_range_combo.addItem("Best (auto, set once)", (SourceRangeMode.BEST, 0.0))
        src_range_combo.addItem("Auto (per-point)", (SourceRangeMode.AUTO, 0.0))
        for rng in _6221_FIXED_RANGES:
            src_range_combo.addItem(SIComboBox.format_si(rng, "A"), (SourceRangeMode.FIXED, rng))
        # Set the current selection: use math.isclose so that JSON round-trips
        # and minor floating-point differences don't prevent the correct item
        # from being re-selected.  _ZERO_CURRENT_THRESHOLD is reserved for
        # zero-current detection in the derived resistance calculation.
        _cur_src_idx = 0
        for _i in range(src_range_combo.count()):
            _mode, _val = src_range_combo.itemData(_i)
            if _mode is self._source_range_mode:
                if _mode is SourceRangeMode.FIXED:
                    if math.isclose(_val, self._source_range, rel_tol=1e-9, abs_tol=1e-30):
                        _cur_src_idx = _i
                        break
                else:
                    _cur_src_idx = _i
                    break
        src_range_combo.setCurrentIndex(_cur_src_idx)
        src_range_combo.setToolTip(
            "Current output range for the 6221.\n"
            "Best: the instrument picks the best fixed range for the whole sweep.\n"
            "Auto: range is re-evaluated at each point.\n"
            "Fixed: a specific range is held for the entire sweep."
        )

        differential_enabled = QCheckBox("Enable alternating delta-current mode")
        differential_enabled.setObjectName("differential_mode")
        differential_enabled.setChecked(self._differential_mode)
        differential_conductance = QCheckBox(
            "Report differential conductance (otherwise differential resistance)"
        )
        differential_conductance.setObjectName("differential_conductance")
        differential_conductance.setChecked(self._differential_conductance)
        differential_conductance.setEnabled(self._differential_mode)
        delta_current = SISpinBox(suffix="A", value=self._delta_current, allow_expressions=True)
        delta_current.setObjectName("delta_current")
        delta_current.setMinimum(1e-15)
        delta_current.setMaximum(0.1)
        delta_current.setEnabled(self._differential_mode)

        compliance_level_sb.valueChanged.connect(self._set_compliance_level)
        delay_sb.valueChanged.connect(lambda value: setattr(self, "_source_delay", value))
        src_range_combo.currentIndexChanged.connect(
            lambda index: self._set_source_range(src_range_combo.itemData(index))
        )
        differential_enabled.toggled.connect(
            lambda enabled: self._set_differential_mode(
                enabled, differential_conductance, delta_current
            )
        )
        differential_conductance.toggled.connect(
            lambda enabled: setattr(self, "_differential_conductance", enabled)
        )
        differential_enabled.toggled.connect(self._refresh_trace_catalog)
        differential_conductance.toggled.connect(self._refresh_trace_catalog)
        delta_current.valueChanged.connect(lambda value: setattr(self, "_delta_current", value))

        src_form.addRow(compliance_group)
        src_form.addRow("Source delay:", delay_sb)
        src_form.addRow("Source range:", src_range_combo)
        src_form.addRow("Differential mode:", differential_enabled)
        src_form.addRow("Delta current:", delta_current)
        src_form.addRow("Differential result:", differential_conductance)
        root_layout.addWidget(src_group)

        # ---- Measurement group ----
        meas_group = QGroupBox("Measurement (2182A)")
        meas_form = QFormLayout(meas_group)

        # -- NPLC combo (2182A only supports 0.1, 1.0, 10.0) --
        nplc_combo = QComboBox()
        for _nplc_val in _2182A_NPLC_OPTIONS:
            nplc_combo.addItem(f"{_nplc_val:g} PLC", _nplc_val)
        _nplc_idx = 0
        for _i, _nv in enumerate(_2182A_NPLC_OPTIONS):
            # NPLC options are 0.1 / 1.0 / 10.0 — 1e-9 absolute tolerance is
            # more than sufficient to match any of these after JSON round-trip.
            if abs(_nv - self._nplc) < 1e-9:
                _nplc_idx = _i
                break
        nplc_combo.setCurrentIndex(_nplc_idx)
        nplc_combo.setToolTip(
            "Integration time in power-line cycles.\nThe 2182A supports 0.1, 1.0, and 10.0 PLC."
        )

        # -- voltage range combo: uses SIComboBox so labels are auto-formatted --
        vrange_combo = SIComboBox(unit="V")
        vrange_combo.addSpecialItem("Auto", 0.0)
        for _vr in _2182A_FIXED_RANGES:
            vrange_combo.addValueItem(_vr)
        vrange_combo.setFloatValue(self._voltage_range)
        vrange_combo.setToolTip("Voltage measurement range for the 2182A.")

        # -- digits combo --
        digits_combo = QComboBox()
        for _d in _2182A_DIGITS_OPTIONS:
            digits_combo.addItem(f"{_d}.5 digits", _d)
        _digits_idx = 0
        for _i, _d in enumerate(_2182A_DIGITS_OPTIONS):
            if _d == self._digits:
                _digits_idx = _i
                break
        digits_combo.setCurrentIndex(_digits_idx)
        digits_combo.setToolTip("Number of display and data digits for the 2182A.")

        trigger_delay_sb = TimeIntervalSpinBox(value=self._trigger_delay, allow_expressions=True)
        trigger_delay_sb.setObjectName("trigger_delay")
        trigger_delay_sb.setMinimum(0.0)
        trigger_delay_sb.setMaximum(999999.999)
        trigger_delay_sb.setToolTip(
            "Delay between the external trigger and the start of the 2182A measurement."
        )
        timing_row = QWidget()
        timing_row.setObjectName("timing_row")
        timing_layout = QHBoxLayout(timing_row)
        timing_layout.setContentsMargins(0, 0, 0, 0)
        timing_layout.addWidget(QLabel("NPLC:"))
        timing_layout.addWidget(nplc_combo)
        timing_layout.addWidget(QLabel("Trigger delay:"))
        timing_layout.addWidget(trigger_delay_sb)

        input_row = QWidget()
        input_row.setObjectName("input_row")
        input_layout = QHBoxLayout(input_row)
        input_layout.setContentsMargins(0, 0, 0, 0)
        input_layout.addWidget(QLabel("Range:"))
        input_layout.addWidget(vrange_combo)
        input_layout.addWidget(QLabel("Digits:"))
        input_layout.addWidget(digits_combo)

        autozero_chk = QCheckBox("Autozero")
        autozero_chk.setObjectName("autozero")
        autozero_chk.setChecked(self._autozero)
        autozero_chk.setToolTip(
            "Enable automatic zero-reference measurements for improved long-term accuracy."
        )

        line_sync_chk = QCheckBox("Line sync")
        line_sync_chk.setObjectName("line_sync")
        line_sync_chk.setChecked(self._line_sync)
        line_sync_chk.setToolTip(
            "Synchronize A/D conversions to the power line to reduce noise. "
            "The 2182A ignores this setting below 1 PLC."
        )
        zero_sync_row = QWidget()
        zero_sync_row.setObjectName("zero_sync_row")
        zero_sync_layout = QHBoxLayout(zero_sync_row)
        zero_sync_layout.setContentsMargins(0, 0, 0, 0)
        zero_sync_layout.addWidget(autozero_chk)
        zero_sync_layout.addWidget(line_sync_chk)

        # -- digital filter --
        filter_type_combo = QComboBox()
        filter_type_combo.setObjectName("digital_filter_type")
        filter_type_combo.addItem("Off", DigitalFilterType.OFF)
        filter_type_combo.addItem("Repeat", DigitalFilterType.REPEAT)
        filter_type_combo.addItem("Window", DigitalFilterType.WINDOW)
        filter_type_combo.setCurrentIndex(list(DigitalFilterType).index(self._filter_type))
        filter_type_combo.setToolTip(
            "Repeat performs the configured number of new conversions; Window uses the moving-window filter."
        )

        filter_count_sb = QSpinBox()
        filter_count_sb.setMinimum(1)
        filter_count_sb.setMaximum(100)
        filter_count_sb.setValue(self._filter_count)
        filter_count_sb.setEnabled(self._filter_type is not DigitalFilterType.OFF)
        filter_count_sb.setToolTip(
            "Number of readings averaged per sample when the digital filter is enabled."
        )
        filter_row = QWidget()
        filter_row.setObjectName("filter_row")
        filter_layout = QHBoxLayout(filter_row)
        filter_layout.setContentsMargins(0, 0, 0, 0)
        filter_layout.addWidget(filter_type_combo)
        filter_layout.addWidget(QLabel("Count:"))
        filter_layout.addWidget(filter_count_sb)

        # -- analogue filter and relative mode --
        analog_filter_chk = QCheckBox()
        analog_filter_chk.setChecked(self._analog_filter)
        analog_filter_chk.setToolTip("Enable the 2182A low-pass analogue filter.")

        relative_chk = QCheckBox("Enabled")
        relative_chk.setChecked(self._relative_enabled)
        relative_chk.setToolTip(
            "Enable 2182A relative (REL) mode — subtracts a reference reading from each measurement."
        )

        relative_value_sb = SISpinBox(
            suffix="V", value=self._relative_value, allow_expressions=True
        )
        relative_value_sb.setObjectName("relative_value")
        relative_value_sb.setMinimum(-120.0)
        relative_value_sb.setMaximum(120.0)
        relative_value_sb.setEnabled(self._relative_enabled)
        relative_value_sb.setToolTip(
            "Voltage reference subtracted from each channel-one measurement in REL mode."
        )
        relative_row = QWidget()
        relative_row.setObjectName("relative_row")
        relative_layout = QHBoxLayout(relative_row)
        relative_layout.setContentsMargins(0, 0, 0, 0)
        relative_layout.addWidget(relative_chk)
        relative_layout.addWidget(QLabel("Level:"))
        relative_layout.addWidget(relative_value_sb)

        nplc_combo.currentIndexChanged.connect(
            lambda index: setattr(self, "_nplc", nplc_combo.itemData(index))
        )
        vrange_combo.valueChanged.connect(lambda value: setattr(self, "_voltage_range", value))
        digits_combo.currentIndexChanged.connect(
            lambda index: setattr(self, "_digits", digits_combo.itemData(index))
        )
        trigger_delay_sb.valueChanged.connect(lambda value: setattr(self, "_trigger_delay", value))
        autozero_chk.toggled.connect(lambda state: setattr(self, "_autozero", state))
        line_sync_chk.toggled.connect(lambda state: setattr(self, "_line_sync", state))
        filter_type_combo.currentIndexChanged.connect(
            lambda index: self._set_primary_filter_type(
                filter_type_combo.itemData(index), filter_count_sb
            )
        )
        filter_count_sb.valueChanged.connect(lambda value: setattr(self, "_filter_count", value))
        analog_filter_chk.toggled.connect(lambda state: setattr(self, "_analog_filter", state))
        relative_chk.toggled.connect(
            lambda state: self._set_primary_relative_enabled(state, relative_value_sb)
        )
        relative_value_sb.valueChanged.connect(
            lambda value: setattr(self, "_relative_value", value)
        )

        meas_form.addRow("Timing:", timing_row)
        meas_form.addRow("Input:", input_row)
        meas_form.addRow("Accuracy:", zero_sync_row)
        meas_form.addRow("Digital filter:", filter_row)
        meas_form.addRow("Analogue filter:", analog_filter_chk)
        meas_form.addRow("Relative mode:", relative_row)
        root_layout.addWidget(meas_group)

        # ---- Trigger link group ----
        trig_group = QGroupBox("Trigger link")
        trig_form = QFormLayout(trig_group)

        out_line_sb = QSpinBox()
        out_line_sb.setMinimum(1)
        out_line_sb.setMaximum(6)
        out_line_sb.setValue(self._output_tlink)
        out_line_sb.setToolTip(
            "Trigger-link line on which the 6221 outputs the 'source ready' "
            "pulse to start a 2182A measurement."
        )

        in_line_sb = QSpinBox()
        in_line_sb.setMinimum(1)
        in_line_sb.setMaximum(6)
        in_line_sb.setValue(self._input_tlink)
        in_line_sb.setToolTip(
            "Trigger-link line on which the 6221 accepts the 'meter complete' "
            "pulse from the 2182A to advance to the next source point."
        )

        out_line_sb.valueChanged.connect(lambda value: setattr(self, "_output_tlink", value))
        in_line_sb.valueChanged.connect(lambda value: setattr(self, "_input_tlink", value))

        trigger_lines_row = QWidget()
        trigger_lines_row.setObjectName("trigger_lines_row")
        trigger_lines_layout = QHBoxLayout(trigger_lines_row)
        trigger_lines_layout.setContentsMargins(0, 0, 0, 0)
        trigger_lines_layout.addWidget(QLabel("6221 → 2182A:"))
        trigger_lines_layout.addWidget(out_line_sb)
        trigger_lines_layout.addWidget(QLabel("2182A → 6221:"))
        trigger_lines_layout.addWidget(in_line_sb)
        trig_form.addRow("Lines:", trigger_lines_row)
        root_layout.addWidget(trig_group)

        root_layout.addStretch()

        pages = FontAwareTabWidget()
        pages.setObjectName("nanovoltmeter_settings_pages")
        secondary_page = self._secondary_config_page()
        for signal in (
            nplc_combo.currentIndexChanged,
            delay_sb.valueChanged,
            trigger_delay_sb.valueChanged,
            filter_type_combo.currentIndexChanged,
            filter_count_sb.valueChanged,
            analog_filter_chk.toggled,
        ):
            signal.connect(lambda _: self._update_secondary_timing_warning(secondary_page))
        pages.addTab(root, "Primary 6221 / 2182A")
        pages.addTab(secondary_page, "Secondary nanovoltmeter")
        return pages

    def _update_primary_connection_controls(
        self,
        controls: Iterable[QWidget],
        secondary_resource: QWidget,
        secondary_label: QWidget,
    ) -> None:
        """Apply connection-state and direct-GPIB constraints to primary controls."""
        disconnected = self._status in (TraceStatus.IDLE, TraceStatus.ERROR)
        for control in controls:
            control.setEnabled(disconnected)
        direct = disconnected and self._connection_mode is ConnectionMode.DIRECT_GPIB
        secondary_resource.setEnabled(direct)
        secondary_label.setEnabled(direct)

    def _set_primary_connection_mode(
        self, mode: ConnectionMode, secondary_resource: QWidget, secondary_label: QWidget
    ) -> None:
        """Store the connection mode and update its dependent resource field."""
        self._connection_mode = mode
        direct = mode is ConnectionMode.DIRECT_GPIB
        secondary_resource.setEnabled(direct)
        secondary_label.setEnabled(direct)

    def _set_compliance_mode(self, mode: ComplianceMode, label: QLabel, level: SISpinBox) -> None:
        """Switch the shared compliance editor between voltage and resistance."""
        self._compliance_mode = mode
        is_voltage = mode is ComplianceMode.VOLTAGE
        level.blockSignals(True)
        label.setText("Level (V):" if is_voltage else "Level (Ω):")
        level.setSuffix("V" if is_voltage else "Ω")
        level.setMaximum(105.0 if is_voltage else 1e9)
        level.setValue(self._compliance if is_voltage else self._compliance_resistance)
        level.blockSignals(False)

    def _set_compliance_level(self, value: float) -> None:
        """Store a compliance editor value in the active mode's setting."""
        if self._compliance_mode is ComplianceMode.VOLTAGE:
            self._compliance = value
        else:
            self._compliance_resistance = value

    def _set_source_range(self, selection: tuple[SourceRangeMode, float]) -> None:
        """Store a source-range combo selection."""
        self._source_range_mode, value = selection
        if self._source_range_mode is SourceRangeMode.FIXED:
            self._source_range = value

    def _set_differential_mode(
        self, enabled: bool, conductance: QWidget, delta_current: QWidget
    ) -> None:
        """Store differential mode and expose its dependent controls."""
        self._differential_mode = enabled
        conductance.setEnabled(enabled)
        delta_current.setEnabled(enabled)

    def _set_primary_filter_type(self, filter_type: DigitalFilterType, count: QSpinBox) -> None:
        """Store the primary filter type and update the count control."""
        self._filter_type = filter_type
        count.setEnabled(filter_type is not DigitalFilterType.OFF)

    def _set_primary_relative_enabled(self, enabled: bool, value: QWidget) -> None:
        """Store primary relative mode and update its value control."""
        self._relative_enabled = enabled
        value.setEnabled(enabled)

    def _secondary_config_page(self) -> QWidget:
        """Build the optional secondary-nanovoltmeter settings page."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)

        enabled = QCheckBox("Use a second nanovoltmeter")
        enabled.setObjectName("secondary_enabled")
        enabled.setChecked(self._secondary_enabled)
        enabled.setToolTip(
            "Acquire a second buffered voltage trace. The meter must be connected "
            "directly by GPIB and wired for the selected trigger-link routing."
        )
        layout.addWidget(enabled)

        controls = QGroupBox("Secondary nanovoltmeter")
        controls.setObjectName("secondary_controls")
        controls.setEnabled(self._secondary_enabled)
        form = QFormLayout(controls)

        driver_combo = QComboBox()
        driver_combo.setObjectName("secondary_driver")
        self._populate_combo(
            driver_combo,
            _NANOVOLTMETER_DRIVER_LABELS,
            self._secondary_driver,
            _NANOVOLTMETER_DRIVER_LABELS.__getitem__,
        )

        resource = VisaResourceComboBox(resource_filter=FILTER_GPIB)
        resource.setObjectName("secondary_resource")
        resource.setCurrentText(self._secondary_resource)

        prefix = QLineEdit(self._secondary_prefix)
        prefix.setObjectName("secondary_prefix")
        prefix.setToolTip("Prefix applied to the secondary V, R, and P trace columns.")

        trigger_mode = QComboBox()
        trigger_mode.setObjectName("secondary_trigger_mode")
        trigger_mode.addItem(
            "Parallel: 6221 triggers both; primary completes",
            SecondaryTriggerMode.PARALLEL,
        )
        trigger_mode.addItem(
            "Daisy-chain: 6221 → primary → secondary → 6221",
            SecondaryTriggerMode.DAISY_CHAIN,
        )
        trigger_mode.setCurrentIndex(trigger_mode.findData(self._secondary_trigger_mode))
        trigger_mode.setToolTip(
            "Both meters use external trigger input. This selection records the physical "
            "wiring and adjusts timing estimation; it does not change meter trigger commands."
        )

        form.addRow("Driver:", driver_combo)
        form.addRow("GPIB resource:", resource)
        form.addRow("Channel prefix:", prefix)
        form.addRow("Trigger wiring:", trigger_mode)

        timing_warning = QLabel()
        timing_warning.setObjectName("secondary_timing_warning")
        timing_warning.setWordWrap(True)
        timing_warning.setStyleSheet("color: #b05a00;")
        form.addRow(timing_warning)

        nplc = QComboBox()
        nplc.setObjectName("secondary_nplc")
        trigger_delay = TimeIntervalSpinBox(
            value=self._secondary_trigger_delay, allow_expressions=True
        )
        trigger_delay.setObjectName("secondary_trigger_delay")
        trigger_delay.setMinimum(0.0)
        trigger_delay.setMaximum(999999.999)
        timing_row = QWidget()
        timing_layout = QHBoxLayout(timing_row)
        timing_layout.setContentsMargins(0, 0, 0, 0)
        timing_layout.addWidget(QLabel("NPLC:"))
        timing_layout.addWidget(nplc)
        timing_layout.addWidget(QLabel("Trigger delay:"))
        timing_layout.addWidget(trigger_delay)

        voltage_range = SIComboBox(unit="V")
        voltage_range.setObjectName("secondary_voltage_range")
        digits = QComboBox()
        digits.setObjectName("secondary_digits")
        input_row = QWidget()
        input_layout = QHBoxLayout(input_row)
        input_layout.setContentsMargins(0, 0, 0, 0)
        input_layout.addWidget(QLabel("Range:"))
        input_layout.addWidget(voltage_range)
        input_layout.addWidget(QLabel("Digits:"))
        input_layout.addWidget(digits)

        autozero = QCheckBox("Autozero")
        autozero.setObjectName("secondary_autozero")
        autozero.setChecked(self._secondary_autozero)
        line_sync = QCheckBox("Line sync")
        line_sync.setObjectName("secondary_line_sync")
        line_sync.setChecked(self._secondary_line_sync)
        accuracy_row = QWidget()
        accuracy_layout = QHBoxLayout(accuracy_row)
        accuracy_layout.setContentsMargins(0, 0, 0, 0)
        accuracy_layout.addWidget(autozero)
        accuracy_layout.addWidget(line_sync)

        filter_type = QComboBox()
        filter_type.setObjectName("secondary_filter_type")
        filter_count = QSpinBox()
        filter_count.setObjectName("secondary_filter_count")
        filter_count.setRange(1, 100)
        filter_count.setValue(self._secondary_filter_count)
        filter_count.setEnabled(self._secondary_filter_type != "OFF")
        filter_row = QWidget()
        filter_layout = QHBoxLayout(filter_row)
        filter_layout.setContentsMargins(0, 0, 0, 0)
        filter_layout.addWidget(filter_type)
        filter_count_label = QLabel("Count:")
        filter_layout.addWidget(filter_count_label)
        filter_layout.addWidget(filter_count)

        analog_filter = QCheckBox()
        analog_filter.setObjectName("secondary_analog_filter")
        analog_filter.setChecked(self._secondary_analog_filter)
        relative_enabled = QCheckBox("Enabled")
        relative_enabled.setObjectName("secondary_relative_enabled")
        relative_enabled.setChecked(self._secondary_relative_enabled)
        relative_value = SISpinBox(
            suffix="V", value=self._secondary_relative_value, allow_expressions=True
        )
        relative_value.setObjectName("secondary_relative_value")
        relative_value.setMinimum(-120.0)
        relative_value.setMaximum(120.0)
        relative_value.setEnabled(self._secondary_relative_enabled)
        relative_row = QWidget()
        relative_layout = QHBoxLayout(relative_row)
        relative_layout.setContentsMargins(0, 0, 0, 0)
        relative_layout.addWidget(relative_enabled)
        relative_layout.addWidget(QLabel("Level:"))
        relative_layout.addWidget(relative_value)

        form.addRow("Timing:", timing_row)
        form.addRow("Input:", input_row)
        form.addRow("Accuracy:", accuracy_row)
        form.addRow("Digital filter:", filter_row)
        form.addRow("Analogue filter:", analog_filter)
        form.addRow("Relative mode:", relative_row)
        layout.addWidget(controls)
        layout.addStretch()

        def update_connection_controls() -> None:
            disconnected = self._status in (TraceStatus.IDLE, TraceStatus.ERROR)
            enabled.setEnabled(disconnected)
            driver_combo.setEnabled(disconnected)
            resource.setEnabled(disconnected)

        def toggle_secondary(state: bool) -> None:
            self._secondary_enabled = state
            controls.setEnabled(state)

        def apply_driver_options() -> None:
            """Expose only settings the selected nanovoltmeter can represent."""
            capabilities = _NANOVOLTMETER_DRIVERS[self._secondary_driver].CAPABILITIES
            nplc_options = capabilities.nplc_values
            range_options = capabilities.fixed_voltage_ranges
            digit_options = capabilities.digit_values
            filter_options = tuple((name.title(), name) for name in capabilities.filter_types)

            for combo in (nplc, voltage_range, digits, filter_type):
                combo.blockSignals(True)
            if self._secondary_nplc not in nplc_options:
                self._secondary_nplc = capabilities.default_nplc or nplc_options[0]
            self._populate_combo(
                nplc,
                nplc_options,
                self._secondary_nplc,
                lambda value: f"{value:g} PLC",
            )
            if self._secondary_voltage_range not in (0.0, *range_options):
                self._secondary_voltage_range = 0.0
            self._populate_combo(
                voltage_range,
                (0.0, *range_options),
                self._secondary_voltage_range,
                lambda value: "Auto" if value == 0.0 else SIComboBox.format_si(value, "V"),
            )
            if self._secondary_digits not in digit_options:
                self._secondary_digits = capabilities.default_digits or digit_options[-1]
            self._populate_combo(
                digits,
                digit_options,
                self._secondary_digits,
                lambda value: f"{value}.5 digits",
            )
            supported_filters = tuple(filter_option for _, filter_option in filter_options)
            if self._secondary_filter_type not in supported_filters:
                self._secondary_filter_type = (
                    capabilities.default_filter_type or supported_filters[0]
                )
            self._populate_combo(
                filter_type,
                supported_filters,
                self._secondary_filter_type,
                str.title,
            )
            for combo in (nplc, voltage_range, digits, filter_type):
                combo.blockSignals(False)

            autozero.setEnabled(capabilities.supports_autozero)
            line_sync.setEnabled(capabilities.supports_line_sync)
            filter_count_label.setEnabled(capabilities.supports_filter_count)
            filter_count.setEnabled(
                capabilities.supports_filter_count and self._secondary_filter_type != "OFF"
            )
            analog_filter.setEnabled(capabilities.supports_analog_filter)
            relative_enabled.setEnabled(capabilities.supports_relative)
            relative_value.setEnabled(
                capabilities.supports_relative and self._secondary_relative_enabled
            )
            if capabilities.relative_limits is not None:
                relative_value.setMinimum(capabilities.relative_limits[0])
                relative_value.setMaximum(capabilities.relative_limits[1])

        def set_driver(index: int) -> None:
            self._secondary_driver = driver_combo.itemData(index)
            apply_driver_options()

        def set_filter_type(index: int) -> None:
            self._secondary_filter_type = filter_type.itemData(index)
            capabilities = _NANOVOLTMETER_DRIVERS[self._secondary_driver].CAPABILITIES
            filter_count.setEnabled(
                capabilities.supports_filter_count and self._secondary_filter_type != "OFF"
            )

        def set_relative_enabled(state: bool) -> None:
            self._secondary_relative_enabled = state
            relative_value.setEnabled(state)

        enabled.toggled.connect(toggle_secondary)
        enabled.toggled.connect(self._refresh_trace_catalog)
        driver_combo.currentIndexChanged.connect(set_driver)
        resource.currentTextChanged.connect(
            lambda text: setattr(self, "_secondary_resource", text.strip())
        )
        prefix.textChanged.connect(lambda text: setattr(self, "_secondary_prefix", text.strip()))
        prefix.textChanged.connect(self._refresh_trace_catalog)
        trigger_mode.currentIndexChanged.connect(
            lambda index: setattr(self, "_secondary_trigger_mode", trigger_mode.itemData(index))
        )
        nplc.currentIndexChanged.connect(
            lambda index: setattr(self, "_secondary_nplc", nplc.itemData(index))
        )
        trigger_delay.valueChanged.connect(
            lambda value: setattr(self, "_secondary_trigger_delay", value)
        )
        voltage_range.valueChanged.connect(
            lambda value: setattr(self, "_secondary_voltage_range", value)
        )
        digits.currentIndexChanged.connect(
            lambda index: setattr(self, "_secondary_digits", digits.itemData(index))
        )
        autozero.toggled.connect(lambda state: setattr(self, "_secondary_autozero", state))
        line_sync.toggled.connect(lambda state: setattr(self, "_secondary_line_sync", state))
        filter_type.currentIndexChanged.connect(set_filter_type)
        filter_count.valueChanged.connect(
            lambda value: setattr(self, "_secondary_filter_count", value)
        )
        analog_filter.toggled.connect(
            lambda state: setattr(self, "_secondary_analog_filter", state)
        )
        relative_enabled.toggled.connect(set_relative_enabled)
        relative_value.valueChanged.connect(
            lambda value: setattr(self, "_secondary_relative_value", value)
        )
        self.status_changed.connect(lambda _: update_connection_controls())
        self._connect_secondary_timing_signals(
            page,
            (
                enabled.toggled,
                trigger_mode.currentIndexChanged,
                nplc.currentIndexChanged,
                trigger_delay.valueChanged,
                filter_type.currentIndexChanged,
                filter_count.valueChanged,
                analog_filter.toggled,
            ),
        )
        update_connection_controls()
        apply_driver_options()
        self._update_secondary_timing_warning(page)
        return page

    @staticmethod
    def _populate_combo(
        combo: QComboBox,
        values: Iterable[Any],
        selected: Any,
        label_for: Callable[[Any], str],
    ) -> None:
        """Replace a combo's value-labelled entries and restore its selection."""
        combo.clear()
        for value in values:
            combo.addItem(label_for(value), value)
        combo.setCurrentIndex(combo.findData(selected))

    def _connect_secondary_timing_signals(self, page: QWidget, signals: Iterable[Any]) -> None:
        """Refresh the timing warning whenever an influencing control changes."""
        for signal in signals:
            signal.connect(lambda _: self._update_secondary_timing_warning(page))

    def _update_secondary_timing_warning(self, page: QWidget) -> None:
        """Refresh the parallel-trigger overrun warning on the settings page."""
        label = page.findChild(QLabel, "secondary_timing_warning")
        if label is None:
            return
        warning = self._parallel_overrun_warning()
        label.setText(warning or "")
        label.setVisible(warning is not None)

    def _about_html(self) -> str:
        """Return an HTML description of the plugin for the *About* tab.

        Returns:
            (str):
                HTML-formatted description string.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> plugin = Keithley6221_2182APlugin()
            >>> "<h3>" in plugin._about_html()
            True
        """
        return (
            "<h3>Keithley 6221 / 2182A &mdash; Synchronised List Sweep</h3>"
            "<p>Drives a Keithley 6221 precision current source and Keithley 2182A "
            "nanovoltmeter in a synchronised list sweep using trigger-link "
            "handshaking.</p>"
            "<p>The complete current list is derived from the active scan generator "
            "and loaded into the 6221 as a custom (<code>LIST</code>) sweep.  After "
            "each source step and settling delay the 6221 asserts a trigger-link pulse "
            "that starts a 2182A voltage measurement.  On completion the 2182A asserts "
            "its meter-complete output which advances the 6221 to the next current "
            "point.  All readings accumulate in the 2182A trace buffer and are "
            "retrieved as a block at the end of the sweep.</p>"
            "<p>In ordinary I-V mode, the optional resistance mean and its standard "
            "error (<code>IV R sem</code>) use &Delta;V / &Delta;I between successive readings, including "
            "the last-to-first pair, to cancel a constant voltage offset. Nonzero "
            "current steps below 1% of the largest absolute step are skipped, as are "
            "zero steps and pairs with missing readings. The standard error accounts for "
            "voltage readings shared by two slopes. Both meters use this rule. "
            "The pointwise resistance column gives V/I.</p>"
            "<h4>Optional secondary nanovoltmeter</h4>"
            "<p>A directly connected Keithley 2182A or legacy Keithley 182 can "
            "acquire the same sweep. "
            "Both meters use external triggering. In <b>parallel</b> wiring the 6221 "
            "triggers both meters and the primary meter advances the 6221. In "
            "<b>daisy-chain</b> wiring the trigger path is 6221 &rarr; primary meter "
            "&rarr; secondary meter &rarr; 6221. After Sweep Done, daisy-chain wiring "
            "allows time for both conversions in sequence. Parallel wiring allows time "
            "for the slower meter and warns when the secondary conversion may overrun "
            "the next trigger.</p>"
            "<p>If a parallel 2182A acquisition fails, the primary data are kept and the "
            "secondary columns contain NaNs for that sweep. The secondary is cleared "
            "so it can be armed again for the next sweep.</p>"
            "<p>Plot and transform channel selectors offer the full configured "
            "IV schema before acquisition, including enabled secondary channels "
            "and differential resistance or conductance.</p>"
            "<h4>Connection modes</h4>"
            "<dl>"
            "<dt><code>Via 6221 serial port</code></dt>"
            "<dd>Commands to the 2182A are relayed through the 6221 using "
            "<code>SYST:COMM:SER:SEND</code> and <code>SYST:COMM:SER:ENT?</code>.  "
            "Only one GPIB connection (to the 6221) is required.</dd>"
            "<dt><code>Direct GPIB</code></dt>"
            "<dd>The 2182A has its own GPIB address and is addressed independently. "
            "Both instruments need a VISA resource string.</dd>"
            "</dl>"
            "<h4>Trigger-link wiring</h4>"
            "<p>Connect the trigger-link cable between the 6221 and 2182A.  Configure "
            "the <b>Output line</b> (6221 &rarr; 2182A) and <b>Input line</b> "
            "(2182A &rarr; 6221) to match the physical wiring on the <b>Trigger link</b> "
            "panel.</p>"
        )
