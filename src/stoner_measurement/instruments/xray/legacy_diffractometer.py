"""Compatibility imports for the optional X-ray diffractometer extension."""

from functools import partial

from stoner_measurement.core.externalised_controllers import xray_compat_attr

__getattr__ = partial(xray_compat_attr, "instruments.legacy_diffractometer")
