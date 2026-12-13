"""Set, scan, sweep and monitor a configured NI-DAQmx magnet provider."""

from __future__ import annotations

import math
from contextlib import ExitStack, contextmanager
from time import monotonic

import pandas as pd
from qtpy.QtWidgets import QCheckBox, QComboBox, QFormLayout, QWidget

from stoner_measurement.core.controller_providers import ControllerUnavailable
from stoner_measurement.core.plugin_outputs import ScalarOutput, TraceOutput
from stoner_measurement.core.run_operations import current_run, operation_run
from stoner_measurement.core.trace_data import TraceData
from stoner_measurement.daq_magnet_control.engine import DaqMagnetService, FieldSettleTimeout
from stoner_measurement.daq_magnet_control.provider import (
    DAQ_MAGNET_PROVIDER_ID,
    DEFAULT_DAQ_MAGNET_INSTANCE,
)
from stoner_measurement.instruments.daq_magnet_profile import FieldSegment
from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.plugins.monitor.base import MonitorPlugin
from stoner_measurement.plugins.state_scan.base import StateScanPlugin
from stoner_measurement.plugins.state_sweep.base import StateSweepPlugin
from stoner_measurement.sweep.multisegment_ramp_generator import MultiSegmentRampSweepGenerator
from stoner_measurement.ui.widgets import SISpinBox

_READINGS = {
    "field": ("Measured field", "T"),
    "demand": ("Field demand", "T"),
    "output_voltage": ("Programming voltage feedback", "V"),
    "supply_current": ("Supply current", "A"),
    "supply_voltage": ("Supply voltage", "V"),
    "time": ("Field sample UTC time", "s"),
    "index": ("Field sample index", ""),
}
_DIAGNOSTICS = ("x", "point", "stage", "seconds", "field", "disposition")
_SAMPLE_COLUMNS = (
    "x",
    "field",
    "demand",
    "output_voltage",
    "supply_current",
    "supply_voltage",
    "utc_time",
    "index",
    "segment",
    "source",
    "clock",
    "operation_id",
)


def _reading(sample, key):
    if sample is None:
        return math.nan
    return sample.timestamp.timestamp() if key == "time" else getattr(sample, key)


def _trace(columns, rows=(), *, x_name, x_unit, y, units):
    return TraceData(
        pd.DataFrame(rows, columns=columns),
        column_roles={key: "x" if key == "x" else "y" if key == y else "z" for key in columns},
        names={"x": x_name},
        units={"x": x_unit, **units},
    )


