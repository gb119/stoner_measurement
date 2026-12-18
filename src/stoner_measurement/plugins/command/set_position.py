"""Compatibility import for the optional motor controller extension."""

from functools import partial

from stoner_measurement.core.externalised_controllers import motor_compat_attr

__getattr__ = partial(motor_compat_attr, "plugins.set_position")
