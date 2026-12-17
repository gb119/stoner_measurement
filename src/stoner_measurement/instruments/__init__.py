"""Instrument driver framework for stoner_measurement.

Provides a two-layer composition architecture for communicating with
laboratory instruments:

**Transport layer** (physical byte-level I/O):

* :class:`~stoner_measurement.instruments.transport.BaseTransport` — abstract base
* :class:`~stoner_measurement.instruments.transport.SerialTransport` — RS-232/RS-485 via pyserial
* :class:`~stoner_measurement.instruments.transport.EthernetTransport` — TCP/IP socket
* :class:`~stoner_measurement.instruments.transport.GpibTransport` — GPIB/IEEE-488 via PyVISA
* :class:`~stoner_measurement.instruments.transport.NullTransport` — loopback for testing

**Protocol layer** (command formatting and response parsing):

* :class:`~stoner_measurement.instruments.protocol.BaseProtocol` — abstract base
* :class:`~stoner_measurement.instruments.protocol.ScpiProtocol` — SCPI / IEEE 488.2
* :class:`~stoner_measurement.instruments.protocol.OxfordProtocol` — Oxford Instruments CR protocol
* :class:`~stoner_measurement.instruments.protocol.LakeshoreProtocol` — Lakeshore CRLF ASCII

**Instrument hierarchy**:

* :class:`~stoner_measurement.instruments.base_instrument.BaseInstrument` — holds transport + protocol
* :class:`~stoner_measurement.instruments.temperature_controller.TemperatureController` — abstract type
* :class:`~stoner_measurement.instruments.magnet_controller.MagnetController` — abstract type
* :class:`~stoner_measurement.instruments.source_meter.SourceMeter` — abstract type
* :class:`~stoner_measurement.instruments.current_source.CurrentSource` — abstract type
* :class:`~stoner_measurement.instruments.lockin_amplifier.LockInAmplifier` — abstract type
* :class:`~stoner_measurement.instruments.motor_controller.MotorController` — abstract type
* :class:`~stoner_measurement.instruments.dmm.DigitalMultimeter` — abstract type
* :class:`~stoner_measurement.instruments.electrometer.Electrometer` — abstract type
* :class:`~stoner_measurement.instruments.nanovoltmeter.Nanovoltmeter` — abstract type
* :class:`~stoner_measurement.instruments.network_analyser.NetworkAnalyser` — abstract type
* :class:`~stoner_measurement.instruments.eurotherm.Eurotherm2000Series` — concrete temperature controller
* :class:`~stoner_measurement.instruments.eurotherm.Eurotherm3200Series` — concrete temperature controller
* :class:`~stoner_measurement.instruments.keithley.Keithley2000` — concrete DMM driver
* :class:`~stoner_measurement.instruments.keithley.Keithley2700` — concrete DMM driver
* :class:`~stoner_measurement.instruments.keithley.Keithley2182A` — concrete nanovoltmeter driver
* :class:`~stoner_measurement.instruments.keithley.Keithley182` — concrete nanovoltmeter driver
* :class:`~stoner_measurement.instruments.keithley.Keithley2400` — concrete SMU driver
* :class:`~stoner_measurement.instruments.keithley.Keithley2410` — concrete SMU driver
* :class:`~stoner_measurement.instruments.keithley.Keithley2450` — concrete SMU driver
* :class:`~stoner_measurement.instruments.keithley.Keithley6221` — concrete current-source driver
* :class:`~stoner_measurement.instruments.keithley.Keithley6485` — concrete picoammeter driver
* :class:`~stoner_measurement.instruments.keithley.Keithley6514` — concrete electrometer driver
* :class:`~stoner_measurement.instruments.keithley.Keithley6517` — concrete electrometer driver
* :class:`~stoner_measurement.instruments.lakeshore.LakeshoreM81CurrentSource` — concrete current-source driver
* :class:`~stoner_measurement.instruments.oxford.OxfordIPS120` — concrete magnet supply driver
* :class:`~stoner_measurement.instruments.oxford.OxfordMercuryIPS` — concrete magnet supply driver
* :class:`~stoner_measurement.instruments.srs.SRS830` — concrete lock-in amplifier driver
* :class:`~stoner_measurement.instruments.lakeshore.LakeshoreM81LockIn` —
  concrete lock-in amplifier driver
* :class:`~stoner_measurement.instruments.thorlabs.ThorlabsHDR50` — concrete motor driver
* :class:`~stoner_measurement.instruments.simulated.SimulatedTemperatureController` —
  concrete simulated temperature controller
* :class:`~stoner_measurement.instruments.simulated.SimulatedMagnetController` — concrete simulated magnet controller
* :class:`~stoner_measurement.instruments.simulated.SimulatedMotorController` — concrete simulated motor controller
* :class:`~stoner_measurement.instruments.thorlabs.ThorlabsKDC101KPRMTE` — concrete motor driver
* :class:`~stoner_measurement.instruments.agilent.AgilentE5062A` — concrete ENA driver
* :class:`~stoner_measurement.instruments.agilent.AgilentN5222A` — concrete PNA driver
"""

