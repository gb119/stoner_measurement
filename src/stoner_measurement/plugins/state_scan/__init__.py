"""State-scan sub-package — plugins that command hardware to move to set-points.

Exports :class:`StateScanPlugin` (abstract base) and :class:`CounterPlugin`
(built-in example implementation).
"""

from stoner_measurement.plugins.state_scan.base import StateScanPlugin
from stoner_measurement.plugins.state_scan.counter import CounterPlugin
from stoner_measurement.plugins.state_scan.daqmx import DaqmxPointScanPlugin
from stoner_measurement.plugins.state_scan.k6221_2182a import Keithley6221PointScanPlugin
from stoner_measurement.plugins.state_scan.keithley_2400 import (
    Keithley2400PointScanPlugin,
)
from stoner_measurement.plugins.state_scan.magnet_controller import (
    MagnetControllerScanPlugin,
)
from stoner_measurement.plugins.state_scan.network_analyser import (
    NetworkAnalyserPointScanPlugin,
)
from stoner_measurement.plugins.state_scan.temperature_controller import (
    TemperatureControllerScanPlugin,
)

__all__ = [
    "CounterPlugin",
    "DaqmxPointScanPlugin",
    "Keithley2400PointScanPlugin",
    "Keithley6221PointScanPlugin",
    "MagnetControllerScanPlugin",
    "NetworkAnalyserPointScanPlugin",
    "StateScanPlugin",
    "TemperatureControllerScanPlugin",
]


_XRAY_EXPORTS = {
    "XrayDiffractometerScanPlugin": "plugins.scan",
}


_MOTOR_EXPORTS = {
    "MotorControllerScanPlugin": "plugins.scan",
}


def __getattr__(name: str):
    if name in _MOTOR_EXPORTS:
        from stoner_measurement.core.externalised_controllers import motor_compat_attr

        return motor_compat_attr(_MOTOR_EXPORTS[name], name)
    if name in _XRAY_EXPORTS:
        from stoner_measurement.core.externalised_controllers import xray_compat_attr

        return xray_compat_attr(_XRAY_EXPORTS[name], name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
