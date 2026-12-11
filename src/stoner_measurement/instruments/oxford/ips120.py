"""Oxford Instruments IPS120 superconducting magnet power supply driver."""

from __future__ import annotations

import re
import time

from stoner_measurement.instruments.magnet_controller import (
    HeaterState,
    MagnetController,
    MagnetLimits,
    MagnetState,
    MagnetStatus,
    MagnetSupply,
    current_is_at_target,
)
from stoner_measurement.instruments.protocol.base import BaseProtocol
from stoner_measurement.instruments.protocol.oxford import OxfordProtocol, confirm_oxford_status
from stoner_measurement.instruments.transport.base import BaseTransport

_ACTIVE_RAMP_STATES = {MagnetState.RAMPING}
_TERMINAL_RAMP_STATES = {
    MagnetState.AT_TARGET,
    MagnetState.STANDBY,
    MagnetState.PERSISTENT,
    MagnetState.QUIESCENT,
}
_STATUS_TOKEN_RE = re.compile(r"([A-Za-z])(\d+)")
_STATUS_REPLY = re.compile(r"[0-9]{2}A[0-9]C[0-9]H[0-9]M[0-9]{2}P[0-9]{2}")
_ACTIVITY_STATE_MAP = {
    0: MagnetState.STANDBY,
    1: MagnetState.RAMPING,
    2: MagnetState.RAMPING,
    4: MagnetState.FAULT,
}


