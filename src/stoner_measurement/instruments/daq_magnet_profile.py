"""Configuration and validated ramp plans for single-axis DAQ magnet supplies."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import ceil, isfinite

import numpy as np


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
class AnalogueInput:
    """A DAQ voltage channel and its engineering-units conversion."""

    channel: str
    gain: float = 1.0
    offset: float = 0.0
    limits: tuple[float, float] = (-10.0, 10.0)
    terminal: str = "DEFAULT"

    @classmethod
    def from_settings(cls, settings: Mapping) -> AnalogueInput:
        item = cls(
            _channel(settings["channel"], "ai"),
            float(settings.get("gain", 1.0)),
            float(settings.get("offset", 0.0)),
            _range(settings.get("limits", (-10.0, 10.0)), "AI voltage range"),
            str(settings.get("terminal", "DEFAULT")).upper(),
        )
        if not isfinite(item.gain) or item.gain == 0.0 or not isfinite(item.offset):
            raise ValueError("Input calibration requires finite coefficients and nonzero gain.")
        if item.terminal not in {"DEFAULT", "RSE", "NRSE", "DIFFERENTIAL", "PSEUDODIFFERENTIAL"}:
            raise ValueError(f"Unknown AI terminal configuration {item.terminal!r}.")
        return item

    def value(self, volts: float) -> float:
        """Return the calibrated value, rejecting saturated or invalid samples."""
        if not self.limits[0] < volts < self.limits[1]:
            raise ValueError(f"Input {self.channel} returned an invalid or saturated value.")
        value = self.offset + self.gain * volts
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
                "units_per_tesla",
                "volts_per_unit",
                "voltage_offset",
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
        profile = cls(
            str(backend),
            _channel(settings.get("output", f"{device}/ao0"), "ao"),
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
        )
        profile.validate()
        return profile

    @property
    def inputs(self) -> tuple[AnalogueInput, ...]:
        """Return the AI channels in the backend's stable sample order."""
        return tuple(
            item
            for item in (self.feedback, self.field, self.current, self.voltage)
            if item is not None
        )

    def validate(self) -> None:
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
        scaling = self.units_per_tesla * self.volts_per_unit
        if not isfinite(scaling) or scaling == 0.0 or not isfinite(self.voltage_offset):
            raise ValueError("The output calibration must be finite and invertible.")
        if self.field is None and (
            self.current is None or not self.tesla_per_amp or not isfinite(self.tesla_per_amp)
        ):
            raise ValueError("Field AI or a calibrated current-derived field estimate is required.")
        if len({item.channel.casefold() for item in self.inputs}) != len(self.inputs):
            raise ValueError("DAQ magnet input channels must be distinct.")
        if self.reversal is not None and (
            self.current is None
            or scaling <= 0
            or not self.field_limits[0] <= 0 <= self.field_limits[1]
        ):
            raise ValueError(
                "Unipolar reversal requires verified coil current, zero field and positive output scaling."
            )
        for value in (*self.field_limits, self.safe_field):
            self.command_voltage(value)

    def command_voltage(self, field: float) -> float:
        """Convert a signed demand to a checked DAQ output voltage."""
        if not self.field_limits[0] <= field <= self.field_limits[1]:
            raise ValueError(f"Field demand {field:g} T is outside configured limits.")
        demand = abs(field) if self.reversal else field
        volts = self.voltage_offset + demand * self.units_per_tesla * self.volts_per_unit
        if not self.output_limits[0] <= volts <= self.output_limits[1]:
            raise ValueError("Field demand exceeds the analogue programming range.")
        return volts

    def demand_from_voltage(self, voltage: float, polarity: int) -> float:
        """Determine initial commanded field from independently measured AO feedback."""
        field = (voltage - self.voltage_offset) / (self.units_per_tesla * self.volts_per_unit)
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
