"""Plugins package for stoner_measurement.

This package provides the abstract base class hierarchy for all measurement
plugins, along with built-in demonstration plugins.

The plugin classes are organised into type-specific sub-packages:

* :mod:`stoner_measurement.plugins.trace` — collects (x, y) data traces from
  instruments (:class:`~stoner_measurement.plugins.trace.base.TracePlugin`).
* :mod:`stoner_measurement.plugins.state` — shared abstract ancestor for both
  state-scan and state-sweep plugin families
  (:class:`~stoner_measurement.plugins.state.base.StatePlugin`).
* :mod:`stoner_measurement.plugins.state_scan` — controls experimental state
  (field, temperature, motor position, etc.) via discrete-step scanning
  (:class:`~stoner_measurement.plugins.state_scan.base.StateScanPlugin`).
* :mod:`stoner_measurement.plugins.state_sweep` — executes sub-sequences in a
  generator-driven sweep loop
  (:class:`~stoner_measurement.plugins.state_sweep.base.StateSweepPlugin`).
* :mod:`stoner_measurement.plugins.monitor` — passively records auxiliary
  quantities at regular intervals
  (:class:`~stoner_measurement.plugins.monitor.base.MonitorPlugin`).
* :mod:`stoner_measurement.plugins.transform` — performs pure-computation
  transforms or reductions on collected data
  (:class:`~stoner_measurement.plugins.transform.base.TransformPlugin`).
* :mod:`stoner_measurement.plugins.sequence` — abstract mixin for plugins that
  may contain nested sub-steps in the sequence tree
  (:class:`~stoner_measurement.plugins.sequence.base.SequencePlugin`,
  :class:`~stoner_measurement.plugins.sequence.base.TopLevelSequence`).
* :mod:`stoner_measurement.plugins.command` — executes a single action in the
  sequence without instrument lifecycle steps
  (:class:`~stoner_measurement.plugins.command.base.CommandPlugin`,
  :class:`~stoner_measurement.plugins.command.save.SaveCommand`,
  :class:`~stoner_measurement.plugins.command.plot_trace.PlotTraceCommand`,
  :class:`~stoner_measurement.plugins.command.details.DetailsCommand`).

Built-in example plugins:

* :class:`~stoner_measurement.plugins.trace.dummy.DummyPlugin` — hardware-free
  RSJ I-V model (in :mod:`stoner_measurement.plugins.trace`).
* :class:`~stoner_measurement.plugins.state_scan.counter.CounterPlugin` —
  hardware-free counter (in :mod:`stoner_measurement.plugins.state_scan`).

Legacy aliases:

* :class:`~stoner_measurement.plugins.state_control.StateControlPlugin` —
  alias for :class:`~stoner_measurement.plugins.state_scan.StateScanPlugin`
  (in :mod:`stoner_measurement.plugins.state_control`).
"""

from stoner_measurement.core.plugin_outputs import PluginOutputs, ScalarOutput, TraceOutput
from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.command import (
    CommandPlugin,
    DetailsCommand,
    IfCommand,
    PlotTraceCommand,
    SaveCommand,
)
from stoner_measurement.plugins.monitor import (
    MagneticFieldMonitorPlugin,
    MonitorPlugin,
    TemperatureMonitorPlugin,
)
from stoner_measurement.plugins.sequence import (
    RunParallelPlugin,
    RunSequentiallyPlugin,
    SequencePlugin,
    TopLevelSequence,
)
from stoner_measurement.plugins.state import StatePlugin
from stoner_measurement.plugins.state_control import StateControlPlugin
from stoner_measurement.plugins.state_scan import (
    CounterPlugin,
    MagnetControllerScanPlugin,
    StateScanPlugin,
    TemperatureControllerScanPlugin,
)
from stoner_measurement.plugins.state_sweep import (
    MagnetControllerSweepPlugin,
    StateSweepPlugin,
    SweepTimePlugin,
    TemperatureControllerSweepPlugin,
)
from stoner_measurement.plugins.trace import TracePlugin
from stoner_measurement.plugins.transform import TransformPlugin

__all__ = [
    "BasePlugin",
    "PluginOutputs",
    "ScalarOutput",
    "TraceOutput",
    "CommandPlugin",
    "CounterPlugin",
    "DetailsCommand",
    "IfCommand",
    "MonitorPlugin",
    "MagneticFieldMonitorPlugin",
    "PlotTraceCommand",
    "SaveCommand",
    "RunParallelPlugin",
    "RunSequentiallyPlugin",
    "SequencePlugin",
    "StateControlPlugin",
    "StatePlugin",
    "StateScanPlugin",
    "MagnetControllerScanPlugin",
    "TemperatureControllerScanPlugin",
    "StateSweepPlugin",
    "MagnetControllerSweepPlugin",
    "SweepTimePlugin",
    "TemperatureControllerSweepPlugin",
    "TemperatureMonitorPlugin",
    "TopLevelSequence",
    "TracePlugin",
    "TransformPlugin",
]


_XRAY_EXPORTS = {
    "ReadDiffractometerCommand": "plugins.read",
    "SetDiffractometerCommand": "plugins.set_angle",
    "XrayDiffractometerScanPlugin": "plugins.scan",
}


_MOTOR_EXPORTS = {
    "MotorAngleMonitorPlugin": "plugins.monitor",
    "MotorControllerScanPlugin": "plugins.scan",
    "MotorControllerSweepPlugin": "plugins.sweep",
}


def __getattr__(name: str):
    if name in _MOTOR_EXPORTS:
        from stoner_measurement.core.externalised_controllers import motor_compat_attr

        return motor_compat_attr(_MOTOR_EXPORTS[name], name)
    if name in _XRAY_EXPORTS:
        from stoner_measurement.core.externalised_controllers import xray_compat_attr

        return xray_compat_attr(_XRAY_EXPORTS[name], name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
