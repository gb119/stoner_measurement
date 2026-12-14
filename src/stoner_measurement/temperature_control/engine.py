"""Singleton temperature controller engine.

Provides :class:`TemperatureControllerEngine`, a singleton
:class:`~PyQt6.QtCore.QObject` that owns all hardware communication with a
:class:`~stoner_measurement.instruments.temperature_controller.TemperatureController`
driver.  The engine runs a polling :class:`~PyQt6.QtCore.QTimer`, calculates
derived quantities (rate of change, stability flags), and publishes results
via a :class:`~stoner_measurement.temperature_control.pubsub.TemperaturePublisher`.

UI panels and sequence plugins interact with the engine through its public
command API; they never talk to instrument drivers directly.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from bisect import bisect_left
from collections import deque
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from itertools import pairwise
from traceback import format_exc
from typing import TYPE_CHECKING

from qtpy.QtCore import QObject

from stoner_measurement.core.controller_lifecycle import controller_instance, release_controller
from stoner_measurement.core.controller_polling import (
    ControllerPoller,
    ControllerSafeState,
    ControllerTimer,
    ControllerUpdates,
    controller_action,
    controller_setting,
    estimate_travel_seconds,
    retry_controller_read,
)
from stoner_measurement.instruments.addressing import (
    parse_ethernet_address,
    parse_serial_address,
)
from stoner_measurement.instruments.driver_manager import InstrumentDriverManager
from stoner_measurement.instruments.protocol import LakeshoreProtocol, OxfordProtocol
from stoner_measurement.instruments.protocol.mercury import MercuryProtocol
from stoner_measurement.instruments.temperature_controller import ControlMode, SensorStatus
from stoner_measurement.instruments.transport import (
    EthernetTransport,
    GpibTransport,
    NullTransport,
    SerialTransport,
)
from stoner_measurement.qt_compat import pyqtSlot
from stoner_measurement.temperature_control.config import (
    load_temperature_controller_config,
    normalise_configuration,
    save_temperature_controller_config,
)
from stoner_measurement.temperature_control.pubsub import TemperaturePublisher
from stoner_measurement.temperature_control.service import TemperatureServiceMixin
from stoner_measurement.temperature_control.types import (
    EngineStatus,
    LoopSettings,
    StabilityBand,
    StabilityConfig,
    StabilityDiagnostics,
    TemperatureChannelReading,
    TemperatureEngineState,
)

if TYPE_CHECKING:
    from stoner_measurement.instruments.protocol.base import BaseProtocol
    from stoner_measurement.instruments.temperature_controller import (
        InputChannelSettings,
        TemperatureController,
        TemperatureReading,
        ZoneEntry,
    )
    from stoner_measurement.instruments.transport.base import BaseTransport
logger = logging.getLogger(__name__)

#: Number of timestamped readings kept per channel for rate-of-change estimation.
_HISTORY_SIZE = 60

#: Default polling interval in milliseconds.
_DEFAULT_POLL_INTERVAL_MS = 1000


class _ControllerSession(ControllerSafeState, QObject):
    """Singleton engine that mediates all communication with a temperature controller.

    The engine owns the hardware driver reference and a polling :class:`~PyQt6.QtCore.QTimer`
    that queries the instrument, computes derived quantities, and publishes
    results via its :attr:`publisher`.  It persists for the lifetime of the
    application and continues polling when the UI panel is closed.

    Obtain the singleton instance via :meth:`instance`.  Destroy it by calling
    :meth:`shutdown` (also called automatically on
    :attr:`~PyQt6.QtWidgets.QApplication.aboutToQuit`).

    Attributes:
        publisher (TemperaturePublisher):
            The pub/sub bus; connect to its signals to receive live data.

    Examples:
        >>> from qtpy.QtWidgets import QApplication
        >>> _ = QApplication.instance() or QApplication([])
        >>> from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
        >>> engine = TemperatureControllerEngine.instance()
        >>> engine is TemperatureControllerEngine.instance()
        True
        >>> from stoner_measurement.temperature_control.types import EngineStatus
        >>> engine.status
        <EngineStatus.DISCONNECTED: 'disconnected'>
        >>> engine.shutdown()
        >>> engine.status
        <EngineStatus.STOPPED: 'stopped'>
    """

    _singleton: TemperatureControllerEngine | None = None

    def __init__(self, parent: QObject | None = None, *, config=None, managed=False) -> None:
        """Initialise the engine.

        Args:
            parent (QObject | None):
                Optional Qt parent.
        """
        super().__init__(parent)

        self._managed = managed
        self.publisher: TemperaturePublisher = TemperaturePublisher(self)

        self._driver = None  # TemperatureController | None
        self._connected_driver_name: str | None = None
        self._connected_transport_name: str | None = None
        self._connected_address: str | None = None

        self._preferred_driver_name: str = ""
        self._preferred_transport_name: str = "Null (test)"
        self._preferred_address: str = ""

        self._status: EngineStatus = EngineStatus.DISCONNECTED
        self._stability_config: StabilityConfig = StabilityConfig()

        # Per-channel rolling history: deque of (datetime, float) pairs.
        self._history: dict[str, deque[tuple[datetime, float]]] = {}
        # Per-loop time when the loop first became "at setpoint" in this
        # continuous run (None means not currently at setpoint).
        self._at_setpoint_since: dict[int, datetime | None] = {}
        # Per-loop time when stability was last lost (used for hysteresis).
        self._unstable_since: dict[int, datetime | None] = {}
        # Current stable flags (persisted across polls for hysteresis).
        self._stable: dict[int, bool] = {}
        # Final commanded setpoint for each loop.  A controller may report an
        # instantaneous ramping setpoint, which must not be used as the
        # stability target.
        self._target_setpoints: dict[int, float] = {}
        self._stability_value_history: dict[int, deque[tuple[datetime, float, float]]] = {}
        self._stability_diagnostics: dict[int, StabilityDiagnostics] = {}
        self._stability_sources = {}
        self._latest_state: TemperatureEngineState = TemperatureEngineState(engine_status=self._status)
        self._latest_state_time: float | None = None

        self._controller_poller = ControllerPoller()
        self._state_updates = ControllerUpdates(self.publisher)
        self._timer = ControllerTimer(self)
        self._engine_lock = threading.RLock()
        self._polling_rate_hz = 1.0
        self._timer.setInterval(_DEFAULT_POLL_INTERVAL_MS)
        self._timer.timeout.connect(self._poll)
        self._apply_configuration(load_temperature_controller_config() if config is None else config)

    def _apply_configuration(self, config: dict) -> None:
        """Apply engine configuration values from a mapping."""
        local = config.get("controllers", {}).get("primary", config)
        self._itc503_calibration = deepcopy(local.get("itc503_calibration", {}))
        connection = config.get("connection")
        if isinstance(connection, dict):
            self._preferred_driver_name = str(connection.get("driver", ""))
            self._preferred_transport_name = str(
                connection.get("transport", "Null (test)")
            )
            self._preferred_address = str(connection.get("address", ""))

        polling_rate = config.get("polling_rate_hz")
        poll_interval = config.get("poll_interval_ms")
        if isinstance(polling_rate, (int, float)):
            self.set_polling_rate(float(polling_rate))
        elif isinstance(poll_interval, int):
            self.set_poll_interval(poll_interval)

        stability = config.get("stability")
        if isinstance(stability, dict):
            self.set_stability_config(_stability_config_from_mapping(stability, self._stability_config))

    # ------------------------------------------------------------------
    # Singleton access
    # ------------------------------------------------------------------

    @classmethod
    def instance(cls, *, managed_by_host: bool = False) -> TemperatureControllerEngine:
        """Return the singleton engine, creating it on first call.

        Returns:
            (TemperatureControllerEngine):
                The singleton engine instance.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
            >>> e1 = TemperatureControllerEngine.instance()
            >>> e2 = TemperatureControllerEngine.instance()
            >>> e1 is e2
            True
        """
        return controller_instance(cls, _qapp, managed_by_host=managed_by_host)

    # ------------------------------------------------------------------
    # Status property
    # ------------------------------------------------------------------

    @property
    def status(self) -> EngineStatus:
        """The current operational status of the engine.

        Returns:
            (EngineStatus):
                Current :class:`~stoner_measurement.temperature_control.types.EngineStatus`.
        """
        return self._status

    # ------------------------------------------------------------------
    # Public command API
    # ------------------------------------------------------------------

    @controller_setting
    def connect_instrument(self, driver) -> None:
        """Connect to a temperature controller driver and start polling.

        Args:
            driver (TemperatureController):
                A fully constructed
                :class:`~stoner_measurement.instruments.temperature_controller.TemperatureController`
                instance. The engine opens it (if needed), verifies identity,
                and takes ownership of its lifecycle.

        Raises:
            RuntimeError:
                If the engine has been shut down.
        """
        guard = getattr(self, "_driver_guard", None)
        if guard is not None:
            guard(driver)
        with self._engine_lock:
            if self._status == EngineStatus.STOPPED:
                raise RuntimeError("Engine has been shut down and cannot accept new connections.")
            self._timer.stop()
            if self._driver is not None:
                self._disconnect_driver(self._driver, log_context="before replacing temperature controller")
            self._driver = None
            self._connected_driver_name = None
            self._connected_transport_name = None
            self._connected_address = None
            self._invalidate_state()
            try:
                if driver.get_capabilities().input_settings_model == "itc503":
                    driver.configure_temperature_scales(self._itc503_calibration)
                if not driver.is_connected:
                    driver.connect()
                else:
                    driver.confirm_identity()
            except Exception as exc:
                self._driver = None
                self._set_status(EngineStatus.ERROR)
                logger.error("Exception %s\n%s", exc, format_exc())
                try:
                    driver.disconnect()
                except Exception as cleanup_error:
                    self._driver = driver
                    self._set_status(EngineStatus.ERROR)
                    self.publisher.connection_changed.emit()
                    raise cleanup_error from exc
                self.publisher.connection_changed.emit()
                raise
            self._driver = driver
            self._connected_driver_name = type(driver).__name__
            self._history.clear()
            self._at_setpoint_since.clear()
            self._unstable_since.clear()
            self._stable.clear()
            self._target_setpoints.clear()
            self._stability_value_history.clear()
            self._stability_diagnostics.clear()
            self._stability_sources.clear()
            self._set_status(EngineStatus.CONNECTED)
            if not self._managed and self._polling_rate_hz > 0:
                self._timer.start()
        self.publisher.connection_changed.emit()
        logger.info("TemperatureControllerEngine: connected to %s", type(driver).__name__)

    def connect_driver(self, driver_name: str, transport_name: str, address: str) -> None:
        """Instantiate and connect a temperature controller from identifiers.

        Args:
            driver_name (str):
                Registered instrument driver name.
            transport_name (str):
                Transport type name (``"Serial"``, ``"GPIB"``,
                ``"Ethernet"``, or ``"Null"``).
            address (str):
                Transport address string. Serial format is
                ``"port=<device>;baud=<rate>"``.

        Raises:
            RuntimeError:
                If the engine has been shut down.
            Exception:
                Any exception raised while resolving or connecting the driver.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = TemperatureControllerEngine()
            >>> engine.connect_driver("Lakeshore335", "Null", "")  # doctest: +SKIP
            >>> engine.shutdown()
        """
        guard = getattr(self, "_connection_guard", None)
        if guard is not None:
            guard(transport_name, address)
        driver_cls = self._resolve_driver_class(driver_name)
        transport = self._build_transport(transport_name, address)
        protocol = self._build_protocol(driver_name)
        driver = driver_cls(transport=transport, protocol=protocol)
        self.connect_instrument(driver)
        self._connected_driver_name = driver_name
        self._connected_transport_name = transport_name
        self._connected_address = address
        self.publisher.connection_changed.emit()

    def connect_preferred_driver(self) -> None:
        """Connect using the persisted preferred driver and transport settings.

        Returns immediately when a controller is already connected.

        Raises:
            RuntimeError:
                If no preferred driver has been configured.
            Exception:
                Any exception raised while constructing or connecting the
                preferred driver.
        """
        if self.connected_driver is not None:
            return
        driver_name = self.preferred_driver_name.strip()
        if not driver_name:
            raise RuntimeError(
                "No persisted temperature-controller driver is configured."
            )
        self.connect_driver(
            driver_name,
            self.preferred_transport_name,
            self.preferred_address,
        )

    def _resolve_driver_class(self, driver_name: str) -> type[TemperatureController]:
        """Resolve a temperature-controller driver class by name.

        Args:
            driver_name (str):
                Registered driver name.

        Returns:
            (type[TemperatureController]):
                Resolved driver class.

        Raises:
            ValueError:
                If no driver is registered with the requested name.
        """
        from stoner_measurement.instruments.temperature_controller import (
            TemperatureController,
        )

        manager = InstrumentDriverManager()
        manager.discover()
        driver_cls = manager.get(driver_name)
        if driver_cls is None:
            raise ValueError(f"Unknown temperature driver: {driver_name!r}")
        if not issubclass(driver_cls, TemperatureController):
            raise ValueError(
                f"Driver {driver_name!r} is not a temperature-controller driver"
            )
        return driver_cls

    def _build_transport(self, transport_name: str, address: str) -> BaseTransport:
        """Instantiate a transport from a transport type and address string.

        Args:
            transport_name (str):
                Transport type name.
            address (str):
                Transport address string.

        Returns:
            (BaseTransport):
                Instantiated transport object.

        Raises:
            ValueError:
                If the transport name is unsupported.
        """
        kind = transport_name.strip().lower()
        if kind == "serial":
            port, baud = self._parse_serial_address(address)
            return SerialTransport(port=port, baud_rate=baud)
        if kind == "gpib":
            resource = address.strip() or "GPIB0::2::INSTR"
            return GpibTransport.from_resource_string(resource)
        if kind == "ethernet":
            host, port = self._parse_ethernet_address(address)
            return EthernetTransport(host=host, port=port)
        if kind in {"null", "null (test)"}:
            return NullTransport()
        raise ValueError(f"Unsupported transport type: {transport_name!r}")

    def _build_protocol(self, driver_name: str) -> BaseProtocol:
        """Instantiate the default protocol for a driver name.

        Args:
            driver_name (str):
                Registered driver name.

        Returns:
            (BaseProtocol):
                Protocol instance selected for the driver family.
        """
        name = driver_name.lower()
        if "mercury" in name:
            return MercuryProtocol()
        if "oxford" in name or "itc" in name or "mercury" in name:
            return OxfordProtocol()
        return LakeshoreProtocol()

    def _parse_serial_address(self, address: str) -> tuple[str, int]:
        """Parse serial address strings in ``port=<device>;baud=<rate>`` format.

        Args:
            address (str):
                Serial address string (for example
                ``"port=/dev/ttyUSB0;baud=9600"``).

        Returns:
            (tuple[str, int]):
                Parsed ``(port, baud_rate)`` tuple.

        Raises:
            ValueError:
                If a baud value is supplied but cannot be parsed as an integer.
        """
        return parse_serial_address(address)

    def _parse_ethernet_address(self, address: str) -> tuple[str, int]:
        """Parse Ethernet address strings in ``<host>:<port>`` format.

        Args:
            address (str):
                Ethernet address string (for example ``"localhost:5025"``).

        Returns:
            (tuple[str, int]):
                Parsed ``(host, port)`` tuple.

        Raises:
            ValueError:
                If a port is supplied but is not a valid integer.
        """
        return parse_ethernet_address(address)

    @controller_setting
    def disconnect_instrument(self) -> None:
        """Stop polling and release the driver reference."""
        self._timer.stop()
        with self._engine_lock:
            if self._driver is not None:
                self._disconnect_driver(self._driver, log_context="on disconnect")
            self._driver = None
            self._connected_driver_name = None
            self._connected_transport_name = None
            self._connected_address = None
            self._history.clear()
            self._at_setpoint_since.clear()
            self._unstable_since.clear()
            self._stable.clear()
            self._target_setpoints.clear()
            self._set_status(EngineStatus.DISCONNECTED)
            self._invalidate_state()
        self.publisher.connection_changed.emit()
        logger.info("TemperatureControllerEngine: disconnected.")

    @property
    def connected_driver(self) -> TemperatureController | None:
        """Return the currently connected driver instance.

        Returns:
            (TemperatureController | None):
                Connected driver instance, or ``None`` when disconnected.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = TemperatureControllerEngine()
            >>> engine.connected_driver is None
            True
            >>> engine.shutdown()
        """
        return self._driver

    @property
    def connected_driver_name(self) -> str | None:
        """Return the connected driver name when known."""
        return self._connected_driver_name

    @property
    def connected_transport_name(self) -> str | None:
        """Return the active transport type when known."""
        return self._connected_transport_name

    @property
    def connected_address(self) -> str | None:
        """Return the active connection address when known."""
        return self._connected_address

    @property
    def preferred_driver_name(self) -> str:
        """Return the preferred driver name from configuration."""
        return self._preferred_driver_name

    @preferred_driver_name.setter
    @controller_setting
    def preferred_driver_name(self, value: str) -> None:
        self._preferred_driver_name = value

    @property
    def preferred_transport_name(self) -> str:
        """Return the preferred transport name from configuration."""
        return self._preferred_transport_name

    @preferred_transport_name.setter
    @controller_setting
    def preferred_transport_name(self, value: str) -> None:
        self._preferred_transport_name = value

    @property
    def preferred_address(self) -> str:
        """Return the preferred connection address from configuration."""
        return self._preferred_address

    @preferred_address.setter
    @controller_setting
    def preferred_address(self, value: str) -> None:
        self._preferred_address = value

    def configuration_dict(self) -> dict:
        """Return the current engine configuration as a serialisable mapping."""
        return {
            "poll_interval_ms": self._timer.interval(),
            "itc503_calibration": deepcopy(self._itc503_calibration),
            "polling_rate_hz": self._polling_rate_hz,
            "connection": {
                "driver": self._preferred_driver_name,
                "transport": self._preferred_transport_name,
                "address": self._preferred_address,
            },
            "stability": {
                "unstable_holdoff_s": self._stability_config.unstable_holdoff_s,
                "bands": [
                    {
                        "max_temperature_k": band.max_temperature_k,
                        "tolerance_channel": band.tolerance_channel,
                        "tolerance_k": band.tolerance_k,
                        "rate_channel": band.rate_channel,
                        "min_rate": band.min_rate,
                        "window_s": band.window_s,
                    }
                    for band in self._stability_config.bands
                ],
            },
        }

    def save_configuration(self):
        """Persist the current engine configuration to the machine config file."""
        return save_temperature_controller_config(self.configuration_dict())

    def get_itc503_temperature_scales(self) -> dict:
        """Return this controller's active software calibration snapshots.

        Returns:
            (dict): Per-channel table snapshots, with ``None`` disabling conversion.

        Raises:
            RuntimeError: If this session has no connected ITC503.
        """
        with self._engine_lock:
            if self._driver is None or self._driver.get_capabilities().input_settings_model != "itc503":
                raise RuntimeError("No ITC503 is connected to this controller slot.")
            return self._driver.temperature_scales()

    def set_itc503_temperature_scales(self, scales: dict) -> None:
        """Apply all sensor scales and persist both controllers' YAML settings.

        Args:
            scales (dict): Per-channel table snapshots or explicit ``None`` entries.

        Raises:
            RuntimeError: If no ITC503 is connected.
            ValueError: If any scale is invalid.
            OSError: If settings cannot be saved; active scales are restored.
        """
        service = getattr(self, "_service", self)
        with service._engine_lock, self._engine_lock:
            self._invalidate_safe_state()
            previous = self.get_itc503_temperature_scales()
            previous_config = self._itc503_calibration
            self._driver.configure_temperature_scales(scales)
            self._itc503_calibration = self._driver.temperature_scales()
            try:
                service.save_configuration()
            except Exception:
                self._driver.configure_temperature_scales(previous)
                self._itc503_calibration = previous_config
                raise
            self._target_setpoints.clear()
            self._invalidate_state()

    @controller_action
    def estimate_transition_seconds(self, target: float, *, loop: int = 1) -> float | None:
        """Estimate seconds from the latest control sensor reading to a target in kelvin.

        Use the active ramp rate on this loop and any rates loaded at zone
        boundaries. Return zero for a disabled ramp and ``None`` when the
        reading or ramp settings are unavailable. Thermal settling is outside
        this estimate.
        """
        driver = self._driver
        if driver is None:
            return None
        state = self._latest_state
        mode = state.loop_modes.get(loop)
        reading = state.readings.get(state.input_channels.get(loop, ""))
        if mode not in (ControlMode.CLOSED_LOOP, ControlMode.ZONE) or reading is None:
            return None
        if reading.status is not SensorStatus.OK or reading.units != "K":
            return None
        current = reading.value
        if not (math.isfinite(current) and math.isfinite(target)):
            return None
        caps = driver.get_capabilities()
        if current == target or not caps.has_ramp:
            return 0.0
        enabled = self._safe_read_loop(driver.get_ramp_enabled, loop, "ramp enabled", None)
        if not enabled:
            return None if enabled is None else 0.0
        rate = self._safe_read_loop(driver.get_ramp_rate, loop, "ramp rate", None)
        if rate is None or not math.isfinite(rate) or rate <= 0.0:
            return None
        if mode is ControlMode.ZONE and caps.has_zone_ramp_rate:
            return _estimate_zone_transition_seconds(current, target, rate, self.get_zone_table(loop) or [])
        return estimate_travel_seconds(current, target, rate / 60.0)

    @controller_setting
    def set_setpoint(self, loop: int, value: float) -> None:
        """Set the temperature setpoint for *loop*.

        Args:
            loop (int):
                Control loop number (1-based).
            value (float):
                Desired setpoint in Kelvin.
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            if loop not in self._driver.get_capabilities().loop_numbers:
                raise ValueError(f"Unavailable temperature loop {loop!r}.")
            try:
                self._driver.set_setpoint(loop, value)
                self._mark_setpoint_pending(loop, value)
            except Exception:
                logger.exception("Failed to set setpoint for loop %d", loop)
                raise

    def _safe_state_owner(self) -> ControllerSafeState:
        """Publish secondary-session changes through the shared temperature engine."""
        return getattr(self, "_service", None) or self

    def _make_session_safe(self, slot: str) -> list[Exception]:
        """Attempt the supported shutdown operations on one connected session."""
        failures = []
        with self._engine_lock:
            if self._driver is None:
                return failures
            caps = self._driver.get_capabilities()
            actions: list[tuple[Callable[..., None], tuple]] = []
            for loop in caps.loop_numbers:
                # On the ITC503, selecting OFF switches to manual before
                # zeroing the heater. An earlier output write can be rejected.
                if caps.has_manual_heater_output and caps.has_heater_range:
                    actions.append((self.set_manual_heater_output, (loop, 0.0)))
                if caps.has_heater_range and (caps.heater_range_loops is None or loop in caps.heater_range_loops):
                    actions.append((self.set_heater_range, (loop, 0)))
            if caps.has_gas_auto_mode:
                actions.append((self.set_gas_auto, (False,)))
            if caps.has_cryogen_control:
                actions.append((self.set_needle_valve, (0.0,)))
            actions.extend((self.set_loop_mode, (loop, ControlMode.OFF)) for loop in caps.loop_numbers)
            for action, args in actions:
                try:
                    action(*args)
                except Exception as error:
                    error.add_note(f"Temperature controller: {slot}; operation: {action.__name__}")
                    failures.append(error)
        return failures

    @controller_setting
    def set_heater_range(self, loop: int, range_: int) -> None:
        """Set the heater range index for *loop*.

        Args:
            loop (int):
                Control loop number (1-based).
            range_ (int):
                Heater range index (instrument-specific; ``0`` = heater off).
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            if loop not in self._driver.get_capabilities().loop_numbers:
                raise ValueError(f"Unavailable temperature loop {loop!r}.")
            try:
                self._driver.set_heater_range(loop, range_)
            except Exception:
                logger.exception("Failed to set heater range for loop %d", loop)
                raise

    @controller_setting
    def set_pid(self, loop: int, p: float, i: float, d: float) -> None:
        """Set the PID parameters for *loop*.

        Args:
            loop (int):
                Control loop number (1-based).
            p (float):
                Proportional gain.
            i (float):
                Integral gain.
            d (float):
                Derivative gain.
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            if loop not in self._driver.get_capabilities().loop_numbers:
                raise ValueError(f"Unavailable temperature loop {loop!r}.")
            try:
                self._driver.set_pid(loop, p, i, d)
            except Exception:
                logger.exception("Failed to set PID for loop %d", loop)
                raise

    @controller_setting
    def set_ramp(self, loop: int, rate: float, enabled: bool) -> None:
        """Configure setpoint ramping for *loop*.

        Args:
            loop (int):
                Control loop number (1-based).
            rate (float):
                Ramp rate in Kelvin per minute.
            enabled (bool):
                ``True`` to activate the ramp function.
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            if loop not in self._driver.get_capabilities().loop_numbers:
                raise ValueError(f"Unavailable temperature loop {loop!r}.")
            try:
                self._driver.set_ramp_rate(loop, rate)
                self._driver.set_ramp_enabled(loop, enabled)
            except Exception:
                logger.exception("Failed to set ramp for loop %d", loop)
                raise

    @controller_setting
    def set_loop_mode(self, loop: int, mode) -> None:
        """Set the control mode for *loop*.

        Args:
            loop (int):
                Control loop number (1-based).
            mode (ControlMode):
                Desired control mode.
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            if loop not in self._driver.get_capabilities().loop_numbers:
                raise ValueError(f"Unavailable temperature loop {loop!r}.")
            try:
                self._driver.set_loop_mode(loop, mode)
            except Exception:
                logger.exception("Failed to set loop mode for loop %d", loop)
                raise

    def get_needle_valve(self) -> float | None:
        """Return the current cryogen gas-flow (needle valve) position.

        Only available when the driver advertises ``has_cryogen_control``.
        Returns ``None`` when no instrument is connected or when the driver
        does not support cryogen control.

        Returns:
            (float | None):
                Valve opening as a percentage (0–100 %), or ``None`` if
                unavailable.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
            >>> engine = TemperatureControllerEngine.instance()
            >>> engine.get_needle_valve() is None  # no driver connected
            True
            >>> engine.shutdown()
        """
        with self._engine_lock:
            if self._driver is None:
                return None
            try:
                caps = self._driver.get_capabilities()
                if caps.has_cryogen_control:
                    return self._driver.get_gas_flow()
            except Exception:
                logger.exception("Failed to read needle valve position")
            return None

    @controller_setting
    def set_needle_valve(self, position: float) -> None:
        """Set the cryogen gas-flow (needle valve) position.

        Only available when the driver advertises ``has_cryogen_control``.
        Silently ignored otherwise.

        Args:
            position (float):
                Desired valve opening as a percentage (0–100 %).
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            try:
                caps = self._driver.get_capabilities()
                if caps.has_cryogen_control:
                    self._driver.set_gas_flow(position)
            except Exception:
                logger.exception("Failed to set needle valve position")
                raise

    @controller_setting
    def set_gas_auto(self, auto: bool) -> None:
        """Enable or disable automatic gas-flow control on the connected instrument.

        Only available when the driver advertises ``has_gas_auto_mode``.
        Silently ignored otherwise.

        Args:
            auto (bool):
                ``True`` to engage automatic gas-flow control; ``False`` for
                manual.
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            try:
                caps = self._driver.get_capabilities()
                if caps.has_gas_auto_mode:
                    self._driver.set_gas_auto(auto)
            except Exception:
                logger.exception("Failed to set gas auto mode")
                raise

    def _validate_loop_input(self, loop, channel):
        """Validate native channel assignment before changing any loop settings."""
        if self._driver is None:
            raise RuntimeError("No temperature controller is connected.")
        method = getattr(self._driver, "get_loop_input_channels", None)
        allowed = method(loop) if method else self._driver.get_capabilities().input_channels
        if channel not in allowed:
            raise ValueError(f"Channel {channel!r} is not available to loop {loop}.")

    @controller_setting
    def set_input_channel(self, loop: int, channel: str) -> None:
        """Assign a sensor channel as the input for control *loop*.

        Args:
            loop (int):
                Control loop number (1-based).
            channel (str):
                Sensor channel identifier to assign.
        """
        self._validate_loop_input(loop, channel)
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            try:
                self._driver.set_input_channel(loop, channel)
            except Exception:
                logger.exception("Failed to set input channel for loop %d", loop)
                raise

    @controller_setting
    def set_all_loop_settings(  # pylint: disable=too-many-arguments
        self,
        loop: int,
        *,
        setpoint: float,
        mode,
        input_channel: str,
        ramp_enabled: bool,
        ramp_rate: float,
        pid_p: float,
        pid_i: float,
        pid_d: float,
        heater_range: int,
    ) -> None:
        """Apply all control-loop settings in a single call.

        Assigns the input and configures ramping before writing the target.
        Applies supported PID gains and heater range, then sets the loop mode.

        Args:
            loop (int):
                Control loop number (1-based).

        Keyword Parameters:
            setpoint (float):
                Target setpoint in Kelvin.
            mode (ControlMode):
                Desired control mode.
            input_channel (str):
                Sensor channel to assign as the loop input.
            ramp_enabled (bool):
                ``True`` to activate setpoint ramping.
            ramp_rate (float):
                Ramp rate in Kelvin per minute.
            pid_p (float):
                Proportional gain.
            pid_i (float):
                Integral gain.
            pid_d (float):
                Derivative gain.
            heater_range (int):
                Heater range index.
        """
        self._validate_loop_input(loop, input_channel)
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            try:
                self._driver.set_input_channel(loop, input_channel)
            except Exception:
                logger.exception("Failed to set input channel for loop %d", loop)
                raise
            caps = self._driver.get_capabilities()
            self._set_supported_ramp(loop, ramp_rate, ramp_enabled, caps.has_ramp)
            if not caps.setpoint_after_configuration:
                self._apply_loop_setpoint(loop, setpoint)
            try:
                if caps.has_pid and mode is not ControlMode.ZONE:
                    self._driver.set_pid(loop, pid_p, pid_i, pid_d)
            except Exception:
                logger.exception("Failed to set PID for loop %d", loop)
                raise
            try:
                if caps.has_heater_range and (caps.heater_range_loops is None or loop in caps.heater_range_loops):
                    self._driver.set_heater_range(loop, heater_range)
            except Exception:
                logger.exception("Failed to set heater range for loop %d", loop)
                raise
            if caps.setpoint_after_configuration:
                self._apply_loop_setpoint(loop, setpoint)
            try:
                self._driver.set_loop_mode(loop, mode)
            except Exception:
                logger.exception("Failed to set loop mode for loop %d", loop)
                raise

    def _apply_loop_setpoint(self, loop: int, setpoint: float) -> None:
        """Write and track an Apply target after the required configuration steps."""
        assert self._driver is not None
        try:
            self._driver.set_setpoint(loop, setpoint)
            self._mark_setpoint_pending(loop, setpoint)
        except Exception:
            logger.exception("Failed to set setpoint for loop %d", loop)
            raise

    def _set_supported_ramp(
        self, loop: int, ramp_rate: float, ramp_enabled: bool, supported: bool
    ) -> None:
        """Apply ramp settings when the connected driver supports them."""
        if not supported:
            return
        assert self._driver is not None
        try:
            self._driver.set_ramp_rate(loop, ramp_rate)
            self._driver.set_ramp_enabled(loop, ramp_enabled)
        except Exception:
            logger.exception("Failed to set ramp for loop %d", loop)
            raise

    @controller_setting
    def set_manual_heater_output(self, loop: int, output: float) -> None:
        """Set the manual heater output for open-loop control of *loop*.

        Delegates to
        :meth:`~stoner_measurement.instruments.temperature_controller.TemperatureController.set_manual_heater_output`.
        A :class:`NotImplementedError` from the driver is caught and logged as a
        warning (driver does not support manual heater output control).  Any other
        exception is logged as an error.

        Args:
            loop (int):
                Control loop number (1-based).
            output (float):
                Desired heater output as a percentage (0–100 %).

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
            >>> engine = TemperatureControllerEngine.instance()
            >>> engine.set_manual_heater_output(1, 25.0)  # doctest: +SKIP
            >>> engine.shutdown()
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            if loop not in self._driver.get_capabilities().loop_numbers:
                raise ValueError(f"Unavailable temperature loop {loop!r}.")
            try:
                self._driver.set_manual_heater_output(loop, output)
            except NotImplementedError:
                logger.warning("Driver does not support setting manual heater output for loop %d", loop)
            except Exception:
                logger.exception("Failed to set manual heater output for loop %d", loop)
                raise

    def get_zone_table(self, loop: int) -> list[ZoneEntry] | None:
        """Query the hardware for the complete zone table of control *loop*.

        Returns ``None`` when no instrument is connected.  If the driver's
        :meth:`~stoner_measurement.instruments.temperature_controller.TemperatureController.get_num_zones`
        raises or returns ``0``, an empty list is returned.  Individual zone
        reads that raise are logged and the entry is skipped.
        Reading stops when a driver returns ``None`` for an unused row.

        Args:
            loop (int):
                Control loop number (1-based).

        Returns:
            (list[ZoneEntry] | None):
                Ordered list of zone-table entries (index 0 = zone 1), or
                ``None`` if disconnected.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
            >>> engine = TemperatureControllerEngine.instance()
            >>> engine.get_zone_table(1) is None  # no driver connected
            True
            >>> engine.shutdown()
        """
        with self._engine_lock:
            if self._driver is None:
                return None
            try:
                num = self._driver.get_num_zones(loop)
            except Exception:
                logger.exception("Failed to read number of zones for loop %d", loop)
                return []
            if not num:
                return []
            entries = []
            for i in range(1, num + 1):
                try:
                    entry = self._driver.get_zone(loop, i)
                    if entry is None:
                        break
                    entries.append(entry)
                except Exception:
                    logger.exception("Failed to read zone %d for loop %d", i, loop)
            return entries

    @controller_setting
    def set_zone_table(self, loop: int, entries: list[ZoneEntry]) -> None:
        """Write a complete zone table for control *loop*.

        Iterates over *entries* (first entry → zone index 1) and calls
        :meth:`~stoner_measurement.instruments.temperature_controller.TemperatureController.set_zone`
        for each one.  Write failures are logged and propagated. A disconnected instrument
        raises RuntimeError before any writes.

        Args:
            loop (int):
                Control loop number (1-based).
            entries (list[ZoneEntry]):
                Ordered list of zone-table entries to write.  Index 0 is
                written as zone 1, index 1 as zone 2, etc.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
            >>> engine = TemperatureControllerEngine.instance()
            >>> engine.set_zone_table(1, [])  # doctest: +SKIP
            >>> engine.shutdown()
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            if loop not in self._driver.get_capabilities().loop_numbers:
                raise ValueError(f"Unavailable temperature loop {loop!r}.")
            for i, entry in enumerate(entries, start=1):
                try:
                    self._driver.set_zone(loop, i, entry)
                except Exception:
                    logger.exception("Failed to write zone %d for loop %d", i, loop)
                    raise

    def get_input_channel_settings(self, channel: str) -> InputChannelSettings | None:
        """Query the hardware for the input configuration of sensor *channel*.

        Returns ``None`` when no instrument is connected.  Any exception from
        the driver is logged and ``None`` is returned.

        Args:
            channel (str):
                Sensor channel identifier.

        Returns:
            (InputChannelSettings | None):
                Current input configuration for *channel*, or ``None`` if
                disconnected or if the driver raised an error.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
            >>> engine = TemperatureControllerEngine.instance()
            >>> engine.get_input_channel_settings("A") is None  # no driver connected
            True
            >>> engine.shutdown()
        """
        with self._engine_lock:
            if self._driver is None:
                return None
            try:
                return self._driver.get_input_channel_settings(channel)
            except Exception:
                logger.exception("Failed to read input channel settings for channel %s", channel)
                return None

    @controller_setting
    def set_input_channel_settings(self, channel: str, settings: InputChannelSettings) -> None:
        """Apply input configuration settings to sensor *channel*.

        Delegates to the driver; any exception is logged.  Silently returns
        if no instrument is connected.

        Args:
            channel (str):
                Sensor channel identifier.
            settings (InputChannelSettings):
                Configuration to apply.  ``None`` fields are preserved from
                current hardware state.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
            >>> from stoner_measurement.instruments.temperature_controller import InputChannelSettings
            >>> engine = TemperatureControllerEngine.instance()
            >>> settings = InputChannelSettings()  # doctest: +SKIP
            >>> engine.set_input_channel_settings("A", settings)  # no-op when no driver  # doctest: +SKIP
            >>> engine.shutdown()
        """
        with self._engine_lock:
            if self._driver is None:
                raise RuntimeError("No temperature controller is connected.")
            try:
                self._driver.set_input_channel_settings(channel, settings)
            except Exception:
                logger.exception("Failed to set input channel settings for channel %s", channel)
                raise

    def get_calibration_curve_names(self) -> dict[int, str]:
        """Return calibration-curve names reported by the connected driver.

        Returns an empty mapping when no instrument is connected or when the
        driver fails to provide curve metadata.

        Returns:
            (dict[int, str]):
                Mapping from curve number to curve name.
        """
        with self._engine_lock:
            if self._driver is None:
                return {}
            try:
                return self._driver.get_calibration_curve_names()
            except Exception:
                logger.exception("Failed to read calibration curve names")
                return {}

    def _safe_read_loop(self, func, loop: int, description: str, default):
        """Invoke *func(loop)*, returning *default* and logging on any error.

        Args:
            func:
                Callable that accepts a single loop-number argument.
            loop (int):
                Control loop number forwarded to *func*.
            description (str):
                Human-readable name of the setting (used in the log message).
            default:
                Value returned when *func* raises any exception.

        Returns:
            The value returned by *func*, or *default* on failure.
        """
        try:
            return func(loop)
        except Exception:
            logger.exception("Failed to read %s for loop %d", description, loop)
            return default

    def get_loop_settings(self, loop: int) -> LoopSettings | None:
        """Query the hardware for all configurable settings of control *loop*.

        Returns ``None`` when disconnected or when the Kelvin setpoint cannot
        be read. Other setting reads that fail use defaults.

        Args:
            loop (int):
                Control loop number (1-based).

        Returns:
            (LoopSettings | None):
                Current hardware settings for *loop*, or ``None`` if
                disconnected or the setpoint is unavailable.
        """
        with self._engine_lock:
            if self._driver is None:
                return None
            try:
                setpoint = self._driver.get_setpoint(loop)
            except Exception as exc:
                logger.warning("TemperatureControllerEngine: loop %d settings unavailable: %s", loop, exc)
                return None
            mode = self._safe_read_loop(
                self._driver.get_loop_mode, loop, "loop mode", ControlMode.CLOSED_LOOP
            )
            input_channel = self._safe_read_loop(
                self._driver.get_input_channel, loop, "input channel", ""
            )
            caps = self._driver.get_capabilities()
            ramp_enabled = False
            ramp_rate = 0.0
            if caps.has_ramp:
                ramp_enabled = self._safe_read_loop(
                    self._driver.get_ramp_enabled, loop, "ramp enabled", False
                )
                ramp_rate = self._safe_read_loop(self._driver.get_ramp_rate, loop, "ramp rate", 0.0)

            try:
                pid = self._driver.get_pid(loop)
                pid_p, pid_i, pid_d = pid.p, pid.i, pid.d
            except Exception:
                logger.exception("Failed to read PID for loop %d", loop)
                pid_p = pid_i = pid_d = 0.0

            try:
                heater_range: int | None = self._driver.get_heater_range(loop)
            except Exception:
                heater_range = None

            manual_output: float | None = None
            if mode == ControlMode.OPEN_LOOP:
                # In open-loop mode the heater output is under direct manual
                # control, so the current heater output percentage *is* the
                # manual output setting.
                manual_output = self._safe_read_loop(
                    self._driver.get_heater_output, loop, "heater output", None
                )

            return LoopSettings(
                setpoint=setpoint,
                mode=mode,
                input_channel=input_channel,
                ramp_enabled=ramp_enabled,
                ramp_rate=ramp_rate,
                pid_p=pid_p,
                pid_i=pid_i,
                pid_d=pid_d,
                heater_range=heater_range,
                manual_output=manual_output,
            )

    def set_stability_config(self, config: StabilityConfig) -> None:
        """Replace the stability-evaluation configuration.

        Args:
            config (StabilityConfig):
                New stability configuration to apply immediately.
        """
        service = getattr(self, "_service", None)
        if service is not None:
            service.set_stability_config(config)
            return
        self._apply_stability_config(config)

    @controller_setting
    def _apply_stability_config(self, config: StabilityConfig) -> None:
        """Update the stability table and clear derived loop tracking."""
        self._stability_config = config
        # Reset stability tracking so the new parameters take effect cleanly.
        self._at_setpoint_since.clear()
        self._unstable_since.clear()
        self._stable.clear()
        self._stability_value_history.clear()
        self._stability_diagnostics.clear()
        self._stability_sources.clear()
        self._latest_state = replace(
            self._latest_state,
            stable={loop: False for loop in self._latest_state.stable},
            at_setpoint={loop: False for loop in self._latest_state.at_setpoint},
            stability_diagnostics={},
        )

    @property
    def stability_config(self) -> StabilityConfig:
        """Return the active stability-evaluation configuration."""
        return self._stability_config

    @controller_setting
    def set_poll_interval(self, ms: int) -> None:
        """Set the polling interval.

        Args:
            ms (int):
                Polling interval in milliseconds (minimum 100 ms).
        """
        ms = max(100, ms)
        self._polling_rate_hz = min(10.0, 1000.0 / ms)
        self._timer.setInterval(ms)

    @property
    def polling_rate_hz(self) -> float:
        """Polling rate in hertz; zero means automatic polling is disabled."""
        return self._polling_rate_hz

    @controller_setting
    def set_polling_rate(self, rate_hz: float) -> None:
        """Set automatic polling from 0 to 10 Hz."""
        rate_hz = min(10.0, max(0.0, float(rate_hz)))
        self._polling_rate_hz = rate_hz
        if rate_hz == 0.0:
            self._timer.stop()
            if self._driver is not None:
                self._set_status(EngineStatus.CONNECTED)
            return
        self._timer.setInterval(round(1000.0 / rate_hz))
        if self._driver is not None and self._status is not EngineStatus.STOPPED:
            if self._polling_rate_hz > 0.0:
                if not self._managed and self._polling_rate_hz > 0:
                    self._timer.start()

    def read_controller_state(self, *, publish=True, evaluate_stability=True) -> TemperatureEngineState | None:
        """Read the current controller state immediately and publish it.

        Returns:
            (TemperatureEngineState | None):
                Freshly read engine state, or ``None`` when no controller is
                connected or the read fails.
        """
        service = getattr(self, "_service", None)
        if service is not None and publish:
            state = service.read_controller_state()
            return state.for_controller(self._controller_id) if state is not None else None
        with self._engine_lock:
            if self._driver is None:
                return None
            if self._latest_state_time is not None and self.state_cache_age_seconds > self._freshness_limit:
                self._invalidate_state()
            try:
                state = retry_controller_read(
                    self._driver, lambda: self._build_state(evaluate_stability=evaluate_stability)
                )
            except Exception as exc:
                logger.exception("TemperatureControllerEngine: read-state error (%s): %s", type(exc).__name__, exc)
                self._set_status(EngineStatus.ERROR)
                self._invalidate_state()
                return None

            self._set_status(EngineStatus.POLLING)
            self._latest_state = state
            self._latest_state_time = time.monotonic()
            if publish:
                for reading in state.readings.values():
                    self.publisher.channel_reading.emit(reading)
                self.publisher.state_updated.emit(state)
                self.publisher.poll_activity.emit()
        return state

    def _invalidate_state(self):
        """Discard cached measurements and continuity after a failed or closed session."""
        self._latest_state_time = None
        self._latest_state = TemperatureEngineState(engine_status=self._status)
        self._history.clear()
        self._at_setpoint_since.clear()
        self._unstable_since.clear()
        self._stable.clear()
        self._stability_value_history.clear()
        self._stability_diagnostics.clear()
        self._stability_sources.clear()

    def get_engine_state(self, *, _local=False) -> TemperatureEngineState:
        """Return a snapshot of the current engine state without polling."""
        service = getattr(self, "_service", None)
        if service is not None and not _local:
            return service.get_engine_state().for_controller(self._controller_id)
        state = replace(self._latest_state, engine_status=self._status)
        if self._latest_state_time is not None and self.state_cache_age_seconds > self._freshness_limit:
            return replace(state, stable={loop: False for loop in state.stable},
                           at_setpoint={loop: False for loop in state.at_setpoint})
        return state

    @property
    def _freshness_limit(self):
        return max(5.0, 2.0 / self._polling_rate_hz) if self._polling_rate_hz else 5.0

    @property
    def state_cache_age_seconds(self) -> float:
        """Age of the most recent successful hardware state read."""
        if self._latest_state_time is None:
            return float("inf")
        return max(0.0, time.monotonic() - self._latest_state_time)

    @pyqtSlot()
    def shutdown(self) -> None:
        """Stop polling, release the driver, and mark the engine as stopped.

        After calling this method the engine can no longer be used.  The
        singleton reference is also cleared so :meth:`instance` will create a
        fresh instance if called again.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
            >>> e = TemperatureControllerEngine()
            >>> e.shutdown()
            >>> e.status
            <EngineStatus.STOPPED: 'stopped'>
        """
        self.stop()
        release_controller(self)

    def stop(self) -> None:
        """Stop the controller while retaining the service identity."""
        if self._status is EngineStatus.STOPPED:
            return
        self._controller_poller.close()
        self._timer.stop()
        with self._engine_lock:
            if self._driver is not None:
                self._disconnect_driver(self._driver, log_context="on shutdown")
            self._driver = None
            self._connected_driver_name = None
            self._connected_transport_name = None
            self._connected_address = None
            self._target_setpoints.clear()
            self._set_status(EngineStatus.STOPPED)
            self._invalidate_state()
        self._controller_poller.join()
        logger.info("TemperatureControllerEngine: shut down.")

    def _disconnect_driver(self, driver: TemperatureController, *, log_context: str) -> None:
        """Disconnect *driver*, logging exceptions.

        Args:
            driver (TemperatureController):
                Driver instance to disconnect.

        Keyword Parameters:
            log_context (str):
                Context string included in disconnect failure logs.
        """
        try:
            disconnect = getattr(driver, "disconnect", None)
            if getattr(driver, "is_connected", False) and disconnect is not None:
                disconnect()
        except Exception:
            logger.exception("Error while disconnecting temperature controller %s", log_context)
            self._set_status(EngineStatus.ERROR)
            self._invalidate_state()
            raise

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------

    @pyqtSlot()
    def _poll(self) -> None:
        """Query the instrument, compute derived quantities, and publish results."""
        self._controller_poller.request(self.read_controller_state)

    def _build_state(self, *, evaluate_stability=True) -> TemperatureEngineState:
        """Query the driver and return a full :class:`TemperatureEngineState`.

        Returns:
            (TemperatureEngineState):
                Snapshot incorporating readings, setpoints, heater outputs,
                needle valve, derived rates, and stability flags.
        """
        driver = self._driver
        caps = driver.get_capabilities()
        now = datetime.now(tz=UTC)

        raw_readings = {channel: driver.get_temperature_reading(channel) for channel in caps.input_channels}
        setpoints, heater_outputs, heater_ranges, loop_modes, input_channels = self._collect_loop_data(
            driver, caps
        )
        needle_valve = self._read_needle_valve(driver, caps)
        gas_auto_mode = self._read_gas_auto(driver, caps)

        readings = self._record_readings(raw_readings, now)
        for loop in caps.loop_numbers:
            if loop not in setpoints:
                # Never evaluate stability against a stale or invented target.
                for tracking in (
                    self._target_setpoints, self._at_setpoint_since, self._unstable_since,
                    self._stable, self._stability_value_history, self._stability_diagnostics,
                    self._stability_sources,
                ):
                    tracking.pop(loop, None)
        for loop, setpoint in setpoints.items():
            # On the first read after connection there is no commanded value
            # in this engine session, so the reported setpoint is our best
            # available target.
            self._target_setpoints.setdefault(loop, setpoint)
        at_setpoint, stable, stability_rate_channels = {}, {}, {}
        if evaluate_stability:
            at_setpoint, stable = self._evaluate_stability(readings, setpoints, caps.loop_numbers, now)
            stability_rate_channels = self._select_stability_rate_channels(
                readings, self._target_setpoints, caps.loop_numbers
            )

        return TemperatureEngineState(
            readings=readings,
            setpoints=setpoints,
            heater_outputs=heater_outputs,
            heater_ranges=heater_ranges,
            needle_valve=needle_valve,
            gas_auto_mode=gas_auto_mode,
            loop_modes=loop_modes,
            input_channels=input_channels,
            at_setpoint=at_setpoint,
            stable=stable,
            stability_rate_channels=stability_rate_channels,
            stability_diagnostics=dict(self._stability_diagnostics),
            engine_status=EngineStatus.POLLING,
        )

    def _select_stability_rate_channels(
        self,
        readings: dict[str, TemperatureChannelReading],
        setpoints: dict[int, float],
        loop_numbers: tuple[int, ...],
    ) -> dict[int, str]:
        """Return the effective rate sensor selected by each loop's stability band."""
        selected: dict[int, str] = {}
        for loop in loop_numbers:
            setpoint = setpoints.get(loop)
            if setpoint is None:
                continue
            band = _select_stability_band(self._stability_config, setpoint)
            reading = _reading_for_channel(readings, band.rate_channel)
            if reading is not None:
                selected[loop] = _stability_channel_key(reading)
        return selected

    def _record_readings(
        self, raw_readings: dict[str, TemperatureReading], now: datetime
    ) -> dict[str, TemperatureChannelReading]:
        """Record the sensor readings from a completed acquisition."""
        readings: dict[str, TemperatureChannelReading] = {}
        for ch, raw in raw_readings.items():
            history = self._history.setdefault(ch, deque(maxlen=_HISTORY_SIZE))
            valid = raw.status is SensorStatus.OK and math.isfinite(raw.value)
            # Keep the window bounded by polls, including those with no usable sample.
            history.append((now, raw.value if valid else math.nan))
            rate = _compute_rate(history)
            readings[ch] = TemperatureChannelReading(
                channel=ch,
                controller_id=getattr(self, "_controller_id", "primary"),
                value=raw.value,
                timestamp=now,
                status=raw.status,
                units=raw.units,
                rate_of_change=rate,
            )
        return readings

    def _collect_loop_data(self, driver, caps):
        """Query all control-loop data from the driver.

        Returns:
            (tuple):
                ``(setpoints, heater_outputs, heater_ranges, loop_modes, input_channels)``
                dicts keyed by loop number.
        """
        setpoints: dict[int, float] = {}
        heater_outputs: dict[int, float] = {}
        heater_ranges: dict[int, int] = {}
        loop_modes: dict[int, object] = {}
        input_channels: dict[int, str] = {}
        for lp in caps.loop_numbers:
            for values, read in (
                (loop_modes, driver.get_loop_mode),
                (setpoints, driver.get_setpoint),
                (heater_outputs, driver.get_heater_output),
                (input_channels, driver.get_input_channel),
                (heater_ranges, driver.get_heater_range),
            ):
                try:
                    values[lp] = read(lp)
                except NotImplementedError:
                    # Optional loop telemetry must not discard sensor readings.
                    # Retry next poll: front-panel configuration can change.
                    pass
                except (ConnectionError, ValueError, AttributeError):
                    if values is not input_channels and values is not heater_ranges:
                        raise
                    logger.exception("Failed to read %s for loop %d during poll", read.__name__, lp)
                if loop_modes.get(lp) is ControlMode.OFF:
                    break
        return setpoints, heater_outputs, heater_ranges, loop_modes, input_channels

    def _read_needle_valve(self, driver, caps) -> float | None:
        """Return the current needle-valve position, or ``None`` if unavailable."""
        if caps.has_cryogen_control:
            return driver.get_gas_flow()
        return None

    def _read_gas_auto(self, driver, caps) -> bool | None:
        """Return the current gas-auto-mode state, or ``None`` if unavailable."""
        if not caps.has_gas_auto_mode:
            return None
        try:
            return driver.get_gas_auto()
        except (ConnectionError, ValueError, AttributeError):
            logger.exception("Failed to read gas auto mode during poll")
            return None

    def _evaluate_stability(
        self,
        readings: dict[str, TemperatureChannelReading],
        setpoints: dict[int, float],
        loop_numbers: tuple[int, ...],
        now: datetime,
    ) -> tuple[dict[int, bool], dict[int, bool]]:
        """Evaluate at-setpoint and stable flags for all loops.

        Args:
            readings (dict[str, TemperatureChannelReading]):
                Current channel readings.
            setpoints (dict[int, float]):
                Controller-reported setpoints, keyed by loop number.  These
                initialise targets on the first read but do not replace a
                target previously sent by the engine.
            loop_numbers (tuple[int, ...]):
                Ordered loop numbers to evaluate.
            now (datetime):
                Current UTC timestamp.

        Returns:
            (tuple[dict[int, bool], dict[int, bool]]):
                ``(at_setpoint, stable)`` mappings keyed by loop number.
        """
        at_setpoint: dict[int, bool] = {}
        stable: dict[int, bool] = {}

        for lp in loop_numbers:
            if lp not in setpoints:
                at_setpoint[lp] = stable[lp] = False
                continue
            reported_setpoint = setpoints[lp]
            target_setpoint = self._target_setpoints.setdefault(lp, reported_setpoint)
            cfg = _select_stability_band(self._stability_config, target_setpoint)
            tolerance_reading = _reading_for_channel(readings, cfg.tolerance_channel)
            rate_reading = _reading_for_channel(readings, cfg.rate_channel)
            sources = (id(cfg), _stability_channel_key(tolerance_reading), _stability_channel_key(rate_reading))
            if self._stability_sources.get(lp) != sources:
                self._at_setpoint_since.pop(lp, None)
                self._unstable_since.pop(lp, None)
                self._stable[lp] = False
                self._stability_value_history.pop(lp, None)
                self._stability_sources[lp] = sources
            valid = all(
                reading is not None and reading.status is SensorStatus.OK
                and math.isfinite(reading.value) and math.isfinite(reading.rate_of_change)
                for reading in (tolerance_reading, rate_reading)
            )
            if not valid:
                self._at_setpoint_since[lp] = None
                self._stable[lp] = False
                self._stability_value_history.pop(lp, None)
                self._stability_diagnostics.pop(lp, None)
                at_setpoint[lp] = stable[lp] = False
                continue
            pv = tolerance_reading.value
            rate = rate_reading.rate_of_change if rate_reading is not None else 0.0
            difference = pv - target_setpoint

            diagnostic_history = self._stability_value_history.setdefault(lp, deque())
            diagnostic_history.append((now, difference, rate))
            while diagnostic_history and (
                now - diagnostic_history[0][0]
            ).total_seconds() > cfg.window_s:
                diagnostic_history.popleft()
            differences = [sample[1] for sample in diagnostic_history]
            rates = [sample[2] for sample in diagnostic_history]
            self._stability_diagnostics[lp] = StabilityDiagnostics(
                tolerance_channel=_stability_channel_key(tolerance_reading),
                rate_channel=_stability_channel_key(rate_reading),
                tolerance_k=cfg.tolerance_k,
                rate_limit_k_per_min=cfg.min_rate,
                window_s=cfg.window_s,
                current_difference_k=difference,
                min_difference_k=min(differences),
                max_difference_k=max(differences),
                current_rate_k_per_min=rate,
                min_rate_k_per_min=min(rates),
                max_rate_k_per_min=max(rates),
            )

            currently_at = abs(difference) < cfg.tolerance_k
            at_setpoint[lp] = currently_at

            if currently_at:
                if self._at_setpoint_since.get(lp) is None:
                    self._at_setpoint_since[lp] = now
                elapsed = (now - self._at_setpoint_since[lp]).total_seconds()
                rate_ok = abs(rate) < cfg.min_rate
                if elapsed >= cfg.window_s and rate_ok:
                    self._unstable_since[lp] = None
                    self._stable[lp] = True
                else:
                    # Not yet stable — apply hysteresis before clearing flag.
                    self._try_clear_stable(lp, now, cfg)
            else:
                self._at_setpoint_since[lp] = None
                self._try_clear_stable(lp, now, cfg)

            stable[lp] = self._stable.get(lp, False)

        return at_setpoint, stable

    def _try_clear_stable(self, loop: int, now: datetime, cfg: StabilityBand) -> None:
        """Clear the stable flag for *loop* after the holdoff period has elapsed.

        Args:
            loop (int):
                Loop number to evaluate.
            now (datetime):
                Current UTC timestamp.
            cfg (StabilityBand):
                Active stability configuration.
        """
        if not self._stable.get(loop, False):
            return
        if self._unstable_since.get(loop) is None:
            self._unstable_since[loop] = now
        holdoff_elapsed = (
            now - self._unstable_since[loop]
        ).total_seconds() >= self._stability_config.unstable_holdoff_s
        if holdoff_elapsed:
            self._stable[loop] = False

    def _mark_setpoint_pending(self, loop: int, target_setpoint: float) -> None:
        """Invalidate cached loop stability after commanding a new setpoint."""
        self._target_setpoints[loop] = float(target_setpoint)
        self._at_setpoint_since[loop] = None
        self._unstable_since[loop] = None
        self._stable[loop] = False
        at_setpoint = dict(self._latest_state.at_setpoint)
        stable = dict(self._latest_state.stable)
        at_setpoint[loop] = False
        stable[loop] = False
        self._latest_state = replace(
            self._latest_state,
            at_setpoint=at_setpoint,
            stable=stable,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _set_status(self, status: EngineStatus) -> None:
        """Update the engine status and emit the change signal if it changed.

        Args:
            status (EngineStatus):
                New status to apply.
        """
        if status != self._status:
            if status in {EngineStatus.ERROR, EngineStatus.DISCONNECTED, EngineStatus.STOPPED}:
                self._invalidate_safe_state()
            self._status = status
            self._latest_state = replace(self._latest_state, engine_status=status)
            self.publisher.engine_status_changed.emit(status)


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


class TemperatureControllerEngine(TemperatureServiceMixin, _ControllerSession):
    """Shared service owning primary and optional secondary temperature controllers.

    Unqualified loop numbers and channel names retain their primary meaning.
    Use LoopRef/ChannelRef for aggregate operations, or controller("secondary")
    for settings and operations scoped to that instrument. Plugins borrow these
    sessions; only the service owns their lifecycle.
    """

    _safe_session_revisions: tuple[int, ...] | None = None

    @property
    def is_safe(self) -> bool:
        """Return whether Make Safe completed for the current controller sessions."""
        return self._safe_session_revisions is not None and self._safe_session_revisions == tuple(
            session._settings_revision for session in self.controllers.values()
        )

    def make_safe(self) -> None:
        """Shut down supported outputs on both connected temperature controllers.

        Heater, gas, and loop operations are attempted even if a preceding
        operation fails. Disconnected sessions are skipped.

        Raises:
            ExceptionGroup: One or more controller operations failed.
        """
        was_safe = self.is_safe
        self._safe_session_revisions = None
        if was_safe:
            self.publisher.safe_state_changed.emit()
        failures = []
        revisions = []
        connected = False
        for slot, session in self.controllers.items():
            try:
                with session._engine_lock:
                    connected = connected or session.connected_driver is not None
                    failures.extend(session._make_session_safe(slot))
                    revisions.append(session._settings_revision)
            except Exception as error:
                error.add_note(f"Temperature controller: {slot}")
                failures.append(error)
        if failures:
            raise ExceptionGroup("Could not make every temperature controller safe", failures)
        if connected:
            self._safe_session_revisions = tuple(revisions)
            self.publisher.safe_state_changed.emit()

    def __init__(self, parent=None):
        config = normalise_configuration(load_temperature_controller_config())
        slots = config.get("controllers", {})
        self._enabled = {"primary": slots.get("primary", {}).get("enabled", True),
                         "secondary": slots.get("secondary", {}).get("enabled", False)}
        super().__init__(parent, config=config)
        secondary_config = dict(slots.get("secondary", {}))
        secondary_config["polling_rate_hz"] = self.polling_rate_hz
        self._secondary = _ControllerSession(self, config=secondary_config, managed=True)
        self._driver_guard = lambda driver: self._check_driver("primary", driver)
        self._secondary._driver_guard = lambda driver: self._check_driver("secondary", driver)
        self._secondary._controller_id = "secondary"
        self._secondary._service = self
        self._secondary._stability_config = self._stability_config
        self._connection_guard = lambda transport, address: self._check_connection("primary", transport, address)
        self._secondary._connection_guard = lambda transport, address: self._check_connection("secondary", transport, address)
        self._secondary.publisher.connection_changed.connect(self._session_changed)
        self._secondary.publisher.engine_status_changed.connect(
            lambda _status: self.publisher.engine_status_changed.emit(self.status)
        )

    def connect_instrument(self, driver, *, controller_id="primary"):
        """Connect a driver to a stable slot without replacing its peer."""
        if controller_id != "primary":
            session = self.controller(controller_id)
            if driver is self.connected_driver:
                raise ValueError("Both controller slots cannot own the same driver.")
            self._enabled[controller_id] = True
            return session.connect_instrument(driver)
        if driver is self._secondary.connected_driver:
            raise ValueError("Both controller slots cannot own the same driver.")
        try:
            return super().connect_instrument(driver)
        finally:
            self._refresh_timer()

    def disconnect_instrument(self):
        """Disconnect primary while retaining secondary polling and history."""
        try:
            super().disconnect_instrument()
        finally:
            self._refresh_timer()


def _qapp():
    """Return the running QApplication instance, or None."""
    try:
        from qtpy.QtWidgets import QApplication

        return QApplication.instance()
    except (ImportError, RuntimeError):
        return None


def _stability_config_from_mapping(mapping: dict, fallback: StabilityConfig) -> StabilityConfig:
    """Build a :class:`StabilityConfig` from new table or legacy single-band YAML."""
    holdoff = float(mapping.get("unstable_holdoff_s", fallback.unstable_holdoff_s))
    bands = mapping.get("bands")
    if isinstance(bands, list) and bands:
        parsed_bands = []
        for entry in bands:
            if not isinstance(entry, dict):
                continue
            parsed_bands.append(
                StabilityBand(
                    max_temperature_k=float(entry.get("max_temperature_k", 1000.0)),
                    tolerance_channel=str(entry.get("tolerance_channel", "")),
                    tolerance_k=float(entry.get("tolerance_k", fallback.tolerance_k)),
                    rate_channel=str(entry.get("rate_channel", "")),
                    min_rate=float(entry.get("min_rate", fallback.min_rate)),
                    window_s=float(entry.get("window_s", fallback.window_s)),
                )
            )
        if parsed_bands:
            return StabilityConfig(unstable_holdoff_s=holdoff, bands=parsed_bands)

    return StabilityConfig(
        tolerance_k=float(mapping.get("tolerance_k", fallback.tolerance_k)),
        window_s=float(mapping.get("window_s", fallback.window_s)),
        min_rate=float(mapping.get("min_rate", fallback.min_rate)),
        unstable_holdoff_s=holdoff,
    )


def _estimate_zone_transition_seconds(
    current: float, target: float, rate: float, entries: list[ZoneEntry]
) -> float | None:
    """Use the current rate until the next zone and sum the remaining ramp segments."""
    zones = [entry for entry in entries if entry.upper_bound > 0.0]
    bounds = [entry.upper_bound for entry in zones]
    if any(left >= right for left, right in pairwise(bounds)):
        return None

    lower, upper = sorted((current, target))
    crossings = [bound for bound in bounds if lower < bound < upper]
    if target < current:
        crossings.reverse()
    active_zone = bisect_left(bounds, current)
    duration = 0.0
    for start, end in pairwise([current, *crossings, target]):
        zone = bisect_left(bounds, max(start, end))
        if zone != active_zone and zone < len(zones):
            rate = zones[zone].ramp_rate
            active_zone = zone
        if rate != 0.0:
            seconds = estimate_travel_seconds(start, end, rate / 60.0)
            if seconds is None:
                return None
            duration += seconds
    return duration if math.isfinite(duration) else None


def _select_stability_band(config: StabilityConfig, setpoint: float) -> StabilityBand:
    """Return the band that applies to *setpoint*."""
    for band in config.bands:
        if setpoint <= band.max_temperature_k:
            return band
    return config.bands[-1]


def _stability_channel_key(reading):
    """Keep shared stability sensors distinct without changing native names."""
    if reading is None:
        return ""
    return f"secondary:{reading.channel}" if reading.controller_id == "secondary" else reading.channel


def _reading_for_channel(
    readings: dict[str, TemperatureChannelReading],
    channel: str,
) -> TemperatureChannelReading | None:
    """Return the requested reading, falling back to the first available channel."""
    if channel:
        return readings.get(channel)
    return next(iter(readings.values()), None)


def _compute_rate(history: deque[tuple[datetime, float]]) -> float:
    """Compute the rate of temperature change in Kelvin per minute.

    Fits the finite samples in the timestamped history. Returns ``nan``
    with no usable readings and ``0.0`` with one usable reading.

    Args:
        history (deque[tuple[datetime, float]]):
            Ordered sequence of ``(timestamp, value)`` pairs; oldest first.

    Returns:
        (float):
            Estimated rate of change in Kelvin per minute.
    """
    samples = [(ts, value) for ts, value in history if math.isfinite(value)]
    if not samples:
        return math.nan
    if len(samples) == 1:
        return 0.0

    # Convert to (seconds_offset, value) pairs relative to the first point.
    t0 = samples[0][0]
    xs = [(ts - t0).total_seconds() for ts, _ in samples]
    ys = [value for _, value in samples]

    n = len(xs)
    sum_x = sum(xs)
    sum_y = sum(ys)
    sum_xy = sum(x * y for x, y in zip(xs, ys))
    sum_x2 = sum(x * x for x in xs)
    denom = n * sum_x2 - sum_x * sum_x
    if denom == 0.0:
        return 0.0
    slope_per_second = (n * sum_xy - sum_x * sum_y) / denom
    return slope_per_second * 60.0  # convert K/s → K/min
