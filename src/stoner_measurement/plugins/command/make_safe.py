"""Command plugin for returning shared hardware controllers to safe states."""

from __future__ import annotations

from importlib.util import find_spec
from typing import Any

from qtpy.QtWidgets import QCheckBox, QFormLayout, QWidget

from stoner_measurement.app_config import controller_instances, feature_enabled, load_app_config
from stoner_measurement.builtin_controllers import BUILTIN_CONTROLLERS
from stoner_measurement.core.controller_providers import ControllerUnavailable
from stoner_measurement.core.externalised_controllers import (
    EXTERNALISED_CONTROLLERS,
    extension_compat_attr,
    missing_provider_message,
)
from stoner_measurement.magnet_control.engine import MagnetControllerEngine
from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
from stoner_measurement.ui.widgets import WrappingLabel

_CONTROLLER_OPTIONS = (
    ("Temperature", "temperature", "temperature", TemperatureControllerEngine),
    ("Magnet", "magnetic_field", "magnet", MagnetControllerEngine),
)
_MOTOR_PROVIDER_ID = EXTERNALISED_CONTROLLERS["motor_position"][0]
_REMINDER_OPTIONS = {
    "pressure": (
        "Pressure/power (placeholder)",
        "stoner_measurement_pressure.controller.engine",
        "PressureControllerEngine",
    ),
    "xray": ("X-ray (placeholder)", "stoner_measurement_xray.controller.engine", "XrayControllerEngine"),
}
_SAVED_OPTIONS = (
    *(attribute for _, _, attribute, _ in _CONTROLLER_OPTIONS),
    "motor",
    *_REMINDER_OPTIONS,
    "always_make_safe",
)


def _motor_instance(registry):
    return next(
        (instance for instance in registry.instances if instance.provider_id == _MOTOR_PROVIDER_ID),
        None,
    ) if registry is not None else None


def _standalone_motor_enabled(config):
    return feature_enabled("motor_position", config=config) and find_spec("stoner_measurement_motor") is not None


def _reminder_enabled(config: dict, instance_id: str) -> bool:
    for instance in controller_instances(config, include_disabled=True):
        if instance.instance_id == instance_id:
            return _is_legacy_reminder_instance(instance) and instance.enabled
    return feature_enabled(instance_id, config=config)


def _is_legacy_reminder_instance(instance) -> bool:
    return (
        instance.instance_id in _REMINDER_OPTIONS
        and instance.provider_id == EXTERNALISED_CONTROLLERS[instance.instance_id][0]
    )


