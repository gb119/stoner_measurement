"""Data-model types for the magnet controller engine.

Defines the published data structures used to communicate state between the
:class:`~stoner_measurement.magnet_control.engine.MagnetControllerEngine`
and its subscribers (UI panels, sequence plugins, monitoring plugins).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from stoner_measurement.instruments.magnet_controller import (
        HeaterState,
        MagnetState,
    )


class MagnetEngineStatus(Enum):
    """Operational status of the :class:`~stoner_measurement.magnet_control.engine.MagnetControllerEngine`.

    Attributes:
        STOPPED:
            The engine has not been started or has been shut down.
        DISCONNECTED:
            The engine is running but no instrument is connected.
        CONNECTED:
            An instrument is connected but polling has not yet started.
        POLLING:
            The engine is actively polling the instrument and publishing data.
        ERROR:
            A hardware or communication error has been detected.
    """

    STOPPED = "stopped"
    DISCONNECTED = "disconnected"
    CONNECTED = "connected"
    POLLING = "polling"
    ERROR = "error"


@dataclass
class MagnetReading:
    """A timestamped snapshot of a single magnet status reading.

    Attributes:
        timestamp (datetime):
            UTC timestamp of when the reading was taken.
        field (float | None):
            Magnetic field in tesla, or ``None`` if not available.
        current (float):
            Output current in amps.
        voltage (float | None):
            Output voltage in volts, or ``None`` if not available.
        heater_on (bool | None):
            ``True`` when the persistent switch heater is energised,
            ``False`` when it is off, or ``None`` if absent or unknown.
        heater_state (HeaterState | None):
            Rich heater state including transition states.
        state (MagnetState):
            Current operational state of the magnet supply.
        persistent_current (float | None):
            Persistent-mode trapped current in amps, if known.
        persistent_field (float | None):
            Field trapped when entering persistent mode, if known.
        persistent (bool):
            ``True`` when the controller reports a trapped persistent field.
        at_target (bool):
            ``True`` when the output has reached the programmed target.
        quench_detected (bool):
            ``True`` when the controller reports a quench condition.
        field_rate (float):
            Estimated rate of change of the field in tesla per minute.
            Defaults to ``0.0`` until enough readings have accumulated.

    Examples:
        >>> from datetime import UTC, datetime
        >>> from stoner_measurement.instruments.magnet_controller import MagnetState
        >>> from stoner_measurement.magnet_control.types import MagnetReading
        >>> r = MagnetReading(
        ...     timestamp=datetime.now(tz=UTC),
        ...     field=1.0,
        ...     current=10.0,
        ...     voltage=0.5,
        ...     heater_on=True,
        ...     state=MagnetState.AT_TARGET,
        ...     at_target=True,
        ... )
        >>> r.field_rate
        0.0
    """

    timestamp: datetime
    field: float | None
    current: float
    voltage: float | None
    heater_on: bool | None
    state: MagnetState
    at_target: bool
    heater_state: HeaterState | None = None
    persistent_current: float | None = None
    persistent_field: float | None = None
    persistent: bool = False
    quench_detected: bool = False
    field_rate: float = 0.0


@dataclass
class MagnetEngineState:
    """A consolidated snapshot of the complete magnet controller engine state.

    Published by the engine after each polling cycle.

    Attributes:
        reading (MagnetReading | None):
            Latest reading from the magnet supply, or ``None`` if not yet
            available.
        target_field (float | None):
            Currently programmed target field in tesla, or ``None`` if
            unknown.
        target_current (float | None):
            Currently programmed target current in amps, or ``None`` if
            unknown.
        ramp_rate_field (float | None):
            Current field ramp rate in tesla per minute, or ``None`` if
            unknown.
        ramp_rate_current (float | None):
            Current current ramp rate in amps per minute, or ``None`` if
            unknown.
        magnet_constant (float | None):
            Magnet constant in tesla per amp, or ``None`` if not configured.
        at_target (bool):
            ``True`` when the current field is within the configured target
            tolerance.
        stable (bool):
            ``True`` when the field has remained at target for the configured
            stability window with an acceptably low rate of change.
        engine_status (MagnetEngineStatus):
            Current operational status of the engine.
        stability_diagnostics (MagnetStabilityDiagnostics | None):
            Latest field error, drift and ranges for the active stability window.

    Examples:
        >>> from stoner_measurement.magnet_control.types import (
        ...     MagnetEngineState, MagnetEngineStatus,
        ... )
        >>> state = MagnetEngineState(engine_status=MagnetEngineStatus.DISCONNECTED)
        >>> state.reading is None
        True
        >>> state.at_target
        False
    """

    reading: MagnetReading | None = None
    target_field: float | None = None
    target_current: float | None = None
    ramp_rate_field: float | None = None
    ramp_rate_current: float | None = None
    magnet_constant: float | None = None
    at_target: bool = False
    stable: bool = False
    engine_status: MagnetEngineStatus = field(default=MagnetEngineStatus.DISCONNECTED)
    stability_diagnostics: MagnetStabilityDiagnostics | None = None


@dataclass(frozen=True)
class MagnetStabilityBand:
    """Criteria for a range of absolute target fields.

    Attributes:
        max_field_t (float): Inclusive upper limit for the target magnitude in tesla.
        tolerance_t (float): Maximum deviation from the target in tesla.
        min_rate (float): Maximum absolute field drift in tesla per minute.
        window_s (float): Minimum time within the field tolerance in seconds.
    """

    max_field_t: float = 1.0
    tolerance_t: float = 0.001
    min_rate: float = 0.0001
    window_s: float = 10.0

    def __post_init__(self) -> None:
        for label, value in (
            ("Maximum absolute field", self.max_field_t),
            ("Tolerance", self.tolerance_t),
            ("Maximum drift rate", self.min_rate),
            ("Window", self.window_s),
        ):
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{label} must be finite and non-negative.")


@dataclass(frozen=True)
class MagnetStabilityDiagnostics:
    """Live values and extrema within the active field stability window.

    Attributes:
        band (MagnetStabilityBand): Active tolerance, drift limit and window.
        field_error_t (float): Measured field minus target field in tesla.
        min_field_error_t (float): Lowest signed field error in the window in tesla.
        max_field_error_t (float): Highest signed field error in the window in tesla.
        field_rate_t_per_min (float): Latest estimated drift in tesla per minute.
        min_field_rate_t_per_min (float): Lowest drift estimate in the window.
        max_field_rate_t_per_min (float): Highest drift estimate in the window.
        within_tolerance_s (float | None): Continuous time inside the stability
            tolerance in seconds, or ``None`` while outside tolerance.
    """

    band: MagnetStabilityBand
    field_error_t: float
    min_field_error_t: float
    max_field_error_t: float
    field_rate_t_per_min: float
    min_field_rate_t_per_min: float
    max_field_rate_t_per_min: float
    within_tolerance_s: float | None = None

    @property
    def drift_within_limit(self) -> bool:
        """Return whether the magnitude of the estimated drift is below the limit."""
        return abs(self.field_rate_t_per_min) < self.band.min_rate

    @property
    def settling_window_met(self) -> bool:
        """Return whether the field has stayed within tolerance for the full window."""
        return self.within_tolerance_s is not None and self.within_tolerance_s >= self.band.window_s


@dataclass
class MagnetStabilityConfig:
    """Ordered criteria and holdoff for magnet field stability.

    Attributes:
        tolerance_t (float):
            Legacy field tolerance in tesla, used for the default band and the
            persistent-switch field-matching check. Defaults to ``0.001``.
        window_s (float):
            Default band window in seconds, initially ``10.0``.
        min_rate (float):
            Default band drift limit in tesla per minute, initially ``0.0001``.
        unstable_holdoff_s (float):
            Delay before clearing an established stable flag in seconds,
            initially ``2.0``.
        bands (tuple[MagnetStabilityBand, ...]):
            Table in priority order. The first matching upper limit applies.
            The last band also covers higher targets.

    Examples:
        >>> from stoner_measurement.magnet_control.types import MagnetStabilityConfig
        >>> cfg = MagnetStabilityConfig()
        >>> cfg.tolerance_t
        0.001
        >>> cfg.window_s
        10.0
        >>> cfg.min_rate
        0.0001
    """

    tolerance_t: float = 0.001
    window_s: float = 10.0
    min_rate: float = 0.0001
    unstable_holdoff_s: float = 2.0
    bands: tuple[MagnetStabilityBand, ...] = ()

    def __post_init__(self) -> None:
        if not math.isfinite(self.unstable_holdoff_s) or self.unstable_holdoff_s < 0:
            raise ValueError("Unstable holdoff must be finite and non-negative.")
        self.bands = tuple(self.bands) or (
            MagnetStabilityBand(
                tolerance_t=self.tolerance_t, min_rate=self.min_rate, window_s=self.window_s
            ),
        )

    def band_for_target(self, target_field: float) -> MagnetStabilityBand:
        """Return the first matching band for the absolute target in tesla."""
        magnitude = abs(target_field)
        for band in self.bands:
            if magnitude <= band.max_field_t:
                return band
        return self.bands[-1]
