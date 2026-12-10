"""Tests for editing and displaying time intervals."""

from __future__ import annotations

import pytest
from qtpy.QtCore import QLocale, Qt

from stoner_measurement.ui import SISpinBox, TimeIntervalSpinBox


@pytest.mark.parametrize(
    ("text", "seconds", "display"),
    [
        ("60s", 60.0, "1 min"),
        ("60 sec", 60.0, "1 min"),
        ("60 secs", 60.0, "1 min"),
        ("60 seconds", 60.0, "1 min"),
        ("1 m", 60.0, "1 min"),
        ("1 minute", 60.0, "1 min"),
        ("90 min", 5400.0, "1.5 h"),
        ("1 h", 3600.0, "1 h"),
        ("1 hr", 3600.0, "1 h"),
        ("1 hour", 3600.0, "1 h"),
        ("1 HOURS", 3600.0, "1 h"),
        ("1ms", 0.001, "1 ms"),
        ("1.5e-3 s", 0.0015, "1.5 ms"),
        ("2 us", 2e-6, "2 µs"),
        ("-120 seconds", -120.0, "-2 min"),
        ("59 s", 59.0, "59 s"),
        ("0 h", 0.0, "0 s"),
    ],
)
def test_commits_units_and_formats_the_interval(managed_qt_widget, text, seconds, display):
    spin = managed_qt_widget(TimeIntervalSpinBox(locale=QLocale.c()))
    spin.lineEdit().setText(text)
    spin.editingFinishedEvent()

    assert isinstance(spin, SISpinBox)
    assert spin.lineEdit().text() == display
    assert spin.seconds == pytest.approx(seconds)
    assert spin.minutes == pytest.approx(seconds / 60)
    assert spin.hours == pytest.approx(seconds / 3600)
    assert all(isinstance(value, float) for value in (spin.seconds, spin.minutes, spin.hours))


def test_keyboard_commits_and_normalises_equivalent_units(managed_qt_widget, qtbot):
    spin = managed_qt_widget(TimeIntervalSpinBox(value=60, locale=QLocale.c()))
    spin.show()
    spin.lineEdit().selectAll()
    qtbot.keyClicks(spin.lineEdit(), "90 secs")
    with qtbot.waitSignal(spin.valueChanged) as change:
        qtbot.keyClick(spin.lineEdit(), Qt.Key.Key_Return)
    assert change.args == [90.0]
    assert spin.lineEdit().text() == "1.5 min"

    spin.lineEdit().selectAll()
    qtbot.keyClicks(spin.lineEdit(), "90 seconds")
    assert spin.lineEdit().text() == "90 seconds"
    qtbot.keyClick(spin.lineEdit(), Qt.Key.Key_Return)

    assert spin.value() == 90.0
    assert spin.lineEdit().text() == "1.5 min"


def test_base_unit_controls_bare_input_limits_steps_and_signals(managed_qt_widget, qtbot):
    spin = managed_qt_widget(TimeIntervalSpinBox())
    spin.setOpts(suffix="minute", value=30, bounds=(0, 120), step=1, locale=QLocale.c())
    spin.lineEdit().setText("1.5 h")
    with qtbot.waitSignal(spin.valueChanged) as change:
        spin.editingFinishedEvent()
    assert change.args == [90.0]
    assert spin.value() == 90.0
    assert spin.seconds == 5400.0

    spin.lineEdit().setText("3 h")
    spin.editingFinishedEvent()
    assert spin.value() == 90.0

    spin.lineEdit().setText("2")
    spin.editingFinishedEvent()
    spin.stepBy(1)
    assert spin.value() == 3.0
    assert spin.lineEdit().text() == "3 min"


def test_locale_and_optional_subsecond_scaling(managed_qt_widget):
    spin = managed_qt_widget(TimeIntervalSpinBox(locale=QLocale("de_DE"), siPrefix=False))
    spin.lineEdit().setText("1,5 ms")
    spin.editingFinishedEvent()

    assert spin.seconds == pytest.approx(0.0015)
    assert spin.lineEdit().text() == "0,0015 s"


def test_unknown_units_are_rejected(managed_qt_widget):
    spin = managed_qt_widget(TimeIntervalSpinBox(value=60, locale=QLocale.c()))
    spin.lineEdit().setText("1 m/s")
    spin.editingFinishedEvent()

    assert spin.seconds == 60.0
    assert spin.lineEdit().text() == "1 min"


def test_optional_runtime_expression_can_be_replaced_with_interval(managed_qt_widget):
    spin = managed_qt_widget(
        TimeIntervalSpinBox(value=60, allow_expressions=True, locale=QLocale.c())
    )
    spin.lineEdit().setText("settling_time / 2")
    spin.editingFinishedEvent()
    assert spin.value() == "settling_time / 2"
    with pytest.raises(TypeError, match="time interval expression"):
        _ = spin.seconds

    spin.lineEdit().setText("60 seconds")
    spin.editingFinishedEvent()
    assert spin.seconds == 60.0
    assert spin.lineEdit().text() == "1 min"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
