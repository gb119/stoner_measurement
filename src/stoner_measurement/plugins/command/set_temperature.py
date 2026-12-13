"""Command plugin for setting a temperature-controller loop target."""

from __future__ import annotations

import math
from typing import Any

from qtpy.QtWidgets import QFormLayout, QWidget

from stoner_measurement.builtin_controllers import TEMPERATURE_INSTANCE_ID
from stoner_measurement.core.builtin_controller_adapter import legacy_controller
from stoner_measurement.plugins.command.set_engine_state import SetEngineStateCommand
from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
from stoner_measurement.temperature_control.references import controller_id
from stoner_measurement.ui.temperature_selectors import TemperatureLoopSelector
from stoner_measurement.ui.widgets import TimeIntervalSpinBox


class SetTemperatureCommand(SetEngineStateCommand):
    """Set a temperature-control loop target during a sequence.

    Use this command to change the setpoint of one loop on the active
    temperature controller. If necessary, the command connects the preferred
    configured controller before setting the target. It can either continue
    immediately or hold sequence execution until the engine reports that the
    selected loop is stable.

    The configuration tab provides **Control loop**, **Stability timeout**,
    **Setpoint expression**, and **Wait expression** controls. The setpoint is
    in kelvin and may be a number or an expression evaluated in the sequence
    namespace when the step runs. The wait expression defaults to ``True``;
    set it to ``False`` or to another Boolean expression to continue after the
    first state read. The stability timeout defaults to 20 minutes and accepts
    explicit units such as ``90 s`` or ``1.5 min``.

    When execution finishes, the command publishes **Temperature**,
    **Setpoint**, **Heater Output**, **At Setpoint**, **Stable**, and
    **Timed Out** scalar outputs from the final controller state. Boolean
    outputs are represented as ``1.0`` or ``0.0``. They can be selected by
    later sequence steps or read with :meth:`output_value` in the console.

    The loop selector labels Primary and Secondary explicitly. Secondary is
    optional and disabled by default in the controller panel. A saved unavailable
    loop remains selected and cannot silently fall back to the other instrument.

    Attributes:
        controller_id (str):
            Persistent controller slot, ``"primary"`` (default) or ``"secondary"``.
        control_loop (int):
            One-based controller loop to update. Defaults to ``1``.
        setpoint_expr (str):
            Numeric expression for the target temperature in kelvin. Defaults
            to ``"300.0"``.
        wait_expr (str):
            Boolean expression controlling whether execution waits for the
            selected loop to become stable. Defaults to ``"True"``.
        settle_timeout_minutes (float | str):
            Maximum stability wait in minutes, as a number or runtime
            expression. Defaults to ``20.0``.
        timed_out (bool):
            Whether the most recent execution reached its stability timeout.
        instance_name (str):
            Inherited sequence-instance name used to identify the command and
            its published scalar outputs.
        sequence_engine (SequenceEngine | None):
            Inherited reference to the sequence engine and its live namespace.
        comment (str):
            Inherited optional note displayed beside this step.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        With an instance named ``set_temperature`` in the sequence, use the
        QtConsole to inspect or edit it before running. Substitute your
        instance name if different; result data reflects completed steps::

            set_temperature.control_loop = 2
            set_temperature.setpoint_expr = "base_temperature + 5"
            set_temperature.settle_timeout_minutes = 30.0
    """

    setpoint_suffix = "K"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setpoint_expr = "300.0"
        self.controller_id = "primary"
        self.control_loop = 1
        self.settle_timeout_minutes: float | str = 20.0

    @property
    def name(self) -> str:
        return "Set Temperature"

    @property
    def controller_features(self) -> frozenset[str]:
        return frozenset({"temperature"})

    @property
    def output_names(self) -> tuple[str, ...]:
        return (
            "Temperature",
            "Setpoint",
            "Heater Output",
            "At Setpoint",
            "Stable",
            "Timed Out",
        )

    @property
    def wait_timeout_seconds(self) -> float:
        """Return the configured stability timeout in seconds."""
        return 60.0 * max(0.1, self.eval_float(self.settle_timeout_minutes))

    def _ensure_engine(self):
        engine = legacy_controller(self.sequence_engine, TEMPERATURE_INSTANCE_ID, TemperatureControllerEngine)
        if hasattr(engine, "ensure_controller"):
            engine = engine.ensure_controller(self.controller_id)
        elif engine.connected_driver is None:
            engine.connect_preferred_driver()
        if engine.connected_driver is None:
            raise RuntimeError("No temperature controller is connected.")
        return engine

    def _set_target(self, engine, setpoint: float) -> None:
        engine.set_setpoint(self.control_loop, setpoint)

    def _read_state(self, engine):
        return engine.read_controller_state() or engine.get_engine_state()

    def _target_reached(self, state, setpoint: float) -> bool:
        return bool(state.stable.get(self.control_loop, False))

    def _state_values(self, state) -> dict[str, float]:
        channel = state.input_channels.get(self.control_loop)
        reading = state.readings.get(channel) if channel else None
        return {
            "Temperature": math.nan if reading is None else float(reading.value),
            "Setpoint": float(state.setpoints.get(self.control_loop, math.nan)),
            "Heater Output": float(state.heater_outputs.get(self.control_loop, math.nan)),
            "At Setpoint": float(bool(state.at_setpoint.get(self.control_loop, False))),
            "Stable": float(bool(state.stable.get(self.control_loop, False))),
            "Timed Out": float(self.timed_out),
        }

    def _add_specific_config(self, layout: QFormLayout, widget: QWidget) -> None:
        loop = TemperatureLoopSelector(self, widget)
        layout.addRow("Control loop:", loop)

        timeout = TimeIntervalSpinBox(widget, suffix="min", allow_expressions=True)
        timeout.setObjectName("temperature_settle_timeout_minutes")
        timeout.setOpts(bounds=(0.1, 1.0e6), decimals=3, step=1.0)
        timeout.setValue(self.settle_timeout_minutes)
        timeout.setToolTip(
            "Maximum time to wait for the selected loop to satisfy the "
            "temperature stability criteria before the command continues. "
            "Enter an interval such as 90 s or 1.5 min. "
            "Bare numbers and runtime expression results are in minutes."
        )

        def apply_timeout(value: float | str) -> None:
            self.settle_timeout_minutes = value if isinstance(value, str) else timeout.minutes

        timeout.valueChanged.connect(apply_timeout)
        layout.addRow("Stability timeout:", timeout)

    def _specific_to_json(self) -> dict[str, Any]:
        return {
            "controller_id": self.controller_id,
            "control_loop": self.control_loop,
            "settle_timeout_minutes": self.settle_timeout_minutes,
        }

    def _restore_specific_json(self, data: dict[str, Any]) -> None:
        self.controller_id = controller_id(data.get("controller_id", "primary"))
        self.control_loop = max(1, int(data.get("control_loop", 1)))
        self.settle_timeout_minutes = data.get("settle_timeout_minutes", 20.0)
