"""Motor controller monitor plugin."""

from __future__ import annotations

import math

from qtpy.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QVBoxLayout,
    QWidget,
)

from stoner_measurement.core.plugin_outputs import PluginOutputs, ScalarOutput
from stoner_measurement.motor_control.engine import MotorControllerEngine
from stoner_measurement.motor_control.provider import motor_engine
from stoner_measurement.plugins.monitor.base import MonitorPlugin, _reading_property


class MotorAngleMonitorPlugin(MonitorPlugin):
    """Monitor motor position and motion state without commanding movement.

    Use this passive monitor when other sequence plugins need access to the
    current motor angle or motion status but should not change the motor
    target. On connection it opens the application's preferred motor
    controller when necessary and starts the standard one-second monitor
    timer. Disconnecting stops this plugin's timer while leaving the shared
    motor-controller engine available to scan, sweep, and set-position
    plugins.

    The configuration page selects which quantities appear in the sequence
    value catalogue: **Angle** and **Target Angle** in degrees, **Angular
    Rate** in degrees per second, and the unitless **Moving**, **At Target**,
    and **Stable** flags. Boolean states are published as ``1.0`` or ``0.0``;
    unavailable position or motion readings are reported as NaN.

    By default each read uses the latest state cached by the shared engine,
    avoiding an extra instrument transaction. Enable **Force fresh controller
    poll** when every monitor read must query the hardware directly. Fresh
    polling improves immediacy but increases communication traffic and may
    reduce the rate available to other controller operations.

    This plugin is a leaf sequence step. A direct sequence execution performs
    one synchronous :meth:`read`, while its timer can continue to update
    :attr:`last_reading` during an active measurement lifecycle. It never sets
    velocity, acceleration, direction, or target position.

    The **General** tab sets the instance name and comment. Measurement
    selection and polling options are on **Settings**.

    In Evaluate Expression, use the instance name followed by a reading
    attribute, for example ``motor_angle_monitor.angle``. These attributes use
    the latest state published by the shared controller without requesting a
    hardware poll. Reporting checkboxes select which readings appear in the
    value catalogue and in :attr:`last_reading`.

    Attributes:
        angle (float):
            Measured angle in degrees.
        target_angle (float):
            Target angle in degrees.
        moving (float):
            1.0 while moving or 0.0 while idle.
        angular_rate (float):
            Measured angular rate in degrees per second.
        at_target (float):
            1.0 when the motor is at its target, otherwise 0.0.
        stable (float):
            1.0 when the controller reports a stable position, otherwise 0.0.
        report_angle (bool):
            Publish the measured angle in degrees.
        report_target_angle (bool):
            Publish the active target angle in degrees.
        report_moving (bool):
            Publish whether the motor is currently moving.
        report_angular_rate (bool):
            Publish the measured angular rate in degrees per second.
        report_at_target (bool):
            Publish the engine's at-target state.
        report_stability (bool):
            Publish the engine's stable-state indication.
        force_fresh_poll (bool):
            Query the controller during every read instead of using cached
            engine state.
        instance_name (str):
            Inherited Python identifier for this instance in the Script tab and
            QtConsole.
        comment (str):
            Inherited optional note displayed beside this step.
        sequence_engine (SequenceEngine | None):
            Inherited owning engine and its live namespace; None while
            detached.
        last_reading (dict[str, float]):
            Inherited read-only access to the latest cached readings.
        monitor_interval (int):
            Inherited timer polling interval in milliseconds; initially 1000.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        With an instance named ``motor_angle_monitor`` in the sequence, use the
        QtConsole to configure polling and inspect the available readings::

            motor_angle_monitor.force_fresh_poll = False
            motor_angle_monitor.angle
            motor_angle_monitor.last_reading
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.report_angle: bool = True
        self.report_target_angle: bool = True
        self.report_moving: bool = True
        self.report_angular_rate: bool = True
        self.report_at_target: bool = True
        self.report_stability: bool = True
        self.force_fresh_poll: bool = False
        self._apply_initial_config()

    @property
    def name(self) -> str:
        return "Motor Angle Monitor"

    @property
    def controller_features(self) -> frozenset[str]:
        return frozenset({"motor_position"})

    def _engine(self) -> MotorControllerEngine:
        return motor_engine(self.sequence_engine, MotorControllerEngine)

    def _refresh_catalogs(self) -> None:
        if self.sequence_engine is not None:
            self.sequence_engine._rebuild_data_catalogs()  # noqa: SLF001

    def _ensure_connected(self) -> MotorControllerEngine:
        engine = self._engine()
        if engine.connected_driver is None:
            engine.connect_preferred_driver()
        return engine

    def _current_state(self):
        return self._engine().get_engine_state()

    def connect(self) -> None:
        """Ensure a motor controller is connected and start monitoring."""
        self._ensure_connected()
        self.start_monitoring()

    def configure(self) -> None:
        """No-op — the engine is configured by dedicated state-control plugins."""

    def disconnect(self) -> None:
        """Stop monitoring while leaving the shared engine running."""
        self.stop_monitoring()

    @property
    def quantity_names(self) -> list[str]:
        names = []
        if self.report_angle:
            names.append("angle")
        if self.report_target_angle:
            names.append("target_angle")
        if self.report_moving:
            names.append("moving")
        if self.report_angular_rate:
            names.append("angular_rate")
        if self.report_at_target:
            names.append("at_target")
        if self.report_stability:
            names.append("stable")
        return names

    @property
    def units(self) -> dict[str, str]:
        units = {}
        if self.report_angle:
            units["angle"] = "deg"
        if self.report_target_angle:
            units["target_angle"] = "deg"
        if self.report_moving:
            units["moving"] = ""
        if self.report_angular_rate:
            units["angular_rate"] = "deg/s"
        if self.report_at_target:
            units["at_target"] = ""
        if self.report_stability:
            units["stable"] = ""
        return units

    def read(self, *, force_poll: bool = False) -> dict[str, float]:
        if force_poll or self.force_fresh_poll:
            state = self._ensure_connected().read_controller_state() or self._current_state()
        else:
            state = self._current_state()

        reading = state.reading
        result: dict[str, float] = {}

        if self.report_angle:
            result["angle"] = math.nan if reading is None else float(reading.angle)
        if self.report_target_angle:
            result["target_angle"] = (
                math.nan if state.target_angle is None else float(state.target_angle)
            )
        if self.report_moving:
            result["moving"] = math.nan if reading is None else (1.0 if reading.moving else 0.0)
        if self.report_angular_rate:
            result["angular_rate"] = math.nan if reading is None else float(reading.angular_rate)
        if self.report_at_target:
            result["at_target"] = 1.0 if state.at_target else 0.0
        if self.report_stability:
            result["stable"] = 1.0 if state.stable else 0.0

        return result

    @_reading_property
    def angle(self) -> float:
        """Return the latest measured motor angle in degrees."""
        state = self._current_state()
        reading = state.reading
        return math.nan if reading is None else float(reading.angle)

    @_reading_property
    def target_angle(self) -> float:
        """Return the current target angle in degrees, if known."""
        state = self._current_state()
        return math.nan if state.target_angle is None else float(state.target_angle)

    @_reading_property
    def moving(self) -> float:
        """Return ``1.0`` while moving, ``0.0`` when idle, or NaN if unknown."""
        state = self._current_state()
        reading = state.reading
        return math.nan if reading is None else (1.0 if reading.moving else 0.0)

    @_reading_property
    def angular_rate(self) -> float:
        """Return the estimated angular rate in degrees per second."""
        state = self._current_state()
        reading = state.reading
        return math.nan if reading is None else float(reading.angular_rate)

    @_reading_property
    def at_target(self) -> float:
        """Return ``1.0`` when the engine reports at-target, else ``0.0``."""
        state = self._current_state()
        return 1.0 if state.at_target else 0.0

    @_reading_property
    def stable(self) -> float:
        """Return ``1.0`` when the engine reports stable, else ``0.0``."""
        state = self._current_state()
        return 1.0 if state.stable else 0.0

    def declared_outputs(self) -> PluginOutputs:
        """Declare configured outputs and their physical units together."""
        var = self.instance_name
        units = self.units
        return PluginOutputs(
            values={
                f"{var}:{label}": ScalarOutput(f"{var}.{quantity}", units.get(quantity, ""))
                for flag, label, quantity in [
                    ("angle", "Angle", "angle"),
                    ("target_angle", "Target Angle", "target_angle"),
                    ("moving", "Moving", "moving"),
                    ("angular_rate", "Angular Rate", "angular_rate"),
                    ("at_target", "At Target", "at_target"),
                    ("stability", "Stable", "stable"),
                ]
                if getattr(self, "report_" + flag)
            }
        )

    def to_json(self) -> dict[str, object]:
        data = super().to_json()
        data.update(
            {
                "report_angle": self.report_angle,
                "report_target_angle": self.report_target_angle,
                "report_moving": self.report_moving,
                "report_angular_rate": self.report_angular_rate,
                "report_at_target": self.report_at_target,
                "report_stability": self.report_stability,
                "force_fresh_poll": self.force_fresh_poll,
            }
        )
        return data

    def _restore_from_json(self, data: dict[str, object]) -> None:
        for key in (
            "report_angle",
            "report_target_angle",
            "report_moving",
            "report_angular_rate",
            "report_at_target",
            "report_stability",
            "force_fresh_poll",
        ):
            if key in data:
                setattr(self, key, bool(data[key]))
        self._refresh_catalogs()

    def config_widget(self, parent: QWidget | None = None) -> QWidget:
        return _MotorAngleMonitorSettingsWidget(self, parent=parent)


class _MotorAngleMonitorSettingsWidget(QWidget):
    """Configuration widget for :class:`MotorAngleMonitorPlugin`."""

    def __init__(
        self,
        plugin: MotorAngleMonitorPlugin,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._plugin = plugin

        layout = QVBoxLayout(self)
        group = QGroupBox("Report parameters", self)
        form = QFormLayout(group)

        self._cb_angle = QCheckBox(group)
        self._cb_angle.setChecked(self._plugin.report_angle)
        self._cb_angle.toggled.connect(self._on_angle_toggled)
        form.addRow("Angle:", self._cb_angle)

        self._cb_target_angle = QCheckBox(group)
        self._cb_target_angle.setChecked(self._plugin.report_target_angle)
        self._cb_target_angle.toggled.connect(self._on_target_angle_toggled)
        form.addRow("Target angle:", self._cb_target_angle)

        self._cb_moving = QCheckBox(group)
        self._cb_moving.setChecked(self._plugin.report_moving)
        self._cb_moving.toggled.connect(self._on_moving_toggled)
        form.addRow("Moving:", self._cb_moving)

        self._cb_angular_rate = QCheckBox(group)
        self._cb_angular_rate.setChecked(self._plugin.report_angular_rate)
        self._cb_angular_rate.toggled.connect(self._on_angular_rate_toggled)
        form.addRow("Angular rate:", self._cb_angular_rate)

        self._cb_at_target = QCheckBox(group)
        self._cb_at_target.setChecked(self._plugin.report_at_target)
        self._cb_at_target.toggled.connect(self._on_at_target_toggled)
        form.addRow("At target:", self._cb_at_target)

        self._cb_stability = QCheckBox(group)
        self._cb_stability.setChecked(self._plugin.report_stability)
        self._cb_stability.toggled.connect(self._on_stability_toggled)
        form.addRow("Stability:", self._cb_stability)

        self._cb_force_poll = QCheckBox(group)
        self._cb_force_poll.setChecked(self._plugin.force_fresh_poll)
        self._cb_force_poll.toggled.connect(self._on_force_poll_toggled)
        form.addRow("Force fresh controller poll:", self._cb_force_poll)

        layout.addWidget(group)
        layout.addStretch(1)

    def _on_angle_toggled(self, checked: bool) -> None:
        self._plugin.report_angle = checked
        self._plugin._refresh_catalogs()

    def _on_target_angle_toggled(self, checked: bool) -> None:
        self._plugin.report_target_angle = checked
        self._plugin._refresh_catalogs()

    def _on_moving_toggled(self, checked: bool) -> None:
        self._plugin.report_moving = checked
        self._plugin._refresh_catalogs()

    def _on_angular_rate_toggled(self, checked: bool) -> None:
        self._plugin.report_angular_rate = checked
        self._plugin._refresh_catalogs()

    def _on_at_target_toggled(self, checked: bool) -> None:
        self._plugin.report_at_target = checked
        self._plugin._refresh_catalogs()

    def _on_stability_toggled(self, checked: bool) -> None:
        self._plugin.report_stability = checked
        self._plugin._refresh_catalogs()

    def _on_force_poll_toggled(self, checked: bool) -> None:
        self._plugin.force_fresh_poll = checked
        self._plugin._refresh_catalogs()
