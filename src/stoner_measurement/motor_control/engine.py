"""Singleton motor controller engine."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from qtpy.QtCore import QObject

from stoner_measurement.core.controller_lifecycle import controller_instance, release_controller
from stoner_measurement.core.controller_polling import (
    ControllerPoller,
    ControllerSafeState,
    ControllerTimer,
    ControllerUpdates,
    controller_setting,
    coordinated_read,
    estimate_travel_seconds,
)
from stoner_measurement.instruments.addressing import (
    parse_ethernet_address,
    parse_serial_address,
)
from stoner_measurement.instruments.driver_manager import InstrumentDriverManager
from stoner_measurement.instruments.motor_controller import (
    MotorMoveDirection,
    normalise_angle_to_soft_limit,
    resolve_relative_motor_move,
    wrap_angle_360,
)
from stoner_measurement.instruments.protocol import LakeshoreProtocol, OxfordProtocol, ScpiProtocol
from stoner_measurement.instruments.transport import (
    EthernetTransport,
    GpibTransport,
    NullTransport,
    SerialTransport,
)
from stoner_measurement.motor_control.config import (
    load_motor_controller_config,
    save_motor_controller_config,
)
from stoner_measurement.motor_control.pubsub import MotorPublisher
from stoner_measurement.motor_control.types import (
    MotorEngineState,
    MotorEngineStatus,
    MotorReading,
    MotorStabilityConfig,
)
from stoner_measurement.qt_compat import pyqtSlot

if TYPE_CHECKING:
    from stoner_measurement.instruments.motor_controller import MotorController
    from stoner_measurement.instruments.protocol.base import BaseProtocol
    from stoner_measurement.instruments.transport.base import BaseTransport

logger = logging.getLogger(__name__)

_HISTORY_SIZE = 60
_DEFAULT_POLL_INTERVAL_MS = 250
_MEASUREMENT_MIN_POLLING_RATE_HZ = 10.0


class MotorControllerEngine(ControllerSafeState, QObject):
    """Singleton engine that mediates all communication with a motor controller."""

    _singleton: MotorControllerEngine | None = None

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)

        self.publisher: MotorPublisher = MotorPublisher(self)

        self._driver = None
        self._connected_driver_name: str | None = None
        self._connected_transport_name: str | None = None
        self._connected_address: str | None = None

        self._preferred_driver_name: str = ""
        self._preferred_transport_name: str = "Null (test)"
        self._preferred_address: str = ""
        self._status: MotorEngineStatus = MotorEngineStatus.DISCONNECTED
        self._stability_config: MotorStabilityConfig = MotorStabilityConfig()
        self._soft_limit: float = 190.0

        self._history: deque[tuple[datetime, float]] = deque(maxlen=_HISTORY_SIZE)
        self._is_at_target: bool = False
        self._at_target_since: datetime | None = None
        self._unstable_since: datetime | None = None
        self._stable: bool = False

        self._target_angle: float | None = None
        self._velocity: float | None = None
        self._move_direction: MotorMoveDirection = MotorMoveDirection.CLOCKWISE
        self._direction_mode: MotorMoveDirection = MotorMoveDirection.CLOCKWISE
        self._display_target_angle: float | None = None
        self._acceleration: float | None = None
        self._latest_state: MotorEngineState = MotorEngineState(engine_status=self._status)
        self._latest_state_time: float | None = None

        self._controller_poller = ControllerPoller()
        self._state_updates = ControllerUpdates(self.publisher)
        self._timer = ControllerTimer(self)
        self._engine_lock = threading.RLock()
        self._polling_rate_hz = 1.0
        self._poll_interval_ms = _DEFAULT_POLL_INTERVAL_MS
        self._polling_boost_users = 0
        self._timer.setInterval(self._poll_interval_ms)
        self._timer.timeout.connect(self._poll)
        self._apply_configuration(load_motor_controller_config())

    def _apply_configuration(self, config: dict) -> None:
        connection = config.get("connection")
        if isinstance(connection, dict):
            self._preferred_driver_name = str(connection.get("driver", ""))
            self._preferred_transport_name = str(connection.get("transport", "Null (test)"))
            self._preferred_address = str(connection.get("address", ""))

        polling_rate = config.get("polling_rate_hz")
        poll_interval = config.get("poll_interval_ms")
        if isinstance(polling_rate, (int, float)):
            self.set_polling_rate(float(polling_rate))
        elif isinstance(poll_interval, int):
            self.set_poll_interval(poll_interval)

        stability = config.get("stability")
        if isinstance(stability, dict):
            self.set_stability_config(
                MotorStabilityConfig(
                    tolerance_deg=float(
                        stability.get("tolerance_deg", self._stability_config.tolerance_deg)
                    ),
                    window_s=float(stability.get("window_s", self._stability_config.window_s)),
                    min_rate=float(stability.get("min_rate", self._stability_config.min_rate)),
                    unstable_holdoff_s=float(
                        stability.get(
                            "unstable_holdoff_s",
                            self._stability_config.unstable_holdoff_s,
                        )
                    ),
                )
            )

        motion = config.get("motion")
        if isinstance(motion, dict):
            velocity = motion.get("velocity_deg_s")
            if isinstance(velocity, (int, float)):
                self._velocity = float(velocity)
            acceleration = motion.get("acceleration_deg_s2")
            if isinstance(acceleration, (int, float)):
                self._acceleration = float(acceleration)
            direction_name = str(motion.get("direction", self._direction_mode.value))
            try:
                self._direction_mode = MotorMoveDirection(direction_name)
                if self._direction_mode is MotorMoveDirection.TOWARDS_ZERO:
                    self._direction_mode = MotorMoveDirection.SHORTEST
            except ValueError:
                logger.warning("Unknown saved motor move direction %r; keeping default.", direction_name)

        limits = config.get("limits")
        if isinstance(limits, dict):
            soft_limit = limits.get("soft_limit_deg")
            if isinstance(soft_limit, (int, float)):
                self._soft_limit = abs(float(soft_limit))
            else:
                clockwise_limit = limits.get("clockwise_deg", self._soft_limit)
                counterclockwise_limit = limits.get("counterclockwise_deg", self._soft_limit)
                self._soft_limit = max(abs(float(clockwise_limit)), abs(float(counterclockwise_limit)))

    @classmethod
    def instance(cls, *, managed_by_host: bool = False) -> MotorControllerEngine:
        """Return the singleton engine, creating it on first call."""
        return controller_instance(cls, _qapp, managed_by_host=managed_by_host)

    @property
    def status(self) -> MotorEngineStatus:
        """The current operational status of the engine."""
        return self._status

    @controller_setting
    def connect_instrument(self, driver: MotorController) -> None:
        """Connect to a motor controller driver and start polling."""
        with self._engine_lock:
            if self._status == MotorEngineStatus.STOPPED:
                raise RuntimeError("Engine has been shut down and cannot accept new connections.")
            self._timer.stop()
            if self._driver is not None:
                self._disconnect_driver(self._driver, log_context="before replacing motor controller")
            try:
                if not driver.is_connected:
                    driver.connect()
                else:
                    driver.confirm_identity()
            except Exception:
                self._driver = None
                self._set_status(MotorEngineStatus.DISCONNECTED)
                raise
            self._driver = driver
            self._connected_driver_name = type(driver).__name__
            self._history.clear()
            self._is_at_target = False
            self._at_target_since = None
            self._unstable_since = None
            self._stable = False
            self._set_status(MotorEngineStatus.CONNECTED)
            self._update_polling_timer()
        logger.info("MotorControllerEngine: connected to %s", type(driver).__name__)

    def connect_driver(self, driver_name: str, transport_name: str, address: str) -> None:
        """Instantiate and connect a motor controller from identifiers."""
        driver_cls = self._resolve_driver_class(driver_name)
        connection_address = address
        if transport_name.strip().lower() == "kinesis usb":
            if getattr(driver_cls, "preferred_connection_transport", None) != "Kinesis USB":
                raise ValueError(f"Driver {driver_name!r} does not support Kinesis USB")
            serial_number = address.strip()
            if not serial_number:
                raise ValueError("A Thorlabs controller serial number is required.")
            driver = driver_cls(serial_number=serial_number)
            connection_address = serial_number
        else:
            transport = self._build_transport(transport_name, address)
            protocol = self._build_protocol(driver_name)
            driver = driver_cls(transport=transport, protocol=protocol)
        self.connect_instrument(driver)
        self._connected_driver_name = driver_name
        self._connected_transport_name = transport_name
        self._connected_address = connection_address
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
            raise RuntimeError("No persisted motor-controller driver is configured.")
        self.connect_driver(
            driver_name,
            self.preferred_transport_name,
            self.preferred_address,
        )

    def _resolve_driver_class(self, driver_name: str) -> type[MotorController]:
        from stoner_measurement.instruments.base_instrument import BaseInstrument

        manager = InstrumentDriverManager()
        manager.discover()
        driver_cls = manager.get(driver_name)
        if driver_cls is None:
            raise ValueError(f"Unknown motor driver: {driver_name!r}")
        if not issubclass(driver_cls, BaseInstrument):
            raise ValueError(f"Driver {driver_name!r} is not an instrument driver")
        required_methods = (
            "set_velocity",
            "set_acceleration",
            "move_to_angle",
            "move_home",
            "set_home",
        )
        if any(not hasattr(driver_cls, method_name) for method_name in required_methods):
            raise ValueError(f"Driver {driver_name!r} is not a motor-controller driver")
        return driver_cls

    def _build_transport(self, transport_name: str, address: str) -> BaseTransport:
        kind = transport_name.strip().lower()
        if kind == "serial":
            port, baud = parse_serial_address(address)
            return SerialTransport(port=port, baud_rate=baud)
        if kind == "gpib":
            resource = address.strip() or "GPIB0::1::INSTR"
            return GpibTransport.from_resource_string(resource)
        if kind == "ethernet":
            host, port = parse_ethernet_address(address)
            return EthernetTransport(host=host, port=port)
        if kind in {"null", "null (test)"}:
            return NullTransport()
        raise ValueError(f"Unsupported transport type: {transport_name!r}")

    def _build_protocol(self, driver_name: str) -> BaseProtocol:
        name = driver_name.lower()
        if "oxford" in name:
            return OxfordProtocol()
        if "lakeshore" in name:
            return LakeshoreProtocol()
        return ScpiProtocol()

    @controller_setting
    def disconnect_instrument(self) -> None:
        """Stop polling and release the driver reference."""
        with self._engine_lock:
            self._timer.stop()
            if self._driver is not None:
                self._disconnect_driver(self._driver, log_context="on disconnect")
            self._driver = None
            self._connected_driver_name = None
            self._connected_transport_name = None
            self._connected_address = None
            self._history.clear()
            self._is_at_target = False
            self._at_target_since = None
            self._unstable_since = None
            self._stable = False
            self._set_status(MotorEngineStatus.DISCONNECTED)
            self._latest_state = MotorEngineState(
                target_angle=self._target_angle,
                displayed_angle=wrap_angle_360(self._target_angle) if self._target_angle is not None else None,
                move_direction=self._move_direction.value,
                direction_mode=self._direction_mode.value,
                velocity=self._velocity,
                acceleration=self._acceleration,
                engine_status=self._status,
            )
        self.publisher.connection_changed.emit()
        logger.info("MotorControllerEngine: disconnected.")

    @property
    def connected_driver(self) -> MotorController | None:
        """Return the currently connected motor-controller driver, if any."""
        return self._driver

    @property
    def connected_driver_name(self) -> str | None:
        """Return the name of the connected driver class, if any."""
        return self._connected_driver_name

    @property
    def connected_transport_name(self) -> str | None:
        """Return the name of the connected transport, if known."""
        return self._connected_transport_name

    @property
    def connected_address(self) -> str | None:
        """Return the connected instrument address string, if known."""
        return self._connected_address

    @property
    def preferred_driver_name(self) -> str:
        """Return the saved preferred driver name."""
        return self._preferred_driver_name

    @preferred_driver_name.setter
    @controller_setting
    def preferred_driver_name(self, value: str) -> None:
        """Set the preferred driver name to persist in configuration."""
        self._preferred_driver_name = value

    @property
    def preferred_transport_name(self) -> str:
        """Return the saved preferred transport name."""
        return self._preferred_transport_name

    @preferred_transport_name.setter
    @controller_setting
    def preferred_transport_name(self, value: str) -> None:
        """Set the preferred transport name to persist in configuration."""
        self._preferred_transport_name = value

    @property
    def preferred_address(self) -> str:
        """Return the saved preferred address string."""
        return self._preferred_address

    @preferred_address.setter
    @controller_setting
    def preferred_address(self, value: str) -> None:
        """Set the preferred address string to persist in configuration."""
        self._preferred_address = value

    def configuration_dict(self) -> dict:
        """Return the current engine configuration as a serialisable mapping."""
        return {
            "poll_interval_ms": self._poll_interval_ms,
            "polling_rate_hz": self._polling_rate_hz,
            "connection": {
                "driver": self._preferred_driver_name,
                "transport": self._preferred_transport_name,
                "address": self._preferred_address,
            },
            "motion": {
                "velocity_deg_s": self._velocity,
                "acceleration_deg_s2": self._acceleration,
                "direction": self._direction_mode.value,
            },
            "limits": {
                "soft_limit_deg": self._soft_limit,
            },
            "stability": {
                "tolerance_deg": self._stability_config.tolerance_deg,
                "window_s": self._stability_config.window_s,
                "min_rate": self._stability_config.min_rate,
                "unstable_holdoff_s": self._stability_config.unstable_holdoff_s,
            },
        }

    def save_configuration(self):
        """Persist the current engine configuration to the user config file."""
        return save_motor_controller_config(self.configuration_dict())

    @controller_setting
    def set_velocity(self, velocity: float) -> None:
        """Apply a travel velocity to the connected controller, if any."""
        with self._engine_lock:
            if self._driver is None:
                return
            self._velocity = float(velocity)
            value = self._velocity
            try:
                self._driver.set_velocity(value)
            except Exception:
                logger.exception("Failed to set motor velocity to %s deg/s", velocity)

    @controller_setting
    def set_acceleration(self, acceleration: float) -> None:
        """Apply a travel acceleration to the connected controller, if any."""
        with self._engine_lock:
            if self._driver is None:
                return
            self._acceleration = float(acceleration)
            value = self._acceleration
            try:
                self._driver.set_acceleration(value)
            except Exception:
                logger.exception("Failed to set motor acceleration to %s deg/s²", acceleration)

    def estimate_transition_seconds(
        self, target: float, *, direction: MotorMoveDirection = MotorMoveDirection.CLOCKWISE
    ) -> float | None:
        """Estimate travel to an angle in degrees using the latest reading and velocity.

        Use the same direction and soft limits as :meth:`move_to_angle`.
        Return seconds at travel velocity, or ``None`` when the move cannot be
        estimated. Acceleration and settling are outside this estimate.
        """
        with self._engine_lock:
            reading = self.get_engine_state().reading
            if reading is None or not (math.isfinite(reading.angle) and math.isfinite(target)):
                return None
            try:
                plan = resolve_relative_motor_move(reading.angle, target, direction, soft_limit=self._soft_limit)
            except ValueError:
                return None
            return estimate_travel_seconds(plan.current_angle, plan.target_angle, self._velocity)

    @controller_setting
    def move_to_angle(
        self,
        angle: float,
        direction: MotorMoveDirection = MotorMoveDirection.CLOCKWISE,
        *,
        force: bool = False,
    ) -> None:
        """Command the connected controller to move to an angle via a relative move."""
        with self._engine_lock:
            if self._driver is None:
                return
            try:
                current_angle = normalise_angle_to_soft_limit(
                    self._driver.get_position(),
                    self._soft_limit,
                    reference_angle=self._target_angle,
                )
                plan = resolve_relative_motor_move(
                    current_angle,
                    float(angle),
                    direction,
                    soft_limit=self._soft_limit,
                    force=force,
                )
                self._driver.move_relative(plan.relative_angle, direction=plan.direction)
                self._target_angle = plan.target_angle
                self._display_target_angle = wrap_angle_360(plan.target_angle)
                self._direction_mode = (
                    MotorMoveDirection.SHORTEST
                    if direction is MotorMoveDirection.TOWARDS_ZERO
                    else direction
                )
                self._move_direction = plan.direction
                self._mark_target_pending()
            except Exception:
                logger.exception("Failed to move motor to %s deg with direction %s", angle, direction.value)
                raise

    @controller_setting
    def set_home(self, angle: float = 0.0) -> None:
        """Set the current position reference as the motor home angle."""
        with self._engine_lock:
            if self._driver is None:
                return
            try:
                self._driver.set_home(float(angle))
            except Exception:
                logger.exception("Failed to set motor home to %s deg", angle)

    @controller_setting
    def move_home(
        self,
        direction: MotorMoveDirection = MotorMoveDirection.CLOCKWISE,
    ) -> None:
        """Command the connected controller to move to its home position."""
        with self._engine_lock:
            if self._driver is None:
                return
            try:
                self._move_home(self._driver, direction)
            except Exception as exc:
                logger.error(f"Failed to move motor home: {exc}")

    def make_safe(self) -> None:
        """Send the connected motor home by the shortest route and return."""
        with self._engine_lock:
            if self._driver is not None:
                self._invalidate_safe_state()
                self._move_home(self._driver, MotorMoveDirection.SHORTEST)
                self._safe_home_revision = self._settings_revision

    def _move_home(self, driver: MotorController, direction: MotorMoveDirection) -> None:
        """Resolve the home move and update the target after sending it."""
        current_angle = normalise_angle_to_soft_limit(
            driver.get_position(), self._soft_limit, reference_angle=self._target_angle
        )
        plan = resolve_relative_motor_move(
            current_angle, 0.0, direction, soft_limit=self._soft_limit, force=True
        )
        driver.move_home(direction=plan.direction)
        self._target_angle = 0.0
        self._display_target_angle = 0.0
        self._direction_mode = (
            MotorMoveDirection.SHORTEST if direction is MotorMoveDirection.TOWARDS_ZERO else direction
        )
        self._move_direction = plan.direction
        self._mark_target_pending()

    @controller_setting
    def set_stability_config(self, config: MotorStabilityConfig) -> None:
        """Replace the current at-target stability configuration."""
        self._stability_config = config
        self._at_target_since = None
        self._unstable_since = None
        self._stable = False

    @controller_setting
    def set_poll_interval(self, ms: int) -> None:
        """Set the polling interval in milliseconds."""
        with self._engine_lock:
            self._poll_interval_ms = max(100, ms)
            self._polling_rate_hz = 1000.0 / self._poll_interval_ms
            if self._polling_boost_users:
                self._update_polling_timer()
            else:
                self._timer.setInterval(self._poll_interval_ms)

    @property
    def polling_rate_hz(self) -> float:
        """Base polling rate in hertz; zero disables regular automatic polling."""
        return self._polling_rate_hz

    @property
    def effective_polling_rate_hz(self) -> float:
        """Return the polling rate with the measurement minimum applied while active."""
        if self._polling_boost_users:
            return max(_MEASUREMENT_MIN_POLLING_RATE_HZ, self._polling_rate_hz)
        return self._polling_rate_hz

    @controller_setting
    def set_polling_rate(self, rate_hz: float) -> None:
        """Set the base automatic polling rate from 0 to 10 Hz."""
        rate_hz = min(10.0, max(0.0, float(rate_hz)))
        with self._engine_lock:
            self._polling_rate_hz = rate_hz
            if rate_hz > 0.0:
                self._poll_interval_ms = round(1000.0 / rate_hz)
            self._update_polling_timer()
            if self.effective_polling_rate_hz == 0.0 and self._driver is not None:
                self._set_status(MotorEngineStatus.CONNECTED)

    @contextmanager
    def boosted_polling(self) -> Iterator[None]:
        """Apply a 10 Hz minimum until the last measurement scope exits."""
        with self._engine_lock:
            self._polling_boost_users += 1
        try:
            with self._engine_lock:
                self._update_polling_timer()
            yield
        finally:
            with self._engine_lock:
                self._polling_boost_users -= 1
                self._update_polling_timer()

    def _update_polling_timer(self) -> None:
        """Apply the effective interval and connection state under the engine lock."""
        rate_hz = self.effective_polling_rate_hz
        interval = round(1000.0 / rate_hz) if self._polling_boost_users else self._poll_interval_ms
        if (
            rate_hz > 0.0
            and self._driver is not None
            and self._status is not MotorEngineStatus.STOPPED
        ):
            self._timer.start(interval)
        else:
            self._timer.stop()
            self._timer.setInterval(interval)

    @coordinated_read
    def read_controller_state(self) -> MotorEngineState | None:
        """Poll the controller once and publish the resulting engine state."""
        with self._engine_lock:
            if self._driver is None:
                return None
            try:
                state = self._build_state()
            except Exception as exc:
                logger.exception(f"MotorControllerEngine: read-state error {exc}")
                self._is_at_target = False
                self._stable = False
                self._at_target_since = None
                self._latest_state_time = None
                self._latest_state = replace(self._latest_state, at_target=False, stable=False)
                self._set_status(MotorEngineStatus.ERROR)
                self.publisher.state_updated.emit(self.get_engine_state())
                return None

            self._set_status(MotorEngineStatus.POLLING)
            self._latest_state = state
            self._latest_state_time = time.monotonic()
            self._update_safe_home(state)
            self.publisher.reading_updated.emit(state.reading)
            self.publisher.state_updated.emit(state)
            self.publisher.poll_activity.emit()
        return state

    _safe_home_revision: int | None = None

    def _update_safe_home(self, state: MotorEngineState) -> None:
        """Confirm Make Safe only once the requested home move has arrived."""
        if state.at_target and self._safe_home_revision == self._settings_revision:
            self._safe_home_revision = None
            self._record_safe_completion()
        elif self.is_safe and not state.at_target:
            self._invalidate_safe_state()

    def get_engine_state(self) -> MotorEngineState:
        """Return the latest cached engine state snapshot."""
        return replace(
            self._latest_state,
            target_angle=self._target_angle,
            displayed_angle=wrap_angle_360(self._target_angle) if self._target_angle is not None else None,
            move_direction=self._move_direction.value,
            direction_mode=self._direction_mode.value,
            velocity=self._velocity,
            acceleration=self._acceleration,
            at_target=self._is_at_target,
            stable=self._stable,
            engine_status=self._status,
        )

    @property
    def state_cache_age_seconds(self) -> float:
        """Age of the most recent successful hardware state read."""
        if self._latest_state_time is None:
            return float("inf")
        return max(0.0, time.monotonic() - self._latest_state_time)

    @pyqtSlot()
    def shutdown(self) -> None:
        """Stop polling, disconnect the controller, and release the singleton."""
        self.stop()
        release_controller(self)

    def stop(self) -> None:
        """Stop the motor engine while keeping its application-scoped identity."""
        if self._status == MotorEngineStatus.STOPPED:
            return
        self._controller_poller.close()
        with self._engine_lock:
            self._timer.stop()
            if self._driver is not None:
                self._disconnect_driver(self._driver, log_context="on shutdown")
            self._driver = None
            self._connected_driver_name = None
            self._connected_transport_name = None
            self._connected_address = None
            self._set_status(MotorEngineStatus.STOPPED)
            self._latest_state = MotorEngineState(
                target_angle=self._target_angle,
                displayed_angle=wrap_angle_360(self._target_angle) if self._target_angle is not None else None,
                move_direction=self._move_direction.value,
                direction_mode=self._direction_mode.value,
                velocity=self._velocity,
                acceleration=self._acceleration,
                engine_status=self._status,
            )
        self._controller_poller.join()
        logger.info("MotorControllerEngine: shut down.")

    def _disconnect_driver(self, driver: MotorController, *, log_context: str) -> None:
        try:
            if driver.is_connected:
                try:
                    driver.return_to_local()
                except Exception:
                    logger.debug("Motor controller did not support return_to_local %s", log_context)
                if driver.is_connected:
                    driver.disconnect()
        except Exception:
            logger.exception("Error while disconnecting motor controller %s", log_context)

    @pyqtSlot()
    def _poll(self) -> None:
        self._controller_poller.request(self.read_controller_state)

    def _build_state(self) -> MotorEngineState:
        driver = self._driver
        status = driver.status
        now = datetime.now(tz=UTC)

        target_angle = (
            normalise_angle_to_soft_limit(
                status.target_angle,
                self._soft_limit,
                reference_angle=self._target_angle,
            )
            if status.target_angle is not None
            else self._target_angle
        )
        logger.debug(f"Read {target_angle=}")
        raw_angle = float(status.current_angle)
        angle_val = normalise_angle_to_soft_limit(
            raw_angle,
            self._soft_limit,
            reference_angle=target_angle,
        )
        logger.debug(f"Read {angle_val=}")
        displayed_angle = wrap_angle_360(angle_val)
        logger.debug(f"Read {displayed_angle=}")
        self._history.append((now, angle_val))
        angular_rate = _compute_rate(self._history)
        displayed_target = (
            wrap_angle_360(target_angle)
            if target_angle is not None
            else self._display_target_angle
        )
        self._evaluate_stability(angle_val, target_angle, bool(status.moving), now)

        reading = MotorReading(
            timestamp=now,
            angle=angle_val,
            target_angle=displayed_target,
            moving=bool(status.moving),
            homed=status.homed,
            displayed_angle=displayed_angle,
            angular_rate=angular_rate,
            at_target=self._is_at_target,
            revolutions=int(raw_angle // 360.0),
            target_revolutions=int(target_angle // 360.0) if target_angle is not None else None,
            move_direction=self._move_direction.value,
        )
        logger.debug(f"Read {reading=}")
        return MotorEngineState(
            reading=reading,
            target_angle=target_angle,
            displayed_angle=displayed_angle,
            velocity=self._velocity,
            acceleration=self._acceleration,
            at_target=self._is_at_target,
            stable=self._stable,
            engine_status=MotorEngineStatus.POLLING,
            revolutions=int(raw_angle // 360.0),
            move_direction=self._move_direction.value,
            direction_mode=self._direction_mode.value,
        )

    def _evaluate_stability(
        self,
        angle: float,
        target_angle: float | None,
        moving: bool,
        now: datetime,
    ) -> None:
        cfg = self._stability_config
        if target_angle is None:
            self._is_at_target = False
            self._at_target_since = None
            self._try_clear_stable(now, cfg)
            return

        currently_at = (not moving) and abs(angle - target_angle) < cfg.tolerance_deg
        self._is_at_target = currently_at
        angular_rate = _compute_rate(self._history)

        if currently_at:
            if self._at_target_since is None:
                self._at_target_since = now
            elapsed = (now - self._at_target_since).total_seconds()
            rate_ok = abs(angular_rate) < cfg.min_rate
            if elapsed >= cfg.window_s and rate_ok:
                self._unstable_since = None
                self._stable = True
            else:
                self._try_clear_stable(now, cfg)
        else:
            self._at_target_since = None
            self._try_clear_stable(now, cfg)

    def _try_clear_stable(self, now: datetime, cfg: MotorStabilityConfig) -> None:
        if not self._stable:
            return
        if self._unstable_since is None:
            self._unstable_since = now
        holdoff_elapsed = (now - self._unstable_since).total_seconds() >= cfg.unstable_holdoff_s
        if holdoff_elapsed:
            self._stable = False

    def _mark_target_pending(self) -> None:
        """Invalidate cached target/stability flags after a move command."""
        self._is_at_target = False
        self._at_target_since = None
        self._unstable_since = None
        self._stable = False
        reading = self._latest_state.reading
        if reading is not None:
            reading = replace(reading, at_target=False)
        self._latest_state = replace(
            self._latest_state,
            reading=reading,
            target_angle=self._target_angle,
            displayed_angle=wrap_angle_360(self._target_angle) if self._target_angle is not None else None,
            at_target=False,
            stable=False,
        )

    def _set_status(self, status: MotorEngineStatus) -> None:
        if status != self._status:
            if status in {MotorEngineStatus.ERROR, MotorEngineStatus.DISCONNECTED, MotorEngineStatus.STOPPED}:
                self._invalidate_safe_state()
            self._status = status
            self._latest_state = replace(self._latest_state, engine_status=status)
            self.publisher.engine_status_changed.emit(status)


def _qapp():
    try:
        from qtpy.QtWidgets import QApplication

        return QApplication.instance()
    except (ImportError, RuntimeError):
        return None


def _compute_rate(history: deque[tuple[datetime, float]]) -> float:
    if len(history) < 2:
        return 0.0

    t0, _ = history[0]
    xs = []
    ys = []
    for ts, val in history:
        dt = (ts - t0).total_seconds()
        xs.append(dt)
        ys.append(val)

    n = len(xs)
    sum_x = sum(xs)
    sum_y = sum(ys)
    sum_xy = sum(x * y for x, y in zip(xs, ys))
    sum_x2 = sum(x * x for x in xs)
    denom = n * sum_x2 - sum_x * sum_x
    if denom == 0.0:
        return 0.0
    slope_per_second = (n * sum_xy - sum_x * sum_y) / denom
    return slope_per_second
