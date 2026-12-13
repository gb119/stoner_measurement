"""Descriptors and stable instance IDs for the bundled controllers."""

from functools import partial

from stoner_measurement.core.builtin_controller_adapter import builtin_provider
from stoner_measurement.core.controller_providers import ControllerInstance, ControllerStatus
from stoner_measurement.motor_control.provider import MOTOR_INSTANCE_ID, MOTOR_PROVIDER

TEMPERATURE_INSTANCE_ID = "temperature"
MAGNET_INSTANCE_ID = "magnetic_field"
PRESSURE_INSTANCE_ID = "pressure"
XRAY_INSTANCE_ID = "xray"


def _temperature_status(engine, status=None):
    status = engine.status if status is None else status
    return ControllerStatus(
        status,
        can_connect=status.value != "stopped"
        and any(
            engine.controller_enabled(slot) and session.connected_driver is None
            for slot, session in engine.controllers.items()
        ),
        can_disconnect=any(
            session.connected_driver is not None for session in engine.controllers.values()
        ),
    )


def _temperature_connection(engine, *, connect):
    from qtpy.QtWidgets import QApplication, QMessageBox

    from stoner_measurement.ui.temperature_tasks import tasks_for

    title = "Temperature Connect" if connect else "Temperature Disconnect"
    for slot, session in engine.controllers.items():
        if connect and (
            not engine.controller_enabled(slot) or session.connected_driver is not None
        ):
            continue
        work = session.connect_preferred_driver if connect else session.disconnect_instrument
        tasks_for(engine).submit(
            engine,
            ("temperature-connection", slot),
            session,
            work,
            lambda _result: None,
            lambda error, slot=slot: QMessageBox.warning(
                QApplication.activeWindow(), title, f"{slot.capitalize()} controller: {error}"
            ),
            lifecycle=True,
        )


TEMPERATURE_PROVIDER = builtin_provider(
    "temperature",
    "Temperature",
    "temperature_control.engine:TemperatureControllerEngine",
    "ui.temperature_panel:TemperatureControlPanel",
    safe_state=True,
    status=_temperature_status,
    connect=partial(_temperature_connection, connect=True),
    disconnect=partial(_temperature_connection, connect=False),
    watch_connections=True,
)
MAGNET_PROVIDER = builtin_provider(
    "magnet",
    "Magnet",
    "magnet_control.engine:MagnetControllerEngine",
    "ui.magnet_panel:MagnetControlPanel",
    safe_state=True,
)
PRESSURE_PROVIDER = builtin_provider(
    "pressure",
    "Pressure",
    "pressure_control.engine:PressureControllerEngine",
    "ui.pressure_panel:PressureControlPanel",
    notice=True,
)
XRAY_PROVIDER = builtin_provider(
    "xray",
    "X-ray",
    "xray_control.engine:XrayControllerEngine",
    "ui.xray_panel:XrayControlPanel",
    notice=True,
)

BUILTIN_CONTROLLERS = {
    TEMPERATURE_INSTANCE_ID: TEMPERATURE_PROVIDER,
    MAGNET_INSTANCE_ID: MAGNET_PROVIDER,
    MOTOR_INSTANCE_ID: MOTOR_PROVIDER,
    PRESSURE_INSTANCE_ID: PRESSURE_PROVIDER,
    XRAY_INSTANCE_ID: XRAY_PROVIDER,
}
BUILTIN_INSTANCES = tuple(
    ControllerInstance(key, provider.provider_id, provider.name)
    for key, provider in BUILTIN_CONTROLLERS.items()
)
