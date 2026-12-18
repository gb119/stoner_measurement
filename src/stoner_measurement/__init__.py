"""stoner_measurement — A Qt (PyQt5/PyQt6 via qtpy) application for running scientific measurements."""

from stoner_measurement.instruments import (
    SimulatedMagnetController,
    SimulatedMotorController,
    SimulatedTemperatureController,
)
from stoner_measurement.magnet_control import (
    MagnetControllerEngine,
    MagnetEngineState,
    MagnetEngineStatus,
    MagnetPublisher,
    MagnetReading,
    MagnetStabilityConfig,
)
from stoner_measurement.motor_control import (
    MotorControllerEngine,
    MotorEngineState,
    MotorEngineStatus,
    MotorPublisher,
    MotorReading,
    MotorStabilityConfig,
)
from stoner_measurement.temperature_control import (
    EngineStatus,
    LoopSettings,
    StabilityConfig,
    TemperatureChannelReading,
    TemperatureControllerEngine,
    TemperatureEngineState,
    TemperaturePublisher,
)

__version__ = "0.10.0rc2"
__author__ = "Gavin Burnell"

__all__ = [
    "__author__",
    "__version__",
    "EngineStatus",
    "LoopSettings",
    "MagnetControllerEngine",
    "SimulatedMagnetController",
    "SimulatedMotorController",
    "SimulatedTemperatureController",
    "MagnetEngineState",
    "MagnetEngineStatus",
    "MagnetPublisher",
    "MagnetReading",
    "MagnetStabilityConfig",
    "MotorControllerEngine",
    "MotorEngineState",
    "MotorEngineStatus",
    "MotorPublisher",
    "MotorReading",
    "MotorStabilityConfig",
    "StabilityConfig",
    "TemperatureChannelReading",
    "TemperatureControllerEngine",
    "TemperatureEngineState",
    "TemperaturePublisher",
]


_PRESSURE_EXPORTS = {
    "PressureControllerEngine": "stoner_measurement_pressure.controller",
    "PressureEngineReading": "stoner_measurement_pressure.controller",
    "PressureEngineState": "stoner_measurement_pressure.controller",
    "PressureEngineStatus": "stoner_measurement_pressure.controller",
    "PressurePublisher": "stoner_measurement_pressure.controller",
    "SimulatedMassFlowController": "stoner_measurement_pressure.instruments.simulated",
    "SimulatedPressureGaugeController": "stoner_measurement_pressure.instruments.simulated",
}


def __getattr__(name: str):
    if name in _PRESSURE_EXPORTS:
        from stoner_measurement.core.externalised_controllers import extension_compat_attr

        return extension_compat_attr(_PRESSURE_EXPORTS[name], name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
