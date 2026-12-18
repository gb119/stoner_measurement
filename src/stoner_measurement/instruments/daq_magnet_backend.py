"""Compatibility imports for the DAQ magnet extension."""

from functools import partial

from stoner_measurement.core.externalised_controllers import daq_magnet_compat_attr

__getattr__ = partial(daq_magnet_compat_attr, "instruments.backend")
