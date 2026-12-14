"""Motor-controller-backed state-scan plugin."""

from __future__ import annotations

from stoner_measurement.plugins.state._motor_controller_plugin import (
    MotorControllerPluginMixin,
)
from stoner_measurement.plugins.state_scan.base import StateScanPlugin


class MotorControllerScanPlugin(MotorControllerPluginMixin, StateScanPlugin):
    """Move a motor through discrete absolute angles and run nested steps.

    Use this state-scan plugin when the motor must reach and settle at each
    angular set-point before the measurement sequence continues. It is suited
    to step-and-measure rotation experiments where data taken while the stage
    is moving would be invalid. Use
    :class:`~stoner_measurement.plugins.state_sweep.motor_controller.MotorControllerSweepPlugin`
    instead for measurements made continuously during motion, or
    :class:`~stoner_measurement.plugins.command.set_position.SetPositionCommand`
    for a single move without a scan loop.

    The **Scan** tab defines absolute target angles in degrees using the normal
    state-scan generators. It can start from the currently measured angle, and
    nested sequence steps run once the shared motor-controller engine reports
    that each target has been reached. The plugin polls the engine while
    settling and raises a state error if a point does not settle within the
    estimated travel time plus the **Stability timeout**. The travel estimate
    uses the selected route and the configured velocity. The shared engine
    polls at a minimum of 10 Hz during the scan and restores its previous rate
    when the scan exits.

    The **Settings** tab controls velocity in degrees per second, acceleration
    in degrees per second squared, and whether each absolute move follows the
    clockwise, counter-clockwise, or shortest route. Velocity and acceleration
    accept sequence expressions and are evaluated during configuration and
    again when a move is requested. **Reported outputs** selects measured
    **Angle**, **Target Angle**, and **Angular Rate** values for the sequence
    catalogue. The **Data** tab can collect these values together with outputs
    from nested measurement plugins.

    The plugin uses the application's preferred motor controller and connects
    it through the shared :class:`~stoner_measurement.motor_control.engine.MotorControllerEngine`
    when necessary. Finishing the scan leaves that shared engine connected;
    it does not home the motor or issue an additional move on disconnect.

    Attributes:
        scan_generator (BaseScanGenerator):
            Generator supplying absolute target angles in degrees.
        velocity (float | str):
            Move velocity or sequence expression in degrees per second.
        acceleration (float | str):
            Move acceleration or sequence expression in degrees per second
            squared.
        direction (MotorMoveDirection):
            Direction policy used for each absolute move.
        settle_timeout_minutes (float | str):
            Minutes allowed for settling in addition to estimated travel.
            Accepts a per-point expression and defaults to one minute.
        report_outputs (list[str] | None):
            Optional selection of motor readbacks exposed to the sequence
            value catalogue; ``None`` selects all available readbacks.
        instance_name (str):
            Inherited Python identifier for this instance in the Script tab and
            QtConsole.
        comment (str):
            Inherited optional note displayed beside this step.
        sequence_engine (SequenceEngine | None):
            Inherited owning engine and its live namespace; None while
            detached.
        value (float):
            Requested angle for the current point, in degrees.
        readback (float):
            Angle snapshot taken at the end of the move wait, in degrees.
        ix (int):
            Inherited zero-based iteration index.
        meas_flag (bool):
            Inherited flag indicating a measurement point.
        collect_data (bool):
            Inherited switch enabling collection of selected sequence outputs.
        data (TraceData):
            Inherited accumulated table; inspect data.df after collection.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        With a sequence instance named ``motor_controller_scan``, use
        the QtConsole to inspect or edit it before running. Substitute your
        instance name if different; result data reflects completed steps::

            motor_controller_scan.velocity = 5.0
            motor_controller_scan.collect_data = True
            motor_controller_scan.data.df.head()
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._init_motor_controller_plugin()

    @property
    def name(self) -> str:
        return "Motor Controller"

    @property
    def state_name(self) -> str:
        return "Angle"

    @property
    def units(self) -> str:
        return "deg"

    def _estimate_transition_seconds(self, controller, value: float, **options) -> float | None:
        return super()._estimate_transition_seconds(controller, value, direction=self.direction)

    def to_json(self) -> dict[str, object]:
        data = super().to_json()
        data.update(self._motor_settings_to_json())
        return data

    def _restore_from_json(self, data: dict[str, object]) -> None:
        super()._restore_from_json(data)
        self._restore_motor_settings(data)
