"""Configuration and validated ramp plans for single-axis DAQ magnet supplies."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import ceil, isfinite

import numpy as np

from stoner_measurement.instruments.daq_magnet_scale import MagnetScale


def _range(value, name: str) -> tuple[float, float]:
    low, high = (float(item) for item in value)
    if not isfinite(low) or not isfinite(high) or low >= high:
        raise ValueError(f"{name} requires increasing finite bounds.")
    return low, high


def _channel(value: str, family: str) -> str:
    device, _, line = value.strip("/").partition("/")
    if not device or not line or ":" in line or "," in line or not line.lower().startswith(family):
        raise ValueError(f"Expected a single physical {family} channel, got {value!r}.")
    return f"{device}/{line}"


def _level(settings: Mapping, name: str) -> bool:
    value = settings.get(name, True)
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a YAML boolean.")
    return value


@dataclass(frozen=True)
class VoltageSource:
    """Select a physical channel, global channel or channel in a saved task."""

    name: str
    global_channel: str = ""
    task: str = ""
    task_channel: str = ""
    scale: str = ""

    @classmethod
    def from_settings(cls, settings: str | Mapping, family: str) -> VoltageSource:
        """Parse the legacy channel string or a named DAQmx resource."""
        if isinstance(settings, str):
            settings = {"channel": settings}
        physical = str(settings.get("channel", "")).strip()
        global_channel = str(settings.get("global_channel", "")).strip()
        task = str(settings.get("task", "")).strip()
        task_channel = str(settings.get("task_channel", "")).strip()
        scale = str(settings.get("scale", "")).strip()
        if sum(map(bool, (physical, global_channel, task))) != 1 or (task_channel and not task):
            raise ValueError("Select exactly one physical channel, global channel or NI MAX task.")
        name = _channel(physical, family) if physical else global_channel or task_channel or task
        return cls(name, global_channel, task, task_channel, scale)

    @property
    def needs_resolution(self) -> bool:
        """Return whether connection must consult NI MAX metadata."""
        return bool(self.global_channel or self.task or self.scale)


@dataclass(frozen=True)
class AnalogueInput:
    """A DAQ voltage channel and its engineering-units conversion."""

    channel: str
    gain: float = 1.0
    offset: float = 0.0
    limits: tuple[float, float] = (-10.0, 10.0)
    terminal: str | None = "DEFAULT"
    source: VoltageSource | None = None
    scale: MagnetScale | None = None

    @classmethod
    def from_settings(cls, settings: Mapping) -> AnalogueInput:
        source = VoltageSource.from_settings(settings, "ai")
        default_terminal = None if source.task or source.global_channel else "DEFAULT"
        terminal = settings.get("terminal", default_terminal)
        item = cls(
            source.name,
            float(settings.get("gain", 1.0)),
            float(settings.get("offset", 0.0)),
            _range(settings.get("limits", (-10.0, 10.0)), "AI voltage range"),
            str(terminal).upper() if terminal is not None else default_terminal,
            source,
        )
        if not isfinite(item.gain) or item.gain == 0.0 or not isfinite(item.offset):
            raise ValueError("Input calibration requires finite coefficients and nonzero gain.")
        if item.terminal not in {
            None,
            "DEFAULT",
            "RSE",
            "NRSE",
            "DIFF",
            "PSEUDO_DIFF",
            "DIFFERENTIAL",
            "PSEUDODIFFERENTIAL",
        }:
            raise ValueError(f"Unknown AI terminal configuration {item.terminal!r}.")
        return item

    def value(self, volts: float) -> float:
        """Return the calibrated value, rejecting saturated or invalid samples."""
        if not self.limits[0] < volts < self.limits[1]:
            raise ValueError(f"Input {self.channel} returned an invalid or saturated value.")
        value = self.scale.value(volts) if self.scale else self.offset + self.gain * volts
        if not isfinite(value):
            raise ValueError(f"Input {self.channel} returned a non-finite calibrated value.")
        return value


@dataclass(frozen=True)
class Reversal:
    """Digital reversal mapping with independent permission and position feedback."""

    output: str
    permission: str
    position: str
    positive_level: bool
    permission_level: bool
    positive_feedback: bool
    max_switch_current: float
    settle_seconds: float
    negative_output: str | None = None
    pulse_seconds: float = 0.0

    @classmethod
    def from_settings(cls, settings: Mapping) -> Reversal:
        reversal = cls(
            _channel(settings["output"], "port"),
            _channel(settings["permission"], "port"),
            _channel(settings["position"], "port"),
            _level(settings, "positive_level"),
            _level(settings, "permission_level"),
            _level(settings, "positive_feedback"),
            float(settings["max_switch_current"]),
            float(settings["settle_seconds"]),
            _channel(settings["negative_output"], "port")
            if settings.get("negative_output")
            else None,
            float(settings.get("pulse_seconds", 0.0)),
        )
        lines = (reversal.output, reversal.permission, reversal.position)
        if reversal.negative_output:
            lines += (reversal.negative_output,)
        if len({line.casefold() for line in lines}) != len(lines) or not all(
            "/line" in line for line in lines
        ):
            raise ValueError("Reversal requires independent digital lines.")
        if not all(
            isfinite(value) and value >= 0
            for value in (
                reversal.max_switch_current,
                reversal.settle_seconds,
                reversal.pulse_seconds,
            )
        ):
            raise ValueError("Reversal thresholds and times must be finite and nonnegative.")
        if reversal.settle_seconds == 0 or bool(reversal.negative_output) != (
            reversal.pulse_seconds > 0
        ):
            raise ValueError(
                "Specify a confirmation timeout and both pulse lines when using pulse mode."
            )
        return reversal


@dataclass(frozen=True)
class FieldSegment:
    """A requested field, slew rate in T/s, and measurement flag."""

    target: float
    rate: float
    measure: bool = True


@dataclass(frozen=True)
class MagnetProfile:
    """Validated configuration for an externally regulated single-axis supply."""

    backend: str
    output: str
    feedback: AnalogueInput
    field: AnalogueInput | None
    current: AnalogueInput | None
    voltage: AnalogueInput | None
    tesla_per_amp: float | None
    output_limits: tuple[float, float]
    field_limits: tuple[float, float]
    command_kind: str
    units_per_tesla: float
    volts_per_unit: float
    voltage_offset: float
    maximum_rate: float
    sample_rate: float
    settle_tolerance: float
    settle_dwell: float
    max_sample_age: float
    feedback_tolerance: float
    safe_field: float
    calibration: str
    sample_clock: str
    max_samples: int
    reversal: Reversal | None
    output_source: VoltageSource | None = None
    output_scale: MagnetScale | None = None
    supply_field_scale_name: str = ""
    supply_field_scale: MagnetScale | None = None
    has_voltage_calibration: bool = True
    has_field_calibration: bool = True

    @classmethod
    def from_settings(cls, settings: Mapping) -> MagnetProfile:
        """Load simulation defaults or a complete commissioned hardware profile."""
        backend = settings.get("backend", "simulated")
        if backend not in {"simulated", "nidaqmx"}:
            raise ValueError("Choose the simulated or nidaqmx magnet backend.")
        device = str(settings.get("device", "SimulatedMagnet"))
        if backend == "nidaqmx":
            required = {
                "output",
                "feedback",
                "output_limits",
                "field_limits",
                "command_kind",
                "maximum_rate",
                "sample_rate",
                "settle_tolerance",
                "settle_dwell",
                "max_sample_age",
                "feedback_tolerance",
                "safe_field",
                "calibration",
            }
            missing = sorted(required - settings.keys())
            if missing or settings.get("commissioned") is not True:
                detail = ", ".join(missing) or "commissioned output behaviour"
                raise ValueError(f"The NI magnet profile requires {detail}.")
        field = settings.get(
            "field", {"channel": f"{device}/ai1"} if backend == "simulated" else None
        )
        current = settings.get("current")
        voltage = settings.get("voltage")
        current_scale = settings.get("tesla_per_amp")
        reversal = settings.get("reversal")
        output = VoltageSource.from_settings(settings.get("output", f"{device}/ao0"), "ao")
        supply_field_scale = str(settings.get("supply_field_scale", "")).strip()
        profile = cls(
            str(backend),
            output.name,
            AnalogueInput.from_settings(settings.get("feedback", {"channel": f"{device}/ai0"})),
            AnalogueInput.from_settings(field) if field is not None else None,
            AnalogueInput.from_settings(current) if current is not None else None,
            AnalogueInput.from_settings(voltage) if voltage is not None else None,
            float(current_scale) if current_scale is not None else None,
            _range(settings.get("output_limits", (-5.0, 5.0)), "AO voltage range"),
            _range(settings.get("field_limits", (-1.0, 1.0)), "Field range"),
            str(settings.get("command_kind", "current")),
            float(settings.get("units_per_tesla", 1.0)),
            float(settings.get("volts_per_unit", 1.0)),
            float(settings.get("voltage_offset", 0.0)),
            float(settings.get("maximum_rate", 2.0)),
            float(settings.get("sample_rate", 100.0)),
            float(settings.get("settle_tolerance", 0.005)),
            float(settings.get("settle_dwell", 0.05)),
            float(settings.get("max_sample_age", 0.5)),
            float(settings.get("feedback_tolerance", 0.02)),
            float(settings.get("safe_field", 0.0)),
            str(settings.get("calibration", "simulation")),
            str(settings.get("sample_clock", "")),
            int(settings.get("max_samples", 100_000)),
            Reversal.from_settings(reversal) if reversal is not None else None,
            output_source=output,
            supply_field_scale_name=supply_field_scale,
            has_voltage_calibration=backend == "simulated"
            or {"volts_per_unit", "voltage_offset"} <= settings.keys(),
            has_field_calibration=backend == "simulated" or "units_per_tesla" in settings,
        )
        if backend == "simulated" and profile.needs_resolution:
            raise ValueError("Named DAQmx resources and scales require the nidaqmx backend.")
        profile.validate(allow_unresolved=True)
        return profile

    @property
    def inputs(self) -> tuple[AnalogueInput, ...]:
        """Return the AI channels in the backend's stable sample order."""
        return tuple(
            item
            for item in (self.feedback, self.field, self.current, self.voltage)
            if item is not None
        )

    @property
    def needs_resolution(self) -> bool:
        """Return whether named DAQmx resources need resolving on connect."""
        return bool(
            (self.output_source and self.output_source.needs_resolution)
            or self.supply_field_scale_name
            or any(item.source and item.source.needs_resolution for item in self.inputs)
        )

    @property
    def _supply_unit(self) -> str:
        return "A" if self.command_kind == "current" else "V"

    @property
    def _command_field_scale(self) -> MagnetScale | None:
        scale = self.supply_field_scale
        return scale if scale and scale.input_unit == self._supply_unit else None

    def validate(self, *, allow_unresolved: bool = False) -> None:
        """Check the profile and endpoint conversions before creating DAQ tasks."""
        if self.command_kind not in {"current", "voltage"} or not self.calibration.strip():
            raise ValueError("Supply programming mode and calibration revision are required.")
        positive = (
            self.maximum_rate,
            self.sample_rate,
            self.settle_tolerance,
            self.max_sample_age,
            self.feedback_tolerance,
            self.settle_dwell,
        )
        if (
            not all(isfinite(value) and value > 0 for value in positive)
            or not 2 <= self.max_samples <= 1_000_000
        ):
            raise ValueError("Invalid DAQ rate, settling parameters or buffer size.")
        if self.field is None and (
            self.current is None
            or not (
                self.supply_field_scale_name
                or self.supply_field_scale
                or (self.tesla_per_amp and isfinite(self.tesla_per_amp))
            )
        ):
            raise ValueError("Field AI or a calibrated current-derived field estimate is required.")
        if self.reversal and (
            self.current is None or not self.field_limits[0] <= 0 <= self.field_limits[1]
        ):
            raise ValueError("Unipolar reversal requires measured coil current and a zero field.")
        if allow_unresolved and self.needs_resolution:
            return
        if len({item.channel.casefold() for item in self.inputs}) != len(self.inputs):
            raise ValueError("DAQ magnet input channels must be distinct.")
        if self.output.casefold() in {item.channel.casefold() for item in self.inputs}:
            raise ValueError("Programming output and analogue inputs must use distinct channels.")
        self._validate_calibration()
        if self.reversal and self.command_voltage(
            max(self.field_limits, key=abs)
        ) <= self.command_voltage(0.0):
            raise ValueError("Unipolar reversal requires positive output scaling.")
        for value in (*self.field_limits, self.safe_field):
            self.command_voltage(value)

    def _validate_calibration(self) -> None:
        if self.output_scale:
            if self.output_scale.input_unit != "V" or self.output_scale.output_unit not in {
                "T",
                self._supply_unit,
            }:
                raise ValueError(
                    f"The NI output scale must map DAQ volts to T or {self._supply_unit}."
                )
            self.output_scale.validate_inverse(self.output_limits)
        elif not (
            self.has_voltage_calibration
            and self.volts_per_unit
            and isfinite(self.volts_per_unit)
            and isfinite(self.voltage_offset)
        ):
            raise ValueError("Set volts_per_unit and voltage_offset or select an NI output scale.")

        if not self.output_scale or self.output_scale.output_unit != "T":
            if self._command_field_scale:
                self._command_field_scale.validate_inverse(self._programming_limits())
            elif not (
                self.has_field_calibration
                and self.units_per_tesla
                and isfinite(self.units_per_tesla)
            ):
                raise ValueError(
                    "Set units_per_tesla or select a compatible NI supply field scale."
                )
        if self.field is None:
            current_scale = self.supply_field_scale
            if self.current is None or (
                not (current_scale and current_scale.input_unit == "A")
                and not (self.tesla_per_amp and isfinite(self.tesla_per_amp))
            ):
                raise ValueError(
                    "Field AI or a calibrated current-derived field estimate is required."
                )

    def _programming_limits(self) -> tuple[float, float]:
        scale = self.output_scale
        if scale:
            low, high = scale.bounds(self.output_limits)
            ends = (scale.value(low), scale.value(high))
        else:
            low, high = self.output_limits
            ends = (
                (low - self.voltage_offset) / self.volts_per_unit,
                (high - self.voltage_offset) / self.volts_per_unit,
            )
        return min(ends), max(ends)

    def field_from_current(self, current: float) -> float:
        """Estimate field from calibrated current in amps."""
        scale = self.supply_field_scale
        if scale and scale.input_unit == "A":
            return scale.value(current)
        return current * self.tesla_per_amp

    def command_voltage(self, field: float) -> float:
        """Convert a signed demand to a checked DAQ output voltage."""
        if not self.field_limits[0] <= field <= self.field_limits[1]:
            raise ValueError(f"Field demand {field:g} T is outside configured limits.")
        demand = abs(field) if self.reversal else field
        scale = self.output_scale
        if scale and scale.output_unit == "T":
            return scale.inverse(demand, self.output_limits)
        field_scale = self._command_field_scale
        supply = (
            field_scale.inverse(demand, self._programming_limits())
            if field_scale
            else demand * self.units_per_tesla
        )
        volts = (
            scale.inverse(supply, self.output_limits)
            if scale
            else self.voltage_offset + supply * self.volts_per_unit
        )
        if not isfinite(volts) or not self.output_limits[0] <= volts <= self.output_limits[1]:
            raise ValueError("Field demand exceeds the analogue programming range.")
        return volts

    def demand_from_voltage(self, voltage: float, polarity: int) -> float:
        """Determine initial commanded field from independently measured AO feedback."""
        output = self.output_scale
        programmed = (
            output.value(voltage)
            if output
            else (voltage - self.voltage_offset) / self.volts_per_unit
        )
        if output and output.output_unit == "T":
            field = programmed
        elif self._command_field_scale:
            field = self._command_field_scale.value(programmed)
        else:
            field = programmed / self.units_per_tesla
        if self.reversal:
            field = polarity * max(0.0, field)
        clipped = float(np.clip(field, *self.field_limits))
        if abs(self.command_voltage(clipped) - voltage) > self.feedback_tolerance:
            raise ValueError("Initial output feedback is outside the calibrated range.")
        return clipped

    def segments(
        self, start: float, recipe: Sequence[FieldSegment]
    ) -> tuple[np.ndarray, np.ndarray]:
        """Build a bounded waveform and matching segment indices."""
        blocks = []
        stages = []
        prior = start
        total = 1
        self.command_voltage(start)
        for segment in recipe:
            self.command_voltage(segment.target)
            if not 0 < segment.rate <= self.maximum_rate:
                raise ValueError(
                    f"Field rate must be greater than zero and at most {self.maximum_rate:g} T/s."
                )
            count = max(1, ceil(abs(segment.target - prior) * self.sample_rate / segment.rate))
            total += count
            if total > self.max_samples:
                raise ValueError("The field waveform exceeds the configured finite buffer.")
            blocks.append(np.linspace(prior, segment.target, count + 1)[1:])
            stages.append(np.full(count, len(stages), dtype=int))
            prior = segment.target
        if not blocks:
            raise ValueError("A field operation requires at least one segment.")
        return np.concatenate(([start], *blocks)), np.concatenate(([-1], *stages))
