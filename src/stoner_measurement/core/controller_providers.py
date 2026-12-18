"""Application-scoped discovery and ownership for controller services."""

from __future__ import annotations

import importlib.metadata
import logging
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING, Any, Protocol

from stoner_measurement.core.externalised_controllers import missing_provider_message

if TYPE_CHECKING:
    from qtpy.QtGui import QIcon
    from qtpy.QtWidgets import QWidget

logger = logging.getLogger(__name__)
CONTROLLER_ENTRY_POINT_GROUP = "stoner_measurement.controller_providers"
CONTROLLER_API_VERSION = 1
_ID = re.compile(r"[a-z0-9][a-z0-9_.-]*\Z")


class ControllerService(Protocol):
    """Minimum service contract. Hardware-specific APIs belong on the service."""

    def shutdown(self) -> None:
        """Release owned resources, including after a partial connection."""


class ControllerLookup(Protocol):
    """Read-only lookup supplied to external displays and control panels."""

    def require[T](self, instance_id: str, service_type: type[T]) -> T:
        """Return the configured service or raise ``ControllerUnavailable``."""


class ControllerUnavailable(RuntimeError):
    """The requested instance is absent, failed or has the wrong service type."""


@dataclass(frozen=True)
class ControllerStatus:
    """Cached status for an indicator and its connection actions."""

    text: object = "disconnected"
    can_connect: bool = False
    can_disconnect: bool = False


@dataclass(frozen=True)
class ControllerConfiguration:
    """Advertise an opt-in instance, optionally with an editor in Preferences."""

    instance_id: str
    default_settings: Mapping[str, Any]
    edit: Callable[[str, Mapping[str, Any], QWidget], tuple[str, Mapping[str, Any]] | None] | None = None
    enablement: Callable[[Mapping[str, Any]], tuple[bool, str]] | None = None
    fixed_label: bool = False


@dataclass(frozen=True)
class ControllerProvider:
    """Versioned descriptor exported by a controller provider entry point.

    Factories run on the launcher thread. Service construction leaves hardware
    disconnected. A panel receives the shared service and a lookup context, and
    owns its own subscriptions. Status callbacks can arrive on any thread.
    Make Safe may wait on bounded work and can be called from a worker thread.
    Connect, disconnect and stop callbacks must return promptly in the GUI.
    """

    provider_id: str
    name: str
    create_service: Callable[[Mapping[str, Any]], ControllerService]
    api_version: int = CONTROLLER_API_VERSION
    create_panel: Callable[[Any, ControllerContext], QWidget] | None = None
    toolbar: bool = False
    multiple_instances: bool = True
    status: Callable[[Any], ControllerStatus] | None = None
    subscribe: (
        Callable[[Any, Callable[[ControllerStatus], None], Callable[[], None]], Callable[[], None]]
        | None
    ) = None
    is_safe: Callable[[Any], bool] | None = None
    connect: Callable[[Any], None] | None = None
    disconnect: Callable[[Any], None] | None = None
    stop: Callable[[Any], None] | None = None
    make_safe: Callable[[Any], None] | None = None
    subscribe_notice: Callable[[Any, Callable[[str], None]], Callable[[], None]] | None = None
    toolbar_icon: Callable[[int], QIcon] | None = None
    background_panel: bool = False
    configuration: ControllerConfiguration | None = None


@dataclass(frozen=True)
class ControllerInstance:
    """Stable ID and configuration of an instance in the selected profile."""

    instance_id: str
    provider_id: str
    label: str = ""
    settings: Mapping[str, Any] = field(default_factory=dict)
    enabled: bool = True


@dataclass(frozen=True)
class ControllerContext:
    """A service lookup with optional settings persistence for a hosted panel."""

    _registry: ControllerRegistry
    save_settings: Callable[[Mapping[str, Any]], None] | None = None

    def require[T](self, instance_id: str, service_type: type[T]) -> T:
        """Return a matching application-scoped service."""
        return self._registry.require(instance_id, service_type)


@dataclass
class _HostedService:
    service: ControllerService
    make_safe_lock: Lock = field(default_factory=Lock)


