"""Command plugin for returning shared hardware controllers to safe states."""

from __future__ import annotations

from typing import Any

from qtpy.QtWidgets import QCheckBox, QFormLayout, QWidget

from stoner_measurement.app_config import feature_enabled, load_app_config
from stoner_measurement.magnet_control.engine import MagnetControllerEngine
from stoner_measurement.motor_control.engine import MotorControllerEngine
from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.pressure_control.engine import PressureControllerEngine
from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
from stoner_measurement.ui.widgets import WrappingLabel
from stoner_measurement.xray_control.engine import XrayControllerEngine

_CONTROLLER_OPTIONS = (
    ("Temperature", "temperature", "temperature", TemperatureControllerEngine),
    ("Magnet", "magnetic_field", "magnet", MagnetControllerEngine),
    ("Motor", "motor_position", "motor", MotorControllerEngine),
    ("Pressure/power (placeholder)", "pressure", "pressure", PressureControllerEngine),
    ("X-ray (placeholder)", "xray", "xray", XrayControllerEngine),
)
_SAVED_OPTIONS = (*(attribute for _, _, attribute, _ in _CONTROLLER_OPTIONS), "always_make_safe")


class _MakeSafeOptions(QWidget):
    """Edit the controller selections for features enabled in Preferences."""

    def __init__(self, plugin: MakeSafeCommand, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QFormLayout(self)
        self._controller_rows = {}
        for label, feature, attribute, _engine in _CONTROLLER_OPTIONS:
            check = self._add_option(layout, plugin, label, attribute)
            self._controller_rows[feature] = (layout.labelForField(check), check)
        self._add_option(layout, plugin, "Always make safe", "always_make_safe")
        layout.addRow(
            WrappingLabel(
                "<i>Always make safe also runs this command at the start of the generated script's finally block.</i>",
                self,
            )
        )

    def _add_option(
        self, layout: QFormLayout, plugin: MakeSafeCommand, label: str, attribute: str
    ) -> QCheckBox:
        """Add a checkbox bound to a plugin setting."""
        check = QCheckBox(self)
        check.setChecked(bool(getattr(plugin, attribute)))
        check.toggled.connect(lambda checked: setattr(plugin, attribute, checked))
        layout.addRow(f"{label}:", check)
        return check

    def refresh_features(self) -> None:
        """Update the visibility of both the labels and the checkboxes."""
        config = load_app_config()
        for feature, (label, check) in self._controller_rows.items():
            enabled = feature_enabled(feature, config=config)
            label.setVisible(enabled)
            check.setVisible(enabled)


class MakeSafeCommand(CommandPlugin):
    """Make the selected temperature, magnet, and motor systems safe.

    Use this command to perform the application's defined shutdown actions
    at a chosen sequence position. **General** offers **Temperature**,
    **Magnet**, and **Motor** for features enabled in **Preferences**.
    These three options are selected by default. The **Pressure/power** and
    **X-ray** placeholders are initially unchecked and display a reminder
    when run. The command checks Preferences again when it runs, including
    for steps saved before a feature was disabled.
    Enable **Always make safe** to also run the command at the start of the
    generated script's finally block, including when the sequence fails.

    For a connected temperature controller, heater outputs and ranges are set
    to zero and control loops switched off. Supported gas-auto and needle-valve
    controls are disabled or closed. A connected magnet is ramped to zero,
    with a five-minute wait for the target, before its switch heater is
    switched off if fitted. The motor is sent home using the shortest route.
    Disconnected controllers are skipped.

    Actions run in temperature, magnet, motor, pressure/power, then X-ray
    order. A failure propagates and prevents later actions in this call.
    The command publishes no scalar outputs.

    Attributes:
        temperature (bool):
            Switch off temperature control; defaults to True.
        magnet (bool):
            Ramp to zero and switch off the magnet heater; defaults to True.
        motor (bool):
            Send the motor home; defaults to True.
        pressure (bool):
            Display the pressure/power shutdown reminder; defaults to False.
        xray (bool):
            Display the X-ray shutdown reminder; defaults to False.
        always_make_safe (bool):
            Also run during generated sequence cleanup; defaults to False.
        instance_name (str):
            Inherited Python identifier for this instance in the Script tab and
            QtConsole.
        comment (str):
            Inherited optional note displayed beside this step.
        sequence_engine (SequenceEngine | None):
            Inherited owning engine and its live namespace; None while
            detached.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        With an instance named ``make_safe`` in the sequence, use the
        QtConsole to inspect or edit it before running::

            make_safe.temperature = True
            make_safe.magnet = True
            make_safe.motor = False
            make_safe.always_make_safe = True
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.temperature = True
        self.magnet = True
        self.motor = True
        self.pressure = False
        self.xray = False
        self.always_make_safe = False

    @property
    def name(self) -> str:
        return "Make Safe"

    def execute(self) -> None:
        config = load_app_config()
        for _label, feature, attribute, engine in _CONTROLLER_OPTIONS:
            if getattr(self, attribute) and feature_enabled(feature, config=config):
                engine.instance().make_safe()

    def generate_finally_code(self, indent: int) -> list[str]:
        if not self.always_make_safe:
            return []
        return [f"{'    ' * indent}{self.instance_name}()"]

    def config_widget(self, parent: QWidget | None = None) -> QWidget:
        widget = _MakeSafeOptions(self, parent)
        widget.refresh_features()
        return widget

    def config_tabs(self, parent: QWidget | None = None) -> list[tuple[str, QWidget]]:
        """Refresh enabled options when displaying the cached configuration."""
        tabs = super().config_tabs(parent)
        options = tabs[0][1].findChild(_MakeSafeOptions)
        if options is not None:
            options.refresh_features()
        return tabs

    def to_json(self) -> dict[str, Any]:
        data = super().to_json()
        data.update({attribute: getattr(self, attribute) for attribute in _SAVED_OPTIONS})
        return data

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        for attribute in _SAVED_OPTIONS:
            if attribute in data:
                setattr(self, attribute, bool(data[attribute]))