from stoner_measurement.instruments.agilent import AgilentE5062A, AgilentN5222A
from stoner_measurement.instruments.base_instrument import BaseInstrument
from stoner_measurement.instruments.current_source import (
    CurrentSource,
    CurrentSourceCapabilities,
    CurrentSweepConfiguration,
    CurrentSweepSpacing,
    CurrentWaveform,
    PulsedSweepConfiguration,
)
from stoner_measurement.instruments.dmm import (
    DigitalMultimeter,
    DmmCapabilities,
    DmmFunction,
    DmmTriggerSource,
)
from stoner_measurement.instruments.driver_manager import InstrumentDriverManager
from stoner_measurement.instruments.electrometer import (
    Electrometer,
    ElectrometerCapabilities,
    ElectrometerDataFormat,
    ElectrometerFunction,
    ElectrometerTriggerConfiguration,
    ElectrometerTriggerSource,
)
from stoner_measurement.instruments.errors import InstrumentError
from stoner_measurement.instruments.eurotherm import (
    Eurotherm32h8,
    Eurotherm2000Series,
    Eurotherm3200Series,
)
from stoner_measurement.instruments.lockin_amplifier import (
    LockInAmplifier,
    LockInAmplifierCapabilities,
    LockInExpandFactor,
    LockInInputCoupling,
    LockInInputShielding,
    LockInInputSource,
    LockInLineFilter,
    LockInOutputChannel,
    LockInReferenceSource,
    LockInReserveMode,
)
from stoner_measurement.instruments.magnet_controller import (
    KepcoBOPGL,
    MagnetController,
    MagnetLimits,
    MagnetState,
    MagnetStatus,
)
from stoner_measurement.instruments.motor_controller import (
    Motor,
    MotorController,
    MotorStatus,
)
from stoner_measurement.instruments.nanovoltmeter import (
    Nanovoltmeter,
    NanovoltmeterCapabilities,
    NanovoltmeterFunction,
    NanovoltmeterTriggerSource,
)
from stoner_measurement.instruments.network_analyser import (
    ByteOrder,
    DataEncoding,
    NetworkAnalyser,
    NetworkAnalyserCapabilities,
    NetworkAnalyserTriggerSource,
    NetworkSweep,
    NetworkTraceData,
    SweepConfiguration,
    SweepType,
    TraceFormat,
)
from stoner_measurement.instruments.simulated import (
    SimulatedMagnetController,
    SimulatedMotorController,
    SimulatedTemperatureController,
)
from stoner_measurement.instruments.source_meter import (
    MeasureFunction,
    SourceMeter,
    SourceMeterCapabilities,
    SourceMode,
    SourceSweepConfiguration,
    SweepSpacing,
    TriggerModelConfiguration,
    TriggerSource,
)
from stoner_measurement.instruments.temperature_controller import (
    AlarmState,
    ControllerCapabilities,
    ControlMode,
    InputChannelSettings,
    LoopStatus,
    PIDParameters,
    RampState,
    SensorStatus,
    TemperatureController,
    TemperatureReading,
    TemperatureStatus,
    ZoneEntry,
)
from stoner_measurement.instruments.thorlabs import ThorlabsHDR50, ThorlabsKDC101KPRMTE

