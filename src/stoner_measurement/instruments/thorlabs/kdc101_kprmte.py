"""Compatibility imports for Thorlabs drivers in the motor extension."""

from functools import partial

from stoner_measurement.core.externalised_controllers import motor_compat_attr

__getattr__ = partial(motor_compat_attr, "instruments.thorlabs.kdc101_kprmte")