class OxfordIPS120(MagnetController, MagnetSupply):
    """Driver for an Oxford Instruments IPS120 magnet power supply.

    Attributes:
        transport (BaseTransport):
            Transport used for instrument I/O.
        protocol (BaseProtocol):
            Protocol used to format and parse instrument messages.

    Examples:
        >>> from stoner_measurement.instruments.oxford import OxfordIPS120
        >>> from stoner_measurement.instruments.transport import NullTransport
        >>> t = NullTransport(
        ...     responses=[b"VIPS120-10 3.07\\r", b"C\\r", b"VIPS120-10 3.07\\r", b"C\\r"],
        ... )
        >>> mps = OxfordIPS120(transport=t)
        >>> mps.connect()
        >>> mps.identify()
        'IPS120-10 3.07'
        >>> mps.disconnect()
    """

    _EXPECTED_IDENTITY_TOKENS = ("IPS120",)

    def __init__(self, transport: BaseTransport, protocol: BaseProtocol | None = None) -> None:
        """Initialise the Oxford IPS120 driver.

        Args:
            transport (BaseTransport):
                Physical transport for instrument communication.

        Keyword Parameters:
            protocol (BaseProtocol | None):
                Protocol instance. Uses :class:`OxfordProtocol` when omitted.
        """
        super().__init__(transport=transport, protocol=protocol if protocol is not None else OxfordProtocol())
        self._magnet_constant = 1.0
        self._limits = MagnetLimits(max_current=0.0, max_field=None, max_ramp_rate=None)

    def _confirm_communications_recovered(self) -> None:
        """Consume replies through a complete IPS120 Examine Status response."""
        confirm_oxford_status(self.transport, self.protocol, _STATUS_REPLY)

    def connect(self) -> None:
        """Open the connection, verify identity, and select a safe remote mode.

        The IPS120 supports remote-locked operation, which should be avoided.
        After connecting, this driver explicitly selects the non-locked
        remote/local mode so the front panel remains usable.
        """
        super().connect()
        try:
            self._set_safe_remote_mode()
        except Exception:
            super().disconnect()
            raise

    def disconnect(self) -> None:
        """Return the IPS120 to local/manual control before disconnecting."""
        try:
            if self.is_connected:
                self.return_to_local()
        finally:
            super().disconnect()

    def identify(self) -> str:
        """Return the instrument identity string.

        Returns:
            (str):
                Identity payload from the instrument with the leading
                Oxford command-echo prefix removed by the protocol parser.
        """
        return self.query("V")

    def get_model(self) -> str:
        """Return the model name from the identity string.

        Returns:
            (str):
                Instrument model token when available, otherwise an empty string.
        """
        identity = self.identify()
        primary = identity.replace(",", " ").split()
        return primary[0] if primary else ""

    def get_firmware_version(self) -> str:
        """Return the firmware version from the identity string.

        Returns:
            (str):
                Firmware token when available, otherwise an empty string.
        """
        identity = self.identify()
        primary = identity.replace(",", " ").split()
        return primary[1] if len(primary) > 1 else ""

    @property
    def current(self) -> float:
        """Return demand current in amps.

        Returns:
            (float):
                Demand current reported by IPS120 register R0. This is used
                instead of the less reliable R2 measured-current readback.
        """
        return self._query_float("R0")

    @property
    def field(self) -> float:
        """Return output field in tesla.

        Returns:
            (float):
                Measured magnetic field in tesla.
        """
        return self._query_float("R7")

    @property
    def voltage(self) -> float:
        """Return output voltage in volts.

        Returns:
            (float):
                Measured output voltage in volts.
        """
        return self._query_float("R1")

    @property
    def status(self) -> MagnetStatus:
        """Return consolidated magnet status.

        Returns:
            (MagnetStatus):
                Snapshot of controller state and key readings.
        """
        status_reply = self.query("X").strip()
        tokens = {letter.upper(): int(value) for letter, value in _STATUS_TOKEN_RE.findall(status_reply)}
        system_status = (
            int(status_reply[1])
            if len(status_reply) > 1 and status_reply[0] == "X" and status_reply[1].isdigit()
            else 0
        )
        activity = tokens.get("A", 0)
        state = _ACTIVITY_STATE_MAP.get(activity, MagnetState.UNKNOWN)
        if system_status == 1:
            state = MagnetState.QUENCH
        current = self.current
        field = self.field
        voltage = self.voltage
        heater_code = tokens.get("H")
        heater_state = self._decode_heater_state(heater_code)
        persistent = heater_code == 2
        heater_on = (
            True
            if heater_state is HeaterState.ON
            else False
            if heater_state is HeaterState.OFF
            else None
        )
        persistent_current = None
        persistent_field = None
        if persistent:
            persistent_current = self._query_float("R16")
            persistent_field = self._query_float("R18")
        at_target = state not in {MagnetState.FAULT, MagnetState.QUENCH, MagnetState.UNKNOWN} and current_is_at_target(
            current, self.target_current, self.ramp_rate_current
        )
        return MagnetStatus(
            state=state,
            current=current,
            field=field,
            voltage=voltage,
            persistent=persistent,
            heater_on=heater_on,
            heater_state=heater_state,
            at_target=at_target,
            persistent_field=persistent_field,
            persistent_current=persistent_current,
            message=status_reply,
        )

    @property
    def magnet_constant(self) -> float:
        """Return the magnet constant in tesla per amp.

        Returns:
            (float):
                Magnet constant in tesla per amp.
        """
        return self._magnet_constant

    @property
    def limits(self) -> MagnetLimits:
        """Read the controller safe-current limits and return operating limits.

        Returns:
            (MagnetLimits):
                Maximum absolute safe-current limit read from IPS120 registers
                R21/R22, the corresponding field limit, and the cached software
                ramp-rate limit.
        """
        max_current = max(
            abs(self._query_float("R21")),
            abs(self._query_float("R22")),
        )
        self._limits = MagnetLimits(
            max_current=max_current,
            max_field=max_current * self._magnet_constant,
            max_ramp_rate=self._limits.max_ramp_rate,
        )
        return self._limits

    @property
    def heater(self) -> bool:
        """Return persistent switch heater state.

        Returns:
            (bool):
                ``True`` when the heater is enabled.
        """
        status_reply = self.query("X").strip()
        tokens = {letter.upper(): int(value) for letter, value in _STATUS_TOKEN_RE.findall(status_reply)}
        return self._decode_heater_state(tokens.get("H", 0)) is HeaterState.ON

    @property
    def target_current(self) -> float | None:
        """Return the demand current in amps."""
        return self._query_float("R0")

    @property
    def target_field(self) -> float | None:
        """Return the programmed field target in tesla."""
        return self._query_float("R8")

    @property
    def ramp_rate_current(self) -> float | None:
        """Return the programmed current ramp rate in amps per minute."""
        return self._query_float("R6")

    @property
    def ramp_rate_field(self) -> float | None:
        """Return the programmed field ramp rate in tesla per minute."""
        return self._query_float("R9")

    def set_target_current(self, current: float) -> None:
        """Set the target current in amps.

        Args:
            current (float):
                Target current in amps.
        """
        self.write(f"I{current}")

    def set_target_field(self, field: float) -> None:
        """Set the target field in tesla.

        Args:
            field (float):
                Target magnetic field in tesla.
        """
        self.write(f"J{field}")

    def set_ramp_rate_current(self, rate: float) -> None:
        """Set the current ramp rate in amps per minute.

        Args:
            rate (float):
                Ramp rate in amps per minute.
        """
        self.write(f"S{rate}")

    def set_ramp_rate_field(self, rate: float) -> None:
        """Set the field ramp rate in tesla per minute.

        Args:
            rate (float):
                Ramp rate in tesla per minute.
        """
        self.write(f"T{rate}")

    def set_magnet_constant(self, tesla_per_amp: float) -> None:
        """Set the software magnet constant used for conversion.

        Args:
            tesla_per_amp (float):
                Magnet constant in tesla per amp.
        """
        if tesla_per_amp <= 0.0:
            raise ValueError(f"Magnet constant must be positive, got {tesla_per_amp}.")
        self._magnet_constant = tesla_per_amp

    def set_limits(self, limits: MagnetLimits) -> None:
        """Set software limits used by higher-level sequence logic.

        Args:
            limits (MagnetLimits):
                Limit configuration to cache for runtime checks.
        """
        self._limits = limits

    def ramp_to_target(self) -> None:
        """Start ramping to the current programmed target."""
        self.write("A1")

    def ramp_to_current(self, current: float, *, wait: bool = False) -> None:
        """Program current target and ramp.

        Args:
            current (float):
                Target current in amps.

        Keyword Parameters:
            wait (bool):
                When ``True``, block until ramp completes.
        """
        self.set_target_current(current)
        self.ramp_to_target()
        if wait:
            self._wait_for_ramp_complete()

    def ramp_to_field(self, field: float, *, wait: bool = False) -> None:
        """Program field target and ramp.

        Args:
            field (float):
                Target field in tesla.

        Keyword Parameters:
            wait (bool):
                When ``True``, block until ramp completes.
        """
        self.set_target_field(field)
        self.ramp_to_target()
        if wait:
            self._wait_for_ramp_complete()

    def pause_ramp(self) -> None:
        """Pause an active ramp."""
        self.write("A0")

    def hold(self) -> None:
        """Hold the present output without changing field."""
        self.write("A0")

    def go_to_zero(self) -> None:
        """Ramp the supply output to zero."""
        self.write("A2")

    def abort_ramp(self) -> None:
        """Abort ramping immediately by clamping the output."""
        self.write("A3")

    def heater_on(self) -> None:
        """Enable the persistent switch heater."""
        self.write("H1")

    @property
    def heater_warmup_seconds(self) -> float:
        """Return the switch opening delay specified in the IPS120 handbook."""
        return 15.0

    def heater_off(self) -> None:
        """Disable the persistent switch heater."""
        self.write("H0")

    def return_to_local(self) -> None:
        """Return the IPS120 to front-panel local mode."""
        self.write("C0")

    def _wait_for_ramp_complete(self, *, timeout: float = 600.0, poll_period: float = 0.25) -> None:
        """Wait for ramp to reach a terminal or inactive state, timing out if unsuccessful.

        Keyword Parameters:
            timeout (float):
                Maximum wait time in seconds before aborting.
            poll_period (float):
                Delay between status polls in seconds.

        Raises:
            TimeoutError:
                If the ramp does not reach a terminal state before *timeout*.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.status.state
            if state in _TERMINAL_RAMP_STATES:
                return
            if state not in _ACTIVE_RAMP_STATES:
                return
            time.sleep(poll_period)
        raise TimeoutError("Timed out waiting for Oxford IPS120 ramp to complete.")

    @staticmethod
    def _decode_heater_state(value: int | None) -> HeaterState:
        """Convert the IPS120 H-token into a shared heater state."""
        if value is None:
            return HeaterState.UNKNOWN
        return {
            0: HeaterState.OFF,
            1: HeaterState.ON,
            2: HeaterState.OFF,
            5: HeaterState.FAULT,
            8: HeaterState.NOT_FITTED,
        }.get(value, HeaterState.UNKNOWN)

    def _set_safe_remote_mode(self) -> None:
        """Select remote control without locking out the front panel."""
        self.write("C1")
