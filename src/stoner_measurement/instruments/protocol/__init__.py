"""Protocol layer classes for instrument communications.

Provides an abstract :class:`BaseProtocol` interface and concrete
implementations for SCPI (:class:`ScpiProtocol`), Oxford Instruments
carriage-return-terminated (:class:`OxfordProtocol`), and Lakeshore
simple-ASCII (:class:`LakeshoreProtocol`) protocols.
"""

from stoner_measurement.instruments.protocol.base import BaseProtocol
from stoner_measurement.instruments.protocol.ieee488 import parse_ieee_block
from stoner_measurement.instruments.protocol.lakeshore import LakeshoreProtocol
from stoner_measurement.instruments.protocol.modbus import ModbusRtuProtocol
from stoner_measurement.instruments.protocol.oxford import OxfordProtocol
from stoner_measurement.instruments.protocol.scpi import ScpiProtocol
from stoner_measurement.instruments.protocol.signal_recovery import SignalRecoveryProtocol

__all__ = [
    "BaseProtocol",
    "parse_ieee_block",
    "LakeshoreProtocol",
    "ModbusRtuProtocol",
    "OxfordProtocol",
    "ScpiProtocol",
    "SignalRecoveryProtocol",
]


_PRESSURE_EXPORTS = {
    "LeyboldCenterProtocol": "stoner_measurement_pressure.instruments.leybold_protocol",
    "MKSPR4000Protocol": "stoner_measurement_pressure.instruments.mks_protocol",
    "MKSPSRProtocol": "stoner_measurement_pressure.instruments.mks_protocol",
}


def __getattr__(name: str):
    if name in _PRESSURE_EXPORTS:
        from stoner_measurement.core.externalised_controllers import extension_compat_attr

        return extension_compat_attr(_PRESSURE_EXPORTS[name], name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
