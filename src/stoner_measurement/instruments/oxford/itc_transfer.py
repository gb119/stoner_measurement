"""Oxford controller operations used by the ITC503 migration utility."""

from __future__ import annotations

import math
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

from stoner_measurement.instruments.base_instrument import BaseInstrument
from stoner_measurement.instruments.errors import InstrumentError
from stoner_measurement.instruments.oxford.mercury_itc import OxfordMercuryTemperatureController
from stoner_measurement.instruments.oxford.temperature_controllers import OxfordITC503
from stoner_measurement.instruments.protocol.mercury import MercuryProtocol
from stoner_measurement.instruments.transport import SerialTransport

TRANSFER_ERRORS = (InstrumentError, OSError, ValueError)
REGISTER_NAMES = (
    "setpoint",
    "sensor_a",
    "sensor_b",
    "sensor_c",
    "temperature_error",
    "heater_percent_of_voltage_limit",
    "heater_output_v_approx",
    "gas_output",
    "p_temperature_band",
    "i_min",
    "d_min",
    "sensor_a_frequency_div_4",
    "sensor_b_frequency_div_4",
    "sensor_c_frequency_div_4",
)
GAS_NAMES = (
    "valve_gearing",
    "target_table_and_features",
    "gas_flow_scaling",
    "temperature_error_sensitivity",
    "heater_voltage_error_sensitivity",
    "minimum_valve_percent",
)


class ITC503SnapshotReader(OxfordITC503):
    """Read ITC503 registers and specialist tables in native display units."""

    def confirm_identity(self) -> str:
        """Verify the model without switching the ITC503 to remote control."""
        return BaseInstrument.confirm_identity(self)

    def _number(self, command: str) -> float:
        """Read a finite number from a source register or specialist table."""
        result = self._query_float(command)
        if not math.isfinite(result):
            raise ValueError(f"Non-finite reply for {command}.")
        return result

    @contextmanager
    def _table_pointers(self):
        """Hold both table selectors until the read completes and clear them."""
        with self._lock:
            try:
                yield
            finally:
                try:
                    self.write("x0")
                finally:
                    self.write("y0")

    def _read_table(self, command, count, columns, read):
        """Read each addressed cell independently and retain partial tables."""
        table = []
        with self._table_pointers():
            for index in range(1, count + 1):
                if not read(f"{command}[{index}].x", lambda: self._select(f"x{index}")):
                    break
                row = {"row": index}
                for column, name in enumerate(columns, 1):

                    def cell():
                        if len(columns) > 1:
                            self.write(f"y{column}")
                        return self._number(command)

                    row[name] = read(f"{command}[{index}].{name}", cell)
                table.append(row)
                if all(row[name] is None for name in columns):
                    break
        return table

    def _select(self, command):
        """Set a selector and report successful acknowledgement."""
        self.write(command)
        return True

    def snapshot(self, *, include_ram: bool = False) -> dict:
        """Collect the readable operational, specialist and optional RAM data."""
        errors = {}

        def read(label, operation: Callable):
            try:
                return operation()
            except TRANSFER_ERRORS as error:
                errors[label] = str(error)
                return None

        with self._lock:
            result = {
                "identity": self.identify(),
                "status": read("initial X", self._read_status_tokens),
            }
            result["registers"] = {
                name: read(f"R{index}", lambda: self._number(f"R{index}"))
                for index, name in enumerate(REGISTER_NAMES)
            }
            for key, command, count, columns in (
                (
                    "auto_pid_table",
                    "q",
                    self._PID_TABLE_ROWS,
                    ("upper_temperature", "p", "i_min", "d_min"),
                ),
                ("sweep_table", "r", 16, ("target_temperature", "ramp_min", "hold_min")),
                ("custom_target_heater_table", "t", 64, ("native_value",)),
                ("gas_configuration", "d", len(GAS_NAMES), ("native_value",)),
            ):
                result[key] = read(key, lambda: self._read_table(command, count, columns, read))
            result["gas_configuration"] = {
                GAS_NAMES[row["row"] - 1]: row["native_value"]
                for row in result["gas_configuration"] or ()
            }
            if result["status"] is not None and result["status"]["A"] & 2:
                result["gas_diagnostics"] = {
                    name: read(command, lambda: self._number(command))
                    for command, name in (
                        ("m", "status_bits"),
                        ("n", "target_heater_v"),
                        ("o", "valve_scaling"),
                    )
                }
            result["status_after"] = read("final X", self._read_status_tokens)
            if include_ram:
                result["ram_dump_z8"] = read("Z8", self.dump_ram)
        result["read_errors"] = errors
        return result

    def dump_ram(self) -> bytes:
        """Archive the documented 8 KiB serial Z8 dump and re-lock system commands."""
        transport = self.transport
        if not isinstance(transport, SerialTransport):
            raise ValueError("Z8 is supported here only over a direct ITC503 serial connection.")
        timeout = transport.timeout
        with self._lock:
            try:
                self.write("U9999")
                transport.timeout = max(timeout, 15)
                transport.set_protocol(None)
                transport.write(self.protocol.format_query("Z8"))
                response = transport.read(8195)
                if len(response) < 8192:
                    raise ValueError(
                        f"Expected an 8192-byte Z8 payload; received {len(response)} bytes."
                    )
                # Retain the complete wire reply, including any firmware-specific framing.
                return response
            finally:
                transport.set_protocol(self.protocol)
                transport.timeout = timeout
                transport.flush()
                self.write("U0")


