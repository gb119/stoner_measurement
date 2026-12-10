"""Magnet-controller-backed state-sweep plugin."""

from __future__ import annotations

import time
from datetime import datetime
from typing import TYPE_CHECKING

from stoner_measurement.plugins.state._magnet_controller_plugin import (
    MagnetControllerPluginMixin,
)
from stoner_measurement.plugins.state_sweep.base import StateSweepPlugin
from stoner_measurement.sweep import MultiSegmentRampSweepGenerator

if TYPE_CHECKING:
    from stoner_measurement.magnet_control.engine import (
        MagnetControllerEngine,
        SwitchHeaterNotReady,
    )
    from stoner_measurement.magnet_control.types import MagnetEngineState

_LIMIT_READING_REL_TOLERANCE = 0.01


class MagnetControllerSweepPlugin(MagnetControllerPluginMixin, StateSweepPlugin):
    """Sweep the magnetic field continuously while collecting data in motion.

    Use this plugin when you want the magnet field to ramp continuously and
    your measurement sub-sequence to run repeatedly while the field is
    changing. This is useful for field sweeps where the exact timing within
    the ramp matters, or where stopping to stabilise at many discrete points
    would be too slow.

    Each point opens with a recent field reading. If that sample is more
    than one second old after the nested steps, the collected field is the
    mean of the opening field and a fresh reading.

    **Sweep** selects the trajectory, segment targets, rates, measurement
    flags and timeout factor. For a multi-segment ramp, set **Start rate**
    beside **Start value** to control the move to the initial field. After
    reaching that field, the sweep applies the individual segment rates.
    A zero **Start rate** uses the **Settings** ramp rate. **Start from
    current value** begins directly with the first segment.

    **Settings** also selects reported magnet readbacks. **Data** selects
    collected values and column roles. The shared engine supplies field and
    stability readbacks. A reported quench stops execution. If the persistent-switch
    heater is off when a field move is due, the sequence waits for you to
    choose **Turn On Heater** or **Abort Script**. After approval, the
    controller checks that activation is safe and the sweep resumes when the
    switch is ready. This wait is excluded from the sweep timeout.

    Rates for multi-segment ramp sweeps are interpreted in ``T/min`` and the
    default timeout factor for this plugin is ``2.0``. Together, those define
    the default wall-clock timeout used for estimated sweep durations.

    Attributes:
        sweep_timeout_factor (float):
            Multiplier applied to the estimated sweep duration when computing
            the allowed wall-clock runtime.
        default_sweep_timeout_factor (float):
            Default timeout multiplier for magnet sweeps. This plugin uses
            ``2.0``.
        sweep_rate_time_scale_seconds (float):
            Time-scale factor used to interpret sweep rates. This plugin uses
            ``60.0`` so that configured ramp rates are treated as ``T/min``.
        sweep_generator (BaseSweepGenerator):
            Active sweep generator instance controlling the field trajectory.
        value (float):
            Active target field, in tesla, or NaN when the sweep has no target.
        readback (float):
            Most recently sampled field, in tesla.
        ix (int):
            Index of the most recently yielded sweep point.
        ramp_rate (float | str):
            Default ramp rate in tesla per minute or a runtime expression.
        use_plugin_ramp_rate (bool):
            Use the plugin rate for applicable moves.
        report_outputs (list[str] | None):
            Selected controller readbacks; None selects all.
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
        With a sequence instance named ``magnet_controller_sweep``, use
        the QtConsole to inspect or edit it before running. Substitute your
        instance name if different; result data reflects completed steps::

            magnet_controller_sweep.sweep_timeout_factor = 3.0
            magnet_controller_sweep.collect_data = True
            magnet_controller_sweep.data.df.head()
    """

    _default_sweep_timeout_factor = 2.0
    _sweep_rate_time_scale_seconds = 60.0

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._init_magnet_controller_plugin()

    @property
    def name(self) -> str:
        return "Magnet Controller"

    @property
    def state_name(self) -> str:
        return "Control Value"

    @property
    def units(self) -> str:
        return "T"

    def configure(self) -> None:
        """Defer multi-segment rates until the generator issues each move."""
        if isinstance(self.sweep_generator, MultiSegmentRampSweepGenerator):
            self._raise_if_quenched(self._engine_state())
        else:
            super().configure()

    def set_sweep_rate(self, value: float) -> None:
        """Program the live field ramp rate for the next generator target."""
        if self.use_plugin_ramp_rate:
            self._apply_field_rate(max(0.0, float(value)), self._ensure_connected())

    def read_sweep_sample(self, *, refresh: bool = False) -> tuple[float, datetime]:
        """Read a recent field value with its timestamp from the magnet engine."""

        def field_sample(state: MagnetEngineState) -> tuple[float, datetime] | None:
            self._raise_if_quenched(state)
            if state.reading is not None and state.reading.field is not None:
                return state.reading.field, state.reading.timestamp
            return None

        return self._read_controller_sweep_sample(self._engine(), field_sample, refresh=refresh)

    def __next__(self) -> bool:
        """Advance the sweep using the configured sweep generator semantics."""
        return super().__next__()

    def _prepare_switch_heater(
        self, engine: MagnetControllerEngine, pending: SwitchHeaterNotReady
    ) -> None:
        """Exclude operator confirmation and heater warm-up from the sweep timeout."""
        started = time.monotonic()
        super()._prepare_switch_heater(engine, pending)
        elapsed = time.monotonic() - started
        self._sweep_start_time += elapsed
        self._sweep_deadline += elapsed

    @property
    def limits(self) -> tuple[float, float]:
        """Return symmetric limits with uncertainty for live field readings.

        The driver continues to enforce the exact configured limit for target
        commands.  The sweep loop, however, checks measured values and must
        allow small regulation, calibration, and rounding differences at the
        boundary.
        """
        _lower, upper = self._magnet_limits()
        if upper == float("inf"):
            return (float("-inf"), upper)
        measured_limit = abs(upper) * (1.0 + _LIMIT_READING_REL_TOLERANCE)
        return (-measured_limit, measured_limit)

    def to_json(self) -> dict[str, object]:
        data = super().to_json()
        data.update(self._magnet_settings_to_json())
        return data

    def _restore_from_json(self, data: dict[str, object]) -> None:
        super()._restore_from_json(data)
        self._restore_magnet_settings(data)
