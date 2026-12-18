"""Monitor sub-package — plugins that passively record experimental state.

Exports :class:`MonitorPlugin` (abstract base) from
:mod:`stoner_measurement.plugins.monitor.base` and concrete monitor plugins.
"""

from stoner_measurement.plugins.monitor.base import MonitorPlugin
from stoner_measurement.plugins.monitor.magnet_controller import (
    MagneticFieldMonitorPlugin,
)
from stoner_measurement.plugins.monitor.temperature_controller import (
    TemperatureMonitorPlugin,
)

__all__ = [
    "MonitorPlugin",
    "MagneticFieldMonitorPlugin",
    "TemperatureMonitorPlugin",
]


_PRESSURE_EXPORTS = {
    "PressureMonitorPlugin": "stoner_measurement_pressure.plugins.monitor",
}


_MOTOR_EXPORTS = {
    "MotorAngleMonitorPlugin": "plugins.monitor",
}


def __getattr__(name: str):
    if name in _MOTOR_EXPORTS:
        from stoner_measurement.core.externalised_controllers import motor_compat_attr

        return motor_compat_attr(_MOTOR_EXPORTS[name], name)
    if name in _PRESSURE_EXPORTS:
        from stoner_measurement.core.externalised_controllers import extension_compat_attr

        return extension_compat_attr(_PRESSURE_EXPORTS[name], name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