class ControllerRegistry:
    """Discover providers, start configured services and own their shutdown.

    Discovery, startup and shutdown run in the application thread. Once startup
    is complete, lookup borrows the already-created service from any thread.
    """

    def __init__(self, bundled: tuple[ControllerProvider, ...] = ()) -> None:
        self._bundled = {provider.provider_id: provider for provider in bundled}
        self._providers = self._bundled.copy()
        self._instances: dict[str, ControllerInstance] = {}
        self._services: dict[str, _HostedService] = {}
        self._diagnostics: list[str] = []
        self._errors: dict[str, str] = {}
        self._started = False
        self._closed = False
        self.context = ControllerContext(self)

    @property
    def diagnostics(self) -> tuple[str, ...]:
        """Return discovery, configuration and lifecycle diagnostics."""
        return tuple(self._diagnostics)

    @property
    def instances(self) -> tuple[ControllerInstance, ...]:
        """Return the configured instances, including unavailable instances."""
        return tuple(self._instances.values())

    @property
    def providers(self) -> tuple[ControllerProvider, ...]:
        """Return discovered providers, including those without instances."""
        return tuple(self._providers.values())

    def provider(self, provider_id: str) -> ControllerProvider | None:
        """Look up a discovered descriptor without accessing any hardware."""
        return self._providers.get(provider_id)

    def label(self, instance: ControllerInstance) -> str:
        """Return a display label that distinguishes instances of one provider."""
        provider = self.provider(instance.provider_id)
        if provider is not None and provider.configuration is not None and provider.configuration.fixed_label:
            if instance.instance_id == provider.configuration.instance_id:
                return provider.name
            return f"{provider.name} ({instance.instance_id})"
        if instance.label:
            return instance.label
        return f"{provider.name} ({instance.instance_id})" if provider else instance.instance_id

    def discover(self) -> None:
        """Load descriptors from installed metadata, isolating broken entries."""
        if self._started or self._closed:
            raise RuntimeError("Controller discovery must run before startup.")
        self._providers = self._bundled.copy()
        self._diagnostics.clear()
        try:
            entries = importlib.metadata.entry_points(group=CONTROLLER_ENTRY_POINT_GROUP)
        except Exception as exc:
            self._report(f"Could not discover controller providers: {exc}")
            return
        candidates = defaultdict(list)
        for entry in entries:
            distribution = (
                getattr(getattr(entry, "dist", None), "name", None) or "unknown distribution"
            )
            source = f"{distribution} entry point {entry.name!r}"
            try:
                loaded = entry.load()
                descriptor = loaded() if callable(loaded) else loaded
                self._validate_descriptor(entry.name, descriptor)
                if descriptor is self._bundled.get(entry.name):
                    continue
                candidates[entry.name].append((descriptor, source))
            except Exception as exc:
                self._report(f"Could not load controller provider from {source}: {exc}")
        for provider_id, matches in sorted(candidates.items()):
            sources = ", ".join(sorted(source for _, source in matches))
            if provider_id in self._bundled or len(matches) > 1:
                self._report(f"Duplicate controller provider ID {provider_id!r}: {sources}")
                continue
            self._providers[provider_id] = matches[0][0]

    @staticmethod
    def _validate_descriptor(entry_name: str, descriptor: ControllerProvider) -> None:
        if not isinstance(descriptor, ControllerProvider):
            raise TypeError("Expected a ControllerProvider descriptor.")
        if not _ID.fullmatch(entry_name) or descriptor.provider_id != entry_name:
            raise ValueError("Provider ID must be valid and match the entry point name.")
        if not isinstance(descriptor.name, str) or not descriptor.name.strip():
            raise ValueError("A controller provider requires a name.")
        if descriptor.api_version != CONTROLLER_API_VERSION:
            raise ValueError(f"Unsupported controller API version {descriptor.api_version!r}.")
        if not callable(descriptor.create_service):
            raise TypeError("A controller provider requires a service factory.")
        configuration = descriptor.configuration
        if configuration is not None:
            if not isinstance(configuration, ControllerConfiguration):
                raise TypeError("Expected a ControllerConfiguration descriptor.")
            if not isinstance(configuration.instance_id, str) or not _ID.fullmatch(
                configuration.instance_id
            ):
                raise ValueError("A configurable provider requires a valid default instance ID.")
            if not isinstance(configuration.default_settings, Mapping):
                raise TypeError("Default controller settings must be a mapping.")
            if any(
                callback is not None and not callable(callback)
                for callback in (configuration.edit, configuration.enablement)
            ):
                raise TypeError("Controller configuration callbacks must be callable.")
        for attribute in (
            "create_panel",
            "status",
            "subscribe",
            "subscribe_notice",
            "toolbar_icon",
            "is_safe",
            "connect",
            "disconnect",
            "stop",
            "make_safe",
        ):
            value = getattr(descriptor, attribute)
            if value is not None and not callable(value):
                raise TypeError(f"Controller provider {attribute} must be callable.")

    def start(self, instances: tuple[ControllerInstance, ...]) -> None:
        """Create each configured service once without connecting hardware."""
        if self._started or self._closed:
            raise RuntimeError("Controller registry has already started or closed.")
        self._started = True
        seen_providers = set()
        for instance in instances:
            instance_id = instance.instance_id
            if (
                not isinstance(instance_id, str)
                or not _ID.fullmatch(instance_id)
                or instance_id in self._instances
            ):
                self._report(f"Invalid or duplicate controller instance ID {instance_id!r}")
                continue
            self._instances[instance_id] = instance
            provider = self.provider(instance.provider_id)
            try:
                if provider is None:
                    raise ControllerUnavailable(missing_provider_message(instance.provider_id))
                if not provider.multiple_instances and provider.provider_id in seen_providers:
                    raise ValueError("provider supports only one instance")
                seen_providers.add(provider.provider_id)
                service = provider.create_service(deepcopy(dict(instance.settings)))
                if not callable(getattr(service, "shutdown", None)):
                    raise TypeError("controller service must expose shutdown()")
                if any(service is other.service for other in self._services.values()):
                    raise ValueError("service is already owned by another instance")
                self._services[instance_id] = _HostedService(service)
            except Exception as exc:
                error = f"Controller {instance_id!r} unavailable: {exc}"
                self._errors[instance_id] = error
                self._report(error)

    def require[T](self, instance_id: str, service_type: type[T]) -> T:
        """Look up a service by instance ID and check its expected runtime type."""
        service = self._hosted_service(instance_id).service
        if not isinstance(service, service_type):
            raise ControllerUnavailable(
                f"Controller {instance_id!r} does not provide {service_type.__name__}."
            )
        return service

    def _hosted_service(self, instance_id: str) -> _HostedService:
        hosted = None if self._closed else self._services.get(instance_id)
        if hosted is None:
            raise ControllerUnavailable(
                self._errors.get(instance_id, f"No controller instance {instance_id!r}.")
            )
        return hosted

    def supports_make_safe(self, instance_id: str) -> bool:
        """Return whether a configured provider declares Make Safe."""
        instance = self._instances.get(instance_id)
        provider = self.provider(instance.provider_id) if instance is not None else None
        return provider is not None and provider.make_safe is not None

    def make_safe(self, instance_id: str) -> None:
        """Dispatch Make Safe through the configured instance's service."""
        hosted = self._hosted_service(instance_id)
        provider = self._providers[self._instances[instance_id].provider_id]
        if provider.make_safe is None:
            raise ControllerUnavailable(f"Controller {instance_id!r} does not support Make Safe.")
        with hosted.make_safe_lock:
            if self._closed:
                raise ControllerUnavailable("The controller registry is shutting down.")
            provider.make_safe(hosted.service)

    def shutdown(self) -> None:
        """Retire all owned services once, continuing after individual failures."""
        if self._closed:
            return
        self._closed = True
        for instance_id, hosted in reversed(tuple(self._services.items())):
            try:
                with hosted.make_safe_lock:
                    pass  # Drain accepted Make Safe calls before joining any provider worker.
                hosted.service.shutdown()
            except Exception as exc:
                self._report(f"Controller {instance_id!r} shutdown failed: {exc}")
        self._services.clear()

    def _report(self, message: str) -> None:
        self._diagnostics.append(message)
        logger.warning(message)
