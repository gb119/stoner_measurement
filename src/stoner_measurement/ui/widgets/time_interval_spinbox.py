"""Spin box for entering and displaying time intervals."""

# pyqtgraph's public override API uses camelCase names.
# pylint: disable=invalid-name

from __future__ import annotations

from decimal import Decimal, DecimalException

import pyqtgraph as pg

from stoner_measurement.ui.widgets.si_spinbox import SISpinBox

__all__ = ["TimeIntervalSpinBox"]

_DISPLAY_UNITS = (
    ("h", Decimal(3600)),
    ("min", Decimal(60)),
    ("s", Decimal(1)),
    ("ms", Decimal("1e-3")),
    ("µs", Decimal("1e-6")),
    ("ns", Decimal("1e-9")),
    ("ps", Decimal("1e-12")),
    ("fs", Decimal("1e-15")),
    ("as", Decimal("1e-18")),
    ("zs", Decimal("1e-21")),
    ("ys", Decimal("1e-24")),
)
_SECONDS_PER_UNIT = dict(_DISPLAY_UNITS)
_UNIT_ALIASES = {
    "sec": "s",
    "secs": "s",
    "second": "s",
    "seconds": "s",
    "m": "min",
    "mins": "min",
    "minute": "min",
    "minutes": "min",
    "hr": "h",
    "hrs": "h",
    "hour": "h",
    "hours": "h",
    "millisecond": "ms",
    "milliseconds": "ms",
    "us": "µs",
    "μs": "µs",
}


class TimeIntervalSpinBox(SISpinBox):
    """Edit intervals in hours, minutes, seconds, or SI fractions of a second.

    ``suffix`` sets the unit for bare input, numeric values, bounds, steps, and
    change signals. It defaults to seconds. For example, ``suffix="min"``
    makes :meth:`value` return ``1.0`` after the user enters ``60 secs``.
    The display chooses the largest unit that keeps the magnitude at least one.
    Set ``siPrefix=False`` to display subsecond values in fractional seconds.

    With ``allow_expressions=True``, runtime expressions remain available
    through :meth:`value`. The unit conversion properties raise :class:`TypeError`
    while an expression is active because the widget cannot evaluate it.
    """

    def __init__(self, *args, suffix: str = "s", siPrefix: bool = True, **kwargs) -> None:
        """Initialise a time interval with the given base unit."""
        super().__init__(*args, suffix=suffix, siPrefix=siPrefix, **kwargs)

    def setOpts(self, **opts) -> None:
        """Set spin box options, normalising any base-unit alias."""
        if "suffix" in opts:
            suffix = opts["suffix"].strip()
            unit = _UNIT_ALIASES.get(suffix.casefold(), suffix)
            if unit not in _SECONDS_PER_UNIT:
                raise ValueError(f"Unrecognised time unit: {suffix!r}")
            opts["suffix"] = unit
        super().setOpts(**opts)

    @property
    def seconds(self) -> float:
        """Return the numeric interval in seconds."""
        return self._value_in("s")

    @property
    def minutes(self) -> float:
        """Return the numeric interval in minutes."""
        return self._value_in("min")

    @property
    def hours(self) -> float:
        """Return the numeric interval in hours."""
        return self._value_in("h")

    def _value_in(self, unit: str) -> float:
        if isinstance(self.value(), str):
            raise TypeError("Evaluate the time interval expression before converting units")
        return float(self.val * _SECONDS_PER_UNIT[self.opts["suffix"]] / _SECONDS_PER_UNIT[unit])

    def interpret(self) -> Decimal | str | bool:
        """Parse the editor text to the configured base unit or a runtime expression."""
        text = self.lineEdit().text().strip()
        numeric_text = text.removeprefix(self.opts["prefix"]).strip()
        base_unit = self.opts["suffix"] or "s"
        try:
            number, prefix, suffix = pg.siParse(numeric_text, self.opts["regex"])
            # pyqtgraph can split a time alias such as 'min' into 'm' and 'in'.
            suffix = prefix + suffix
            unit = _UNIT_ALIASES.get(suffix.casefold(), suffix) or base_unit
            value = Decimal(str(self.opts["evalFunc"](number.replace(",", "."))))
            value = value * _SECONDS_PER_UNIT[unit] / _SECONDS_PER_UNIT[base_unit]
        except (DecimalException, KeyError, TypeError, ValueError):
            return text if self._allow_expressions and text else False
        if (self.opts["finite"] or self.opts["int"]) and not value.is_finite():
            return False
        return value

    def formatText(self) -> str:
        """Format the interval in the most suitable display unit."""
        unit = self.opts["suffix"] or "s"
        seconds = self.val * _SECONDS_PER_UNIT[unit]
        if seconds.is_finite() and seconds:
            units = _DISPLAY_UNITS if self.opts["siPrefix"] else _DISPLAY_UNITS[:3]
            unit, _ = next((item for item in units if abs(seconds) >= item[1]), units[-1])

        scaled_value = float(seconds / _SECONDS_PER_UNIT[unit])
        decimals = self.opts["decimals"]
        locale = self.locale()
        number = locale.toString(scaled_value, "g", decimals).replace(locale.groupSeparator(), "")
        prefix = self.opts["prefix"]
        return self.opts["format"].format(
            value=self.value(),
            scaledValue=scaled_value,
            scaledValueString=number,
            decimals=decimals,
            prefix=prefix,
            prefixGap=" " if prefix else "",
            suffix=unit,
            suffixGap=" ",
            siPrefix="",
        )

    def editingFinishedEvent(self) -> None:
        """Commit the edit and normalise the display even if the value is unchanged."""
        if self.lineEdit().text() == self.lastText:
            return
        value = self.interpret()
        if value is not False and self.valueInRange(value):
            self.setValue(value)
        if self.lineEdit().text() != self.lastText:
            self.updateText()
