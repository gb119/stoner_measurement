"""Compatibility imports for the optional pressure and mass-flow extension."""

from functools import partial

from stoner_measurement.core.externalised_controllers import extension_compat_attr

__getattr__ = partial(extension_compat_attr, "stoner_measurement_pressure.instruments.leybold_protocol")