class _MakeSafeOptions(QWidget):
    """Edit the controller selections for features enabled in Preferences."""

    def __init__(self, plugin: MakeSafeCommand, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QFormLayout(self)
        self._layout = layout
        self._plugin = plugin
        self._provider_rows: dict[str, QCheckBox] = {}
        self._controller_rows = {}
        for label, feature, attribute, _engine in _CONTROLLER_OPTIONS:
            check = self._add_option(layout, plugin, label, attribute)
            self._controller_rows[feature] = (layout.labelForField(check), check)
        self._motor_check = self._add_option(layout, plugin, "Motor", "motor")
        self._reminder_rows = {
            instance_id: self._add_option(layout, plugin, label, instance_id)
            for instance_id, (label, _, _) in _REMINDER_OPTIONS.items()
        }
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
        registry = getattr(self._plugin.sequence_engine, "controller_registry", None)
        motor_visible = (
            _motor_instance(registry) is not None
            if registry is not None else _standalone_motor_enabled(config)
        )
        self._layout.labelForField(self._motor_check).setVisible(motor_visible)
        self._motor_check.setVisible(motor_visible)
        reminder_ids = {
            instance.instance_id
            for instance in (registry.instances if registry is not None else ())
            if _is_legacy_reminder_instance(instance)
        }
        for instance_id, check in self._reminder_rows.items():
            visible = getattr(self._plugin, instance_id) or (
                instance_id in reminder_ids and _reminder_enabled(config, instance_id)
            )
            self._layout.labelForField(check).setVisible(visible)
            check.setVisible(visible)
        choices = {instance_id: instance_id for instance_id in self._plugin.controller_ids}
        if registry is not None:
            for instance in registry.instances:
                if (
                    instance.instance_id not in BUILTIN_CONTROLLERS
                    and instance.provider_id != _MOTOR_PROVIDER_ID
                    and instance.instance_id not in reminder_ids
                    and registry.supports_make_safe(instance.instance_id)
                ):
                    choices[instance.instance_id] = registry.label(instance)
        for instance_id, check in self._provider_rows.items():
            visible = instance_id in choices
            self._layout.labelForField(check).setVisible(visible)
            check.setVisible(visible)
        for instance_id, name in choices.items():
            if instance_id not in self._provider_rows:
                check = QCheckBox(self)
                check.setChecked(instance_id in self._plugin.controller_ids)
                check.toggled.connect(lambda checked, key=instance_id: self._set_provider(key, checked))
                self._layout.addRow(name, check)
                self._provider_rows[instance_id] = check

    def _set_provider(self, instance_id: str, checked: bool) -> None:
        if checked:
            self._plugin.controller_ids.add(instance_id)
        else:
            self._plugin.controller_ids.discard(instance_id)


class MakeSafeCommand(CommandPlugin):
    """Make the selected temperature, magnet, and motor systems safe.

    Use this command to perform the application's defined shutdown actions
    at a chosen sequence position. **General** offers **Temperature**,
    **Magnet**, and **Motor** for features enabled in **Preferences**.
    Configured providers that support Make Safe appear by instance label.
    Their selections are stored in ``controller_ids``.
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
        self.controller_ids: set[str] = set()

    @property
    def name(self) -> str:
        return "Make Safe"

    def execute(self) -> None:
        config = load_app_config()
        registry = getattr(self.sequence_engine, "controller_registry", None)
        for _label, feature, attribute, engine in _CONTROLLER_OPTIONS:
            if getattr(self, attribute) and feature_enabled(feature, config=config):
                if registry is not None:
                    registry.make_safe(feature)
                else:
                    engine.instance().make_safe()
        dispatched = set()
        if self.motor:
            if motor := _motor_instance(registry):
                registry.make_safe(motor.instance_id)
                dispatched.add(motor.instance_id)
            elif registry is None and _standalone_motor_enabled(config):
                engine = extension_compat_attr("stoner_measurement_motor.controller", "MotorControllerEngine")
                engine.instance().make_safe()
        dispatched.update(self._make_safe_reminders(config, registry))
        if self.controller_ids and registry is None:
            raise RuntimeError("No controller registry for the selected Make Safe instances.")
        if registry is not None:
            failures = []
            controller_ids = self.controller_ids - BUILTIN_CONTROLLERS.keys() - dispatched
            for instance_id in sorted(controller_ids):
                try:
                    registry.make_safe(instance_id)
                except Exception as exc:
                    exc.add_note(f"Make Safe for controller {instance_id!r}")
                    failures.append(exc)
            if failures:
                raise ExceptionGroup("One or more controllers could not make safe", failures)

    def _make_safe_reminders(self, config: dict, registry) -> set[str]:
        dispatched = set()
        for instance_id, (_, module, engine_name) in _REMINDER_OPTIONS.items():
            if not getattr(self, instance_id) or not _reminder_enabled(config, instance_id):
                continue
            if registry is None:
                extension_compat_attr(module, engine_name).instance().make_safe()
                continue
            provider_id, _ = EXTERNALISED_CONTROLLERS[instance_id]
            if registry.provider(provider_id) is None:
                raise ControllerUnavailable(missing_provider_message(provider_id))
            if not any(
                instance.instance_id == instance_id and _is_legacy_reminder_instance(instance)
                for instance in registry.instances
            ):
                raise ControllerUnavailable(f"No {provider_id} controller is configured as {instance_id!r}.")
            registry.make_safe(instance_id)
            dispatched.add(instance_id)
        return dispatched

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
        if self.controller_ids:
            data["controller_ids"] = sorted(self.controller_ids)
        return data

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        for attribute in _SAVED_OPTIONS:
            if attribute in data:
                setattr(self, attribute, bool(data[attribute]))
        ids = data.get("controller_ids", [])
        self.controller_ids = {item for item in ids if isinstance(item, str)} if isinstance(ids, list) else set()
