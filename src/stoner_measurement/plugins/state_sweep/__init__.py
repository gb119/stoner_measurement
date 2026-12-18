"""State-sweep plugins."""

from stoner_measurement.plugins.state_sweep.base import StateSweepPlugin
from stoner_measurement.plugins.state_sweep.magnet_controller import (
    MagnetControllerSweepPlugin,
)
from stoner_measurement.plugins.state_sweep.sweep_time import SweepTimePlugin
from stoner_measurement.plugins.state_sweep.temperature_controller import (
    TemperatureControllerSweepPlugin,
)

__all__ = [
    "MagnetControllerSweepPlugin",
    "StateSweepPlugin",
    "SweepTimePlugin",
    "TemperatureControllerSweepPlugin",
]


def __getattr__(name: str):
    if name == "MotorControllerSweepPlugin":
        from stoner_measurement.core.externalised_controllers import motor_compat_attr

        return motor_compat_attr("plugins.sweep", name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
