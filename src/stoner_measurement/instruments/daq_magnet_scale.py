"""Evaluate NI MAX calibrations while retaining physical-voltage limits."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import isfinite
from operator import neg

import numpy as np
from scipy.optimize import brentq

# DAQmx scaled units are user-supplied labels. Normalise the units used by the
# magnet engine, with the multiplier that converts a scaled value to SI.
_UNITS = {
    "t": ("T", 1.0),
    "tesla": ("T", 1.0),
    "mt": ("T", 1e-3),
    "ut": ("T", 1e-6),
    "g": ("T", 1e-4),
    "gauss": ("T", 1e-4),
    "v": ("V", 1.0),
    "volt": ("V", 1.0),
    "volts": ("V", 1.0),
    "mv": ("V", 1e-3),
    "a": ("A", 1.0),
    "amp": ("A", 1.0),
    "amps": ("A", 1.0),
    "ampere": ("A", 1.0),
    "amperes": ("A", 1.0),
    "ma": ("A", 1e-3),
    "ua": ("A", 1e-6),
}


def _interpolate(value, x0, x1, y0, y1):
    return y0 + (value - x0) * (y1 - y0) / (x1 - x0)


@dataclass(frozen=True)
class MagnetScale:
    """A snapshot of a named NI scale, with results expressed in SI units."""

    name: str
    input_unit: str
    output_unit: str
    coefficients: tuple[float, ...] = ()
    knots: tuple[float, ...] = ()
    values: tuple[float, ...] = ()

    @classmethod
    def from_ni(cls, scale) -> MagnetScale:
        """Copy the forward calibration from an NI-DAQmx Scale."""
        label = scale.scaled_units.strip().lower().replace("μ", "u").replace("µ", "u")
        input_unit = {"VOLTS": "V", "AMPS": "A"}.get(scale.pre_scaled_units.name)
        if input_unit is None or label not in _UNITS:
            raise ValueError(f"NI scale {scale.name!r} needs recognised electrical and SI units.")
        output_unit, factor = _UNITS[label]
        kind = scale.scale_type.name
        if kind == "LINEAR":
            coefficients = (scale.lin_y_intercept, scale.lin_slope)
        elif kind == "POLYNOMIAL":
            coefficients = tuple(scale.poly_forward_coeff)
        elif kind in {"MAP_RANGES", "TABLE"}:
            if kind == "MAP_RANGES":
                pairs = (
                    (scale.map_pre_scaled_min, scale.map_scaled_min),
                    (scale.map_pre_scaled_max, scale.map_scaled_max),
                )
            else:
                pairs = tuple(
                    zip(scale.table_pre_scaled_vals, scale.table_scaled_vals, strict=True)
                )
            if len(pairs) < 2 or not all(isfinite(x) and isfinite(y * factor) for x, y in pairs):
                raise ValueError(f"NI scale {scale.name!r} has invalid calibration points.")
            knots, values = zip(*sorted(pairs), strict=True)
            if any(left >= right for left, right in zip(knots, knots[1:], strict=False)):
                raise ValueError(f"NI scale {scale.name!r} repeats a pre-scaled value.")
            if min(values) == max(values):
                raise ValueError(f"NI scale {scale.name!r} is constant.")
            return cls(
                scale.name, input_unit, output_unit, (), knots, tuple(y * factor for y in values)
            )
        else:
            raise ValueError(f"NI scale {scale.name!r} has unsupported type {kind}.")
        coefficients = tuple(value * factor for value in coefficients)
        if not any(coefficients[1:]) or not all(map(isfinite, coefficients)):
            raise ValueError(f"NI scale {scale.name!r} has invalid coefficients.")
        return cls(scale.name, input_unit, output_unit, coefficients)

    def bounds(self, limits: tuple[float, float]) -> tuple[float, float]:
        """Intersect the equipment limits with the scale's calibration domain."""
        low, high = limits
        if self.knots:
            low, high = max(low, self.knots[0]), min(high, self.knots[-1])
        if low >= high:
            raise ValueError(f"NI scale {self.name!r} has no range inside the configured limits.")
        return low, high

    def value(self, raw: float) -> float:
        """Convert a pre-scaled sample without clipping outside the calibration."""
        if self.knots:
            if not self.knots[0] <= raw <= self.knots[-1]:
                raise ValueError(f"Value {raw:g} is outside NI scale {self.name!r}.")
            index = min(bisect_right(self.knots, raw) - 1, len(self.knots) - 2)
            return _interpolate(
                raw,
                self.knots[index],
                self.knots[index + 1],
                self.values[index],
                self.values[index + 1],
            )
        value = 0.0
        for coefficient in reversed(self.coefficients):
            value = value * raw + coefficient
        if not isfinite(value):
            raise ValueError(f"NI scale {self.name!r} returned a non-finite value.")
        return value

    def validate_inverse(self, limits: tuple[float, float]) -> None:
        """Require an unambiguous inverse over the usable output range."""
        low, high = self.bounds(limits)
        if self.knots:
            turning_points = (x for x in self.knots if low < x < high)
        else:
            derivative = np.polynomial.Polynomial(self.coefficients).deriv()
            turning_points = sorted(
                float(root.real)
                for root in derivative.roots()
                if abs(root.imag) < 1e-9 and low < root.real < high
            )
        ordered = sorted({low, high, *turning_points})
        values = [self.value(x) for x in ordered]
        steps = np.diff(values)
        if not (np.all(steps > 0) or np.all(steps < 0)):
            raise ValueError(f"NI scale {self.name!r} is not invertible within the output limits.")

    def inverse(self, value: float, limits: tuple[float, float]) -> float:
        """Convert a requested SI value within a validated output range."""
        low, high = self.bounds(limits)
        first, last = self.value(low), self.value(high)
        if not min(first, last) <= value <= max(first, last):
            raise ValueError(f"Demand {value:g} is outside NI scale {self.name!r}.")
        if len(self.coefficients) == 2:
            offset, gain = self.coefficients
            return min(high, max(low, (value - offset) / gain))
        if self.knots:
            key = neg if first > last else None
            start = max(0, bisect_right(self.knots, low) - 1)
            stop = bisect_left(self.knots, high) + 1
            index = bisect_right(self.values, -value if key else value, start, stop, key=key) - 1
            index = min(max(index, start), stop - 2)
            raw = _interpolate(
                value,
                self.values[index],
                self.values[index + 1],
                self.knots[index],
                self.knots[index + 1],
            )
            return min(high, max(low, raw))
        return float(brentq(lambda raw: self.value(raw) - value, low, high))