@dataclass(frozen=True)
class MercurySetting:
    """A native setting and the unit expected in its numeric readback."""

    path: str
    value: str | float
    unit: str = ""


class _MercuryTransferProtocol(MercuryProtocol):
    """Use direct GPIB reads for the native Mercury command set."""

    gpib_use_mav = False
    status_error_mask = None


class MercuryTransferController(OxfordMercuryTemperatureController):
    """Use native Mercury paths for settings beyond the common loop API."""

    def __init__(self, transport):
        """Use the native protocol for all supported migration transports."""
        super().__init__(transport, _MercuryTransferProtocol())

    def available_loops(self) -> dict:
        """List sensor UIDs with their discovered heater and auxiliary boards."""
        return {
            self._sensors[channel]: {
                "heater": self._heaters[loop],
                "auxiliary": self._auxiliary_by_sensor.get(channel),
            }
            for loop, channel in self._loops.items()
        }

    def transfer_paths(self, sensor_uid: str) -> dict[str, str | None]:
        """Resolve validated Mercury paths for the selected sensor and boards."""
        loops = self.available_loops()
        if sensor_uid not in loops:
            raise ValueError(
                f"No paired Mercury heater for {sensor_uid!r}. Available pairs: {loops}"
            )
        pair = loops[sensor_uid]
        return {
            "loop": f"DEV:{sensor_uid}:TEMP:LOOP",
            "heater": f"DEV:{pair['heater']}:HTR",
            "auxiliary": f"DEV:{pair['auxiliary']}:AUX" if pair["auxiliary"] else None,
        }

    def read_setting(self, path: str, unit: str | None = None) -> str | float:
        """Read a native path as text or as a number in the requested unit."""
        reply = self._read(path)
        return reply if unit is None else self._number(reply, unit)

    def apply_setting(self, setting: MercurySetting) -> str | float:
        """Write one setting and verify readback before allowing another write."""
        with self._lock:
            self._set(setting.path, setting.value)
            unit = None if isinstance(setting.value, str) else setting.unit
            actual = self.read_setting(setting.path, unit)
            if unit is None:
                matches = actual == setting.value
            else:
                matches = math.isclose(actual, setting.value, abs_tol=0.001, rel_tol=1e-6)
            if not matches:
                raise ValueError(
                    f"{setting.path} read back {actual!r}; requested {setting.value!r}."
                )
            return actual

    def flow_mode(self, automatic: bool) -> str:
        """Return the FAUT token for the discovered Mercury firmware."""
        if self._firmware and self._firmware <= (1, 0, 11):
            return "Auto" if automatic else "Manual"
        return "ON" if automatic else "OFF"
