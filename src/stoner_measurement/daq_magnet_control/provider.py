"""Launcher support for configured single-axis DAQ magnet services."""

from stoner_measurement.core.controller_providers import ControllerProvider, ControllerStatus

DAQ_MAGNET_PROVIDER_ID = "stoner_measurement.daq_magnet"
DEFAULT_DAQ_MAGNET_INSTANCE = "daq_magnet"


def _create_service(settings):
    from stoner_measurement.daq_magnet_control.engine import DaqMagnetService
    from stoner_measurement.instruments.daq_magnet_profile import MagnetProfile

    return DaqMagnetService(MagnetProfile.from_settings(settings))


def _create_panel(service, _context):
    from stoner_measurement.ui.daq_magnet_panel import DaqMagnetPanel

    return DaqMagnetPanel(service)


def _status(service):
    state = service.state
    return ControllerStatus(
        state.connection,
        can_connect=state.connection == "disconnected",
        can_disconnect=state.connection == "connected",
    )


def _subscribe(service, status, activity):
    def update(_state):
        status(_status(service))

    service.publisher.updated.connect(update)
    service.publisher.activity.connect(activity)

    def unsubscribe():
        service.publisher.updated.disconnect(update)
        service.publisher.activity.disconnect(activity)

    return unsubscribe


DAQ_MAGNET_PROVIDER = ControllerProvider(
    provider_id=DAQ_MAGNET_PROVIDER_ID,
    name="DAQ magnet",
    create_service=_create_service,
    create_panel=_create_panel,
    toolbar=True,
    status=_status,
    subscribe=_subscribe,
    is_safe=lambda service: service.is_safe,
    connect=lambda service: service.connect(),
    disconnect=lambda service: service.disconnect(),
    stop=lambda service: service.disconnect(),
    make_safe=lambda service: service.make_safe(),
)
