"""Expose the built-in motor engine through controller provider discovery."""

from stoner_measurement.core.builtin_controller_adapter import builtin_provider, legacy_controller

MOTOR_INSTANCE_ID = "motor_position"


def motor_engine(sequence_engine, engine_type):
    """Find the registered motor, with a fallback for standalone callers."""
    return legacy_controller(sequence_engine, MOTOR_INSTANCE_ID, engine_type)


MOTOR_PROVIDER = builtin_provider(
    "motor",
    "Motor",
    "motor_control.engine:MotorControllerEngine",
    "ui.motor_panel:MotorControlPanel",
    safe_state=True,
)
