"""Motor-controller-backed state-sweep plugin."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from stoner_measurement.plugins.state._motor_controller_plugin import (
    MotorControllerPluginMixin,
)
from stoner_measurement.plugins.state_sweep.base import StateSweepPlugin

if TYPE_CHECKING:
    from stoner_measurement.motor_control.types import MotorEngineState


class MotorControllerSweepPlugin(MotorControllerPluginMixin, StateSweepPlugin):
    """Sweep the motor angle continuously while collecting data in motion.

    Use this plugin when you want a rotation stage or motor axis to move
    continuously and your measurement sub-sequence to run repeatedly while the
    angle is changing. This is useful for angular sweeps where stopping at
    every point would be unnecessarily slow.

    The **Sweep** tab selects a multi-segment ramp or monitor-and-filter
    generator. A multi-segment ramp defines an optional starting angle and a
    sequence of absolute targets, angular rates, and measurement flags. Once
    motion begins, the plugin samples the live angle and runs nested steps at
    the generator's polling interval without stopping the motor. Segment rates
    are interpreted in degrees per second. **Start from current value** skips
    the initial positioning move.

    Each point opens with a recent angle reading. If that sample is more
    than one second old after the nested steps, the collected angle is the
    mean of the opening angle and a fresh reading.

    The **Sweep** tab also controls the timeout factor and optional temporary
    base polling rate. The engine polls at the greater of 10 Hz and the base
    rate during the sweep. A setting of ``0`` uses the normal engine rate as
    the base. The previous rate is restored when the sweep exits. The timeout
    is the generator's estimated duration multiplied by the configured factor,
    which defaults to ``2.0``. The **Settings** tab controls acceleration,
    move direction, and which measured angle, target-angle, and angular-rate
    outputs are published. Motion rates come from the sweep segments, so there is no
    separate fixed-velocity control. The **Data** tab selects values recorded
    during motion.

    The plugin connects the application's preferred controller through the
    shared motor engine when necessary. Completing or aborting the sweep
    restores temporary polling configuration and leaves the shared engine
    connected. It does not automatically return the motor home.

    Attributes:
        sweep_timeout_factor (float):
            Multiplier applied to the estimated sweep duration when computing
            the allowed wall-clock runtime.
        default_sweep_timeout_factor (float):
            Default timeout multiplier for motor sweeps. This plugin uses
            ``2.0``.
        sweep_rate_time_scale_seconds (float):
            Time-scale factor used to interpret sweep rates. This plugin uses
            ``1.0`` so that configured ramp rates are treated as ``deg/s``.
        engine_polling_rate_hz (float | str):
            Optional base polling rate for this sweep. Zero uses the current
            engine setting. The effective rate during the sweep is at least 10 Hz.
        sweep_generator (BaseSweepGenerator):
            Active sweep generator instance controlling the angular
            trajectory.
        acceleration (float | str):
            Acceleration or sequence expression in degrees per second squared.
        direction (MotorMoveDirection):
            Direction policy used for initial and segment target moves.
        report_outputs (list[str] | None):
            Optional motor readbacks exposed to the sequence value catalogue.
        value (float):
            Active target angle, in degrees, or NaN when the sweep has no target.
        readback (float):
            Most recently sampled angle, in degrees.
        ix (int):
            Index of the most recently yielded sweep point.
        instance_name (str):
            Inherited Python identifier for this instance in the Script tab and
            QtConsole.
        comment (str):
            Inherited optional note displayed beside this step.
        sequence_engine (SequenceEngine | None):
            Inherited owning engine and its live namespace; None while
            detached.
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
        With a sequence instance named ``motor_controller_sweep``, use
        the QtConsole to inspect or edit it before running. Substitute your
        instance name if different; result data reflects completed steps::

            motor_controller_sweep.sweep_timeout_factor = 3.0
            motor_controller_sweep.collect_data = True
            motor_controller_sweep.data.df.head()
    """

    _default_sweep_timeout_factor = 2.0
    _sweep_rate_time_scale_seconds = 1.0
    _engine_polling_rate_tooltip = (
        "Base motor-engine polling rate during this sweep. Set to 0 Hz to use the "
        "current engine rate as the base. The sweep uses the greater of 10 Hz and "
        "the base rate, then restores the previous engine rate when it exits."
    )

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._init_motor_controller_plugin()

    @property
    def name(self) -> str:
        return "Motor Controller"

    @property
    def state_name(self) -> str:
        return "Control Value"

    @property
    def units(self) -> str:
        return "deg"

    def read_sweep_sample(self, *, refresh: bool = False) -> tuple[float, datetime]:
        """Read a recent motor angle with its timestamp from the motor engine."""

        def angle_sample(state: MotorEngineState) -> tuple[float, datetime] | None:
            if state.reading is not None:
                return state.reading.angle, state.reading.timestamp
            return None

        return self._read_controller_sweep_sample(self._engine(), angle_sample, refresh=refresh)

    def __next__(self) -> bool:
        return super().__next__()

    def to_json(self) -> dict[str, object]:
        data = super().to_json()
        data.update(self._motor_settings_to_json())
        return data

    def _restore_from_json(self, data: dict[str, object]) -> None:
        super()._restore_from_json(data)
        self._restore_motor_settings(data)