__all__ = [
    "AgilentE5062A",
    "AgilentN5222A",
    "AlarmState",
    "BaseInstrument",
    "ByteOrder",
    "ControllerCapabilities",
    "ControlMode",
    "CurrentSource",
    "CurrentSourceCapabilities",
    "CurrentSweepConfiguration",
    "CurrentSweepSpacing",
    "CurrentWaveform",
    "DigitalMultimeter",
    "DataEncoding",
    "DmmCapabilities",
    "DmmFunction",
    "DmmTriggerSource",
    "Electrometer",
    "ElectrometerCapabilities",
    "ElectrometerDataFormat",
    "ElectrometerFunction",
    "ElectrometerTriggerConfiguration",
    "ElectrometerTriggerSource",
    "Eurotherm2000Series",
    "Eurotherm3200Series",
    "Eurotherm32h8",
    "InstrumentDriverManager",
    "InstrumentError",
    "LockInAmplifier",
    "LockInAmplifierCapabilities",
    "LockInExpandFactor",
    "LockInInputCoupling",
    "LockInInputShielding",
    "LockInInputSource",
    "LockInLineFilter",
    "LockInOutputChannel",
    "LockInReferenceSource",
    "LockInReserveMode",
    "LoopStatus",
    "KepcoBOPGL",
    "MagnetController",
    "MagnetLimits",
    "MagnetState",
    "MagnetStatus",
    "Motor",
    "MotorController",
    "MotorStatus",
    "InputChannelSettings",
    "MeasureFunction",
    "Nanovoltmeter",
    "NanovoltmeterCapabilities",
    "NanovoltmeterFunction",
    "NanovoltmeterTriggerSource",
    "NetworkAnalyser",
    "NetworkAnalyserCapabilities",
    "NetworkAnalyserTriggerSource",
    "NetworkSweep",
    "NetworkTraceData",
    "PIDParameters",
    "PulsedSweepConfiguration",
    "RampState",
    "SensorStatus",
    "SourceMeter",
    "SimulatedMagnetController",
    "SimulatedMotorController",
    "SimulatedTemperatureController",
    "SourceMeterCapabilities",
    "SourceMode",
    "SourceSweepConfiguration",
    "SweepConfiguration",
    "SweepSpacing",
    "SweepType",
    "ThorlabsHDR50",
    "ThorlabsKDC101KPRMTE",
    "TemperatureController",
    "TemperatureReading",
    "TemperatureStatus",
    "TraceFormat",
    "TriggerModelConfiguration",
    "TriggerSource",
    "ZoneEntry",
]


_XRAY_EXPORTS = {
    "DiffractometerMechanics": "instruments",
    "LegacyXrayDiffractometer": "instruments",
    "SimulatedXrayDiffractometer": "instruments",
    "XrayDiffractometer": "instruments",
    "XraySnapshot": "instruments",
}


_PRESSURE_EXPORTS = {
    "LeyboldCenterThree": "stoner_measurement_pressure.instruments.leybold",
    "LeyboldDisplayThree": "stoner_measurement_pressure.instruments.leybold",
    "MassFlowController": "stoner_measurement_pressure.instruments.mass_flow",
    "MassFlowControllerCapabilities": "stoner_measurement_pressure.instruments.mass_flow",
    "MKSPR4000BS": "stoner_measurement_pressure.instruments.mks",
    "MKSPSR1A": "stoner_measurement_pressure.instruments.mks",
    "MKSPSR4A": "stoner_measurement_pressure.instruments.mks",
    "PressureControllerCapabilities": "stoner_measurement_pressure.instruments.pressure",
    "PressureGaugeController": "stoner_measurement_pressure.instruments.pressure",
    "PressureReading": "stoner_measurement_pressure.instruments.pressure",
    "PressureRelayState": "stoner_measurement_pressure.instruments.pressure",
    "PressureSetpoint": "stoner_measurement_pressure.instruments.pressure",
    "PressureStatus": "stoner_measurement_pressure.instruments.pressure",
    "PressureUnit": "stoner_measurement_pressure.instruments.pressure",
    "SimulatedMassFlowController": "stoner_measurement_pressure.instruments.simulated",
    "SimulatedPressureGaugeController": "stoner_measurement_pressure.instruments.simulated",
}


def __getattr__(name: str):
    if name in _PRESSURE_EXPORTS:
        from stoner_measurement.core.externalised_controllers import extension_compat_attr

        return extension_compat_attr(_PRESSURE_EXPORTS[name], name)
    if name in _XRAY_EXPORTS:
        from stoner_measurement.core.externalised_controllers import xray_compat_attr

        return xray_compat_attr(_XRAY_EXPORTS[name], name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