class _DaqFieldPlugin:
    """Shared instance selection and sample outputs."""

    required_controller_providers = frozenset({DAQ_MAGNET_PROVIDER_ID})

    def __init__(self, parent=None):
        super().__init__(parent)
        self.controller_instance = DEFAULT_DAQ_MAGNET_INSTANCE
        self.sample = None
        self.operation = None

    def _service(self) -> DaqMagnetService:
        if self.sequence_engine is None:
            raise ControllerUnavailable(
                "Attach this step to a Stoner sequence with a DAQ magnet profile."
            )
        return self.sequence_engine.require_controller(self.controller_instance, DaqMagnetService)

    def _connected_service(self) -> DaqMagnetService:
        service = self._service()
        if service.state.connection == "disconnected":
            service.connect().result(5.0)
        if service.state.connection != "connected":
            raise RuntimeError(service.state.message or "The DAQ magnet is unavailable.")
        return service

    def field_value(self, key: str) -> float:
        """Return a named sample reading or NaN when unavailable."""
        return _reading(self.sample, key)

    def declared_outputs(self):
        outputs = super().declared_outputs()
        var = self.instance_name
        outputs.values.update(
            {
                f"{var}:{label}": ScalarOutput(f"{var}.field_value({key!r})", units)
                for key, (label, units) in _READINGS.items()
            }
        )
        return outputs

    def validate(self):
        if self.sequence_engine is not None:
            self._service()
        return super().validate()

    def to_json(self):
        return {**super().to_json(), "controller_instance": self.controller_instance}

    def _restore_from_json(self, data):
        super()._restore_from_json(data)
        self.controller_instance = str(data.get("controller_instance", self.controller_instance))

    def _settings_form(self, parent=None):
        widget = QWidget(parent)
        form = QFormLayout(widget)
        combo = QComboBox(widget)
        registry = getattr(self.sequence_engine, "controller_registry", None)
        if registry is not None:
            for instance in registry.instances:
                if instance.provider_id == DAQ_MAGNET_PROVIDER_ID:
                    combo.addItem(registry.label(instance), instance.instance_id)
        index = combo.findData(self.controller_instance)
        if index < 0:
            combo.addItem(f"{self.controller_instance} (unavailable)", self.controller_instance)
            index = combo.count() - 1
        combo.setCurrentIndex(index)
        combo.currentIndexChanged.connect(
            lambda item: setattr(self, "controller_instance", combo.itemData(item))
        )
        form.addRow("DAQ magnet", combo)
        return widget, form

    def _quantity_editor(self, widget, form, attribute, label, unit, *, positive=False):
        editor = SISpinBox(
            widget,
            value=getattr(self, attribute),
            suffix=unit,
            siPrefix=True,
            allow_expressions=True,
        )
        if positive:
            editor.setMinimum(0)
        editor.sigValueChanged.connect(lambda spin: setattr(self, attribute, spin.value()))
        form.addRow(label, editor)

    def _move(self, value, rate, settle_timeout):
        with operation_run() as run:
            self.operation = self._connected_service().begin(
                (FieldSegment(value, rate),),
                run=run,
                settle_timeout=settle_timeout,
            )
            try:
                return self.operation.result()
            finally:
                if not self.operation.terminal:
                    self.operation.request_cancel()


