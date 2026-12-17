"""Adapt existing Qt controller engines to the controller provider contract."""

from functools import partial
from importlib import import_module

from stoner_measurement.core.controller_providers import ControllerProvider, ControllerStatus


def legacy_controller[T](sequence_engine, instance_id: str, engine_type: type[T]) -> T:
    """Borrow the registered controller, with a fallback for standalone use."""
    registry = getattr(sequence_engine, "controller_registry", None)
    if registry is not None:
        return registry.require(instance_id, engine_type)
    return getattr(engine_type, "instance")()


def _load(reference):
    module, name = reference.split(":")
    return getattr(import_module(f"stoner_measurement.{module}"), name)


def controller_status(engine, status=None):
    """Adapt a Qt controller's status to the launcher contract."""
    status = engine.status if status is None else status
    return ControllerStatus(
        status,
        can_connect=status.value in {"disconnected", "error"},
        can_disconnect=status.value not in {"disconnected", "stopped"},
    )


def subscribe_controller(engine, changed, activity, *, status=controller_status, watch_connections=False):
    """Forward status and polling signals and return their unsubscribe callback."""
    def report(value):
        changed(status(engine, value))

    def connection_changed():
        changed(status(engine))

    publisher = engine.publisher
    publisher.engine_status_changed.connect(report)
    publisher.poll_activity.connect(activity)
    if watch_connections:
        publisher.connection_changed.connect(connection_changed)

    def unsubscribe():
        publisher.engine_status_changed.disconnect(report)
        publisher.poll_activity.disconnect(activity)
        if watch_connections:
            publisher.connection_changed.disconnect(connection_changed)

    return unsubscribe


def subscribe_controller_notice(engine, callback):
    """Forward Make Safe reminders and return their unsubscribe callback."""
    signal = engine.publisher.make_safe_unavailable
    signal.connect(callback)
    return partial(signal.disconnect, callback)


def builtin_provider(
    provider_id,
    name,
    engine,
    panel,
    *,
    safe_state=False,
    notice=False,
    status=controller_status,
    connect=None,
    disconnect=None,
    watch_connections=False,
):
    """Declare the common launcher capabilities of an existing engine."""
    return ControllerProvider(
        provider_id=f"stoner_measurement.{provider_id}",
        name=name,
        create_service=lambda _settings: _load(engine).instance(managed_by_host=True),
        create_panel=lambda service, _lookup: _load(panel)(engine=service),
        toolbar=True,
        multiple_instances=False,
        status=status,
        subscribe=partial(subscribe_controller, status=status, watch_connections=watch_connections),
        subscribe_notice=subscribe_controller_notice if notice else None,
        is_safe=(lambda service: service.is_safe) if safe_state else None,
        connect=connect or (lambda service: service.connect_preferred_driver()),
        disconnect=disconnect or (lambda service: service.disconnect_instrument()),
        stop=lambda service: service.stop(),
        make_safe=lambda service: service.make_safe(),
    )
