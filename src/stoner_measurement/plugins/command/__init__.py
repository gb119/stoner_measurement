"""Command sub-package — single-action plugins for the sequence engine.

Exports :class:`CommandPlugin` (abstract base) from
:mod:`stoner_measurement.plugins.command.base`, :class:`SaveCommand`
(built-in concrete implementation) from
:mod:`stoner_measurement.plugins.command.save`,
:class:`PlotTraceCommand` from
:mod:`stoner_measurement.plugins.command.plot_trace`,
:class:`PlotPointsCommand` from
:mod:`stoner_measurement.plugins.command.plot_points`,
:class:`PlotClearCommand` from
:mod:`stoner_measurement.plugins.command.plot_clear`,
:class:`WaitCommand` from :mod:`stoner_measurement.plugins.command.wait`,
:class:`WaitUntilCommand` from :mod:`stoner_measurement.plugins.command.wait_until`,
:class:`StatusCommand` from :mod:`stoner_measurement.plugins.command.status`,
:class:`AlertCommand` from :mod:`stoner_measurement.plugins.command.alert`,
:class:`IfCommand` from :mod:`stoner_measurement.plugins.command.if_command`,
:class:`BreakIfCommand` and :class:`ContinueIfCommand` from
:mod:`stoner_measurement.plugins.command.loop_control`,
:class:`DetailsCommand` from :mod:`stoner_measurement.plugins.command.details`,
and :class:`EditFunctionScanCommand` from
:mod:`stoner_measurement.plugins.command.edit_function_scan`.
"""

from stoner_measurement.plugins.command.alert import AlertCommand
from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.plugins.command.daqmx_set import DaqmxSetCommand
from stoner_measurement.plugins.command.details import DetailsCommand
from stoner_measurement.plugins.command.edit_function_scan import EditFunctionScanCommand
from stoner_measurement.plugins.command.evaluate_expression import EvaluateExpressionCommand
from stoner_measurement.plugins.command.if_command import IfCommand
from stoner_measurement.plugins.command.keithley_set import (
    Keithley2400SetCommand,
    Keithley6221SetCommand,
)
from stoner_measurement.plugins.command.loop_control import (
    BreakIfCommand,
    ContinueIfCommand,
    SkipCollectionCommand,
)
from stoner_measurement.plugins.command.make_safe import MakeSafeCommand
from stoner_measurement.plugins.command.network_analyser_set import (
    NetworkAnalyserSetCommand,
)
from stoner_measurement.plugins.command.plot_clear import PlotClearCommand
from stoner_measurement.plugins.command.plot_markers import (
    AddPlotMarkerCommand,
    RemovePlotMarkersCommand,
)
from stoner_measurement.plugins.command.plot_points import PlotPointsCommand
from stoner_measurement.plugins.command.plot_trace import PlotTraceCommand
from stoner_measurement.plugins.command.read_electrometer import ReadElectrometerCommand
from stoner_measurement.plugins.command.read_multimeter import ReadMultimeterCommand
from stoner_measurement.plugins.command.reconfigure import ReconfigureCommand
from stoner_measurement.plugins.command.run_again import RunAgainCommand
from stoner_measurement.plugins.command.save import SaveCommand
from stoner_measurement.plugins.command.set_field import SetFieldCommand
from stoner_measurement.plugins.command.set_temperature import SetTemperatureCommand
from stoner_measurement.plugins.command.status import StatusCommand
from stoner_measurement.plugins.command.wait import WaitCommand
from stoner_measurement.plugins.command.wait_until import WaitUntilCommand

__all__ = [
    "Keithley2400SetCommand",
    "Keithley6221SetCommand",
    "AddPlotMarkerCommand",
    "AlertCommand",
    "BreakIfCommand",
    "CommandPlugin",
    "ContinueIfCommand",
    "SkipCollectionCommand",
    "DaqmxSetCommand",
    "DetailsCommand",
    "EditFunctionScanCommand",
    "EvaluateExpressionCommand",
    "IfCommand",
    "MakeSafeCommand",
    "NetworkAnalyserSetCommand",
    "PlotClearCommand",
    "PlotPointsCommand",
    "PlotTraceCommand",
    "ReadElectrometerCommand",
    "ReadMultimeterCommand",
    "ReconfigureCommand",
    "RunAgainCommand",
    "RemovePlotMarkersCommand",
    "SaveCommand",
    "SetFieldCommand",
    "SetTemperatureCommand",
    "StatusCommand",
    "WaitCommand",
    "WaitUntilCommand",
]


_XRAY_EXPORTS = {
    "ReadDiffractometerCommand": "plugins.read",
    "SetDiffractometerCommand": "plugins.set_angle",
}


_PRESSURE_EXPORTS = {
    "PressureGaugeChannelCommand": "stoner_measurement_pressure.plugins.gauge_channel",
    "PressureSetFlowCommand": "stoner_measurement_pressure.plugins.set_flow",
    "SetFlowCommand": "stoner_measurement_pressure.plugins.set_flow",
}


_MOTOR_EXPORTS = {
    "SetPositionCommand": "plugins.set_position",
}


def __getattr__(name: str):
    if name in _MOTOR_EXPORTS:
        from stoner_measurement.core.externalised_controllers import motor_compat_attr

        return motor_compat_attr(_MOTOR_EXPORTS[name], name)
    if name in _PRESSURE_EXPORTS:
        from stoner_measurement.core.externalised_controllers import extension_compat_attr

        return extension_compat_attr(_PRESSURE_EXPORTS[name], name)
    if name in _XRAY_EXPORTS:
        from stoner_measurement.core.externalised_controllers import xray_compat_attr

        return xray_compat_attr(_XRAY_EXPORTS[name], name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