class DaqSetFieldCommand(_DaqFieldPlugin, CommandPlugin):
    """Ramp a configured DAQ magnet to a signed field and hold it.

    Select the magnet instance, field in tesla and slew rate in T/s. When
    Wait for settling is enabled, later steps start after fresh field readback
    has stayed within the rig tolerance for its configured dwell. With it
    disabled, the run owns the submitted operation and may continue immediately.
    The service holds the verified output after a successful move.

    Attributes:
        target (float | str): Signed target field in T or sequence expression.
        rate (float | str): Positive slew rate in T/s or sequence expression.
        sample (FieldSample | None): Final reading from a completed settled move.

    Examples:
        Configure a command named ``field`` in Stoner, then set its target.

        >>> field.target = 0.02  # doctest: +SKIP
        >>> field()  # doctest: +SKIP
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.target = 0.0
        self.rate = 0.1
        self.settle_seconds = 30.0
        self.wait_for_settling = True

    @property
    def name(self):
        return "DAQ Set Field"

    def execute(self):
        self.sample = None
        target = self.eval_float(self.target)
        rate = self.eval_float(self.rate)
        timeout = self.eval_float(self.settle_seconds)
        if self.wait_for_settling:
            self.sample = self._move(target, rate, timeout)
            return
        self.operation = self._connected_service().begin(
            (FieldSegment(target, rate),),
            run=current_run(),
            settle_timeout=timeout,
        )

    def config_widget(self, parent=None):
        widget, form = self._settings_form(parent)
        self._quantity_editor(widget, form, "target", "Target field", "T")
        self._quantity_editor(widget, form, "rate", "Ramp rate", "T/s", positive=True)
        self._quantity_editor(
            widget, form, "settle_seconds", "Settling timeout", "s", positive=True
        )
        check = QCheckBox("Wait for settling", widget)
        check.setChecked(self.wait_for_settling)
        check.toggled.connect(lambda enabled: setattr(self, "wait_for_settling", enabled))
        form.addRow(check)
        return widget

    def to_json(self):
        return {
            **super().to_json(),
            "target": self.target,
            "rate": self.rate,
            "settle_seconds": self.settle_seconds,
            "wait_for_settling": self.wait_for_settling,
        }

    def _restore_from_json(self, data):
        super()._restore_from_json(data)
        self.target = data.get("target", 0.0)
        self.rate = data.get("rate", 0.1)
        self.settle_seconds = data.get("settle_seconds", 30.0)
        self.wait_for_settling = bool(data.get("wait_for_settling", True))


class DaqFieldScanPlugin(_DaqFieldPlugin, StateScanPlugin):
    """Move to each field target before running its nested measurements.

    Use the Scan tab to choose signed setpoints in tesla. The selected magnet
    confirms a fresh settled reading for each move before its children run.
    The default is to fail on a settling timeout. Only recoverable settling
    timeouts can be skipped, and skipped targets are recorded in a separate trace.

    Attributes:
        rate (float | str): Slew rate in T/s.
        skip_unsettled (bool): Skip a point whose output is verified but field did not settle.
        skipped_points (TraceData): Separate diagnostic table of unsettled targets.

    Examples:
        >>> scan.skip_unsettled = True  # doctest: +SKIP
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rate = 0.1
        self.skip_unsettled = False
        self.skipped_points = self._diagnostics()

    @property
    def name(self):
        return "DAQ Field Scan"

    @property
    def state_name(self):
        return "Field setpoint"

    @property
    def units(self):
        return "T"

    @staticmethod
    def _diagnostics():
        return _trace(
            _DIAGNOSTICS,
            x_name="Requested field",
            x_unit="T",
            y="field",
            units={"field": "T", "seconds": "s"},
        )

    def _reset_iteration_state(self, initial_index=0):
        super()._reset_iteration_state(initial_index)
        self.skipped_points = self._diagnostics()

    def set_state(self, value):
        self.sample = None
        self.sample = self._move(value, self.eval_float(self.rate), self.settle_timeout)

    def get_state(self):
        return self.field_value("field")

    def is_at_target(self):
        return self.sample is not None

    def _ramp_to_scan_point(self):
        started = monotonic()
        self.timed_out = False
        try:
            self.set_state(float(self.value))
        except FieldSettleTimeout:
            self.timed_out = True
            samples = self.operation.samples()
            self.sample = samples[-1] if samples else None
            self._readback = self.get_state()
            self.skipped_points.append_row(
                dict(
                    zip(
                        _DIAGNOSTICS,
                        (
                            self.value,
                            self.ix,
                            self.stage,
                            monotonic() - started,
                            self._readback,
                            "skipped" if self.skip_unsettled else "aborted",
                        ),
                        strict=True,
                    )
                )
            )
            self.meas_flag = False
            if not self.skip_unsettled:
                raise
            return False
        self._readback = self.get_state()
        self.state_reached.emit(self._readback)
        return True

    def _plugin_config_tabs(self):
        widget, form = self._settings_form()
        self._quantity_editor(widget, form, "rate", "Ramp rate", "T/s", positive=True)
        skip = QCheckBox("Skip recoverable settling timeouts", widget)
        skip.setChecked(self.skip_unsettled)
        skip.toggled.connect(lambda checked: setattr(self, "skip_unsettled", checked))
        form.addRow(skip)
        return widget

    def declared_outputs(self):
        outputs = super().declared_outputs()
        var = self.instance_name
        outputs.traces[f"{var}.skipped_points"] = TraceOutput(
            f"{var}.skipped_points",
            schema_factory=self._diagnostics,
        )
        return outputs

    def to_json(self):
        return {**super().to_json(), "rate": self.rate, "skip_unsettled": self.skip_unsettled}

    def _restore_from_json(self, data):
        super()._restore_from_json(data)
        self.rate = data.get("rate", 0.1)
        self.skip_unsettled = bool(data.get("skip_unsettled", False))


class DaqFieldSweepPlugin(_DaqFieldPlugin, StateSweepPlugin):
    """Acquire child measurements during a finite hardware-timed field waveform.

    Enter signed segment targets and rates in T and T/s on the Sweep tab.
    The magnet worker controls timing independently of nested measurements.
    Only measuring segments start children. Each result uses the mean field
    over the child's host-time acquisition window. Cross-segment and unmatched
    windows are flagged, and the original field samples are retained.

    Attributes:
        field_samples (TraceData): Raw acquisition timing and calibrated field trace.
        association (str): Association quality of the current measurement window.
        missed_samples (int): Field samples passed while a child or pacing gate was active.

    Examples:
        >>> sweep.sweep_generator.segments = [(0.1, 0.05, True)]  # doctest: +SKIP
    """

    _sweep_generator_class = MultiSegmentRampSweepGenerator

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scope = None
        self._last_end = -math.inf
        self._last_index = -1
        self._stages = ()
        self.association = ""
        self.missed_samples = 0
        self.acquisition_start = math.nan
        self.acquisition_end = math.nan

    @property
    def name(self):
        return "DAQ Field Sweep"

    @property
    def state_name(self):
        return "Field during acquisition"

    @property
    def units(self):
        return "T"

    def _plugin_config_tabs(self):
        return self._settings_form()[0]

    def _begin_sweep(self):
        self.operation = self.sample = None
        self._last_end = -math.inf
        self._last_index = -1
        self.association = ""
        self.missed_samples = 0
        self.acquisition_start = self.acquisition_end = math.nan
        self._scope = ExitStack()
        try:
            run = self._scope.enter_context(operation_run())
            service = self._connected_service()
            generator = self.sweep_generator
            self._stages = tuple(
                FieldSegment(self.eval_float(target), self.eval_float(rate), measure)
                for target, rate, measure in generator.segments
            )
            self._poll_period = self.eval_float(generator.poll_seconds)
            if not math.isfinite(self._poll_period) or self._poll_period < 0:
                raise ValueError("The sweep point interval must be finite and nonnegative.")
            if not self.start_from_current_value:
                rate = (
                    service.profile.maximum_rate
                    if generator.start_rate is None
                    else self.eval_float(generator.start_rate)
                )
                self._move(
                    self.eval_float(generator.start),
                    rate,
                    self.eval_float(generator.start_timeout_seconds),
                )
            self._sweep_deadline = monotonic() + self.sweep_timeout
            self.operation = service.begin(self._stages, run=run)
        except BaseException:
            self._end_sweep()
            raise

    def _end_sweep(self):
        try:
            if self.operation is not None and not self.operation.terminal:
                self.operation.request_cancel()
                if not self.operation.wait_terminal(5.0):
                    raise TimeoutError("The DAQ sweep did not confirm stopping.")
        finally:
            if self._scope is not None:
                self._scope.close()
                self._scope = None

    def __next__(self):
        operation = self.operation
        if operation is None:
            return False
        cursor = self._last_end
        while not operation.terminal:
            if monotonic() >= self._sweep_deadline:
                raise TimeoutError("DAQ field sweep exceeded its configured timeout.")
            sample = operation.next_sample(cursor, 0.05)
            if sample is None:
                continue
            cursor = sample.monotonic_time
            if sample.segment < 0 or not self._stages[sample.segment].measure:
                continue
            if monotonic() - cursor > self._service().profile.max_sample_age:
                continue
            self.missed_samples += max(0, sample.index - self._last_index - 1)
            self._last_index = sample.index
            self.ix += 1
            self.stage, self.sample = sample.segment, sample
            self.readback, self.value, self.meas_flag = sample.field, sample.demand, True
            return True
        operation.result()
        self.missed_samples += sum(
            sample.index > self._last_index
            and sample.segment >= 0
            and self._stages[sample.segment].measure
            for sample in operation.samples()
        )
        return False

    @contextmanager
    def point_hook_scope(self):
        with super().point_hook_scope() as scope:
            self.acquisition_start = monotonic()
            yield scope
            self.acquisition_end = monotonic()
            self._last_end = max(self.acquisition_end, self.acquisition_start + self._poll_period)
            samples = self.operation.samples(self.acquisition_start, self.acquisition_end)
            if any(sample.segment != self.stage for sample in samples):
                self.association, self.readback = "segment boundary", math.nan
            elif samples:
                self.association = "interval mean"
                self.readback = sum(sample.field for sample in samples) / len(samples)
            elif (
                self.acquisition_end - self.sample.monotonic_time
                <= self._service().profile.max_sample_age
                and not self.operation.terminal
            ):
                self.association, self.readback = "opening sample", self.sample.field
            else:
                self.association, self.readback = "unmatched", math.nan

    def _collected_state_value(self):
        return self.readback

    def field_value(self, key):
        if key == "field":
            return self.readback
        return super().field_value(key)

    @property
    def field_samples(self):
        samples = self.operation.samples() if self.operation is not None else ()
        rows = [
            (
                s.monotonic_time,
                s.field,
                s.demand,
                s.output_voltage,
                s.supply_current,
                s.supply_voltage,
                s.timestamp.timestamp(),
                s.index,
                s.segment,
                s.source,
                s.clock,
                s.operation_id,
            )
            for s in samples
            if s.index >= 0
        ]
        return _trace(
            _SAMPLE_COLUMNS,
            rows,
            x_name="Host monotonic time",
            x_unit="s",
            y="field",
            units={
                "field": "T",
                "demand": "T",
                "output_voltage": "V",
                "supply_current": "A",
                "supply_voltage": "V",
                "utc_time": "s",
            },
        )

    def declared_outputs(self):
        outputs = super().declared_outputs()
        var = self.instance_name
        outputs.traces[f"{var}.field_samples"] = TraceOutput(
            f"{var}.field_samples",
            schema_factory=lambda: _trace(
                _SAMPLE_COLUMNS,
                x_name="Host monotonic time",
                x_unit="s",
                y="field",
                units={
                    "field": "T",
                    "demand": "T",
                    "output_voltage": "V",
                    "supply_current": "A",
                    "supply_voltage": "V",
                    "utc_time": "s",
                },
            ),
        )
        for name, label, unit in (
            ("association", "Field association", ""),
            ("missed_samples", "Field samples passed", ""),
            ("acquisition_start", "Acquisition start", "s"),
            ("acquisition_end", "Acquisition end", "s"),
        ):
            outputs.values[f"{var}:{label}"] = ScalarOutput(f"{var}.{name}", unit)
        return outputs

    def get_state(self):
        return self.readback

    def is_at_target(self):
        return self.operation is not None and self.operation.terminal

    def set_state(self, value):
        service = self._connected_service()
        self.sample = self._move(value, service.profile.maximum_rate, 30.0)


class DaqFieldMonitorPlugin(_DaqFieldPlugin, MonitorPlugin):
    """Read a DAQ magnet's latest sample without claiming the field output.

    Select a configured magnet. The monitor exposes measured field, demand,
    programming voltage, optional supply readbacks, and sample time and index.
    Missing or stale samples return NaN. The service identifies independent and
    current-derived field readings in its sample metadata.

    Examples:
        >>> values = field_monitor.read()  # doctest: +SKIP
    """

    @property
    def name(self):
        return "DAQ Field Monitor"

    @property
    def quantity_names(self):
        return list(_READINGS)

    @property
    def units(self):
        return {key: unit for key, (_, unit) in _READINGS.items()}

    def field_value(self, key):
        try:
            service = self._service()
        except ControllerUnavailable:
            return math.nan
        state = service.state
        sample = state.sample if state.connection == "connected" else None
        if (
            sample is not None
            and monotonic() - sample.monotonic_time > service.profile.max_sample_age
        ):
            sample = None
        return _reading(sample, key)

    def read(self):
        return {key: self.field_value(key) for key in _READINGS}

    def config_widget(self, parent=None):
        return self._settings_form(parent)[0]
