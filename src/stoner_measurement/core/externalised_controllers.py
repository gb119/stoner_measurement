"""Compatibility for controllers that previously shipped with core."""

from importlib import import_module

EXTERNALISED_CONTROLLERS = {
    "motor_position": ("stoner_measurement.motor", "stoner-measurement-motor"),
    "pressure": ("stoner_measurement.pressure", "stoner-measurement-pressure"),
    "xray": ("stoner_measurement.xray", "stoner-measurement-xray"),
}
EXTENSION_DISTRIBUTIONS = {
    **dict(EXTERNALISED_CONTROLLERS.values()),
    "stoner_measurement.daq_magnet": "stoner-measurement-daq-magnet",
}
_EXTENSION_MODULES = {
    name.replace("-", "_"): name for name in EXTENSION_DISTRIBUTIONS.values()
}


def missing_provider_message(provider_id: str) -> str:
    """Include the extension package name for an extracted provider."""
    message = f"provider {provider_id!r} is unavailable"
    if distribution := EXTENSION_DISTRIBUTIONS.get(provider_id):
        message += f". Install or repair {distribution} in the Stoner Measurement environment."
    return message


def import_with_extension_hint(module: str):
    """Load a module and name the extension when a saved plugin needs it."""
    try:
        return import_module(module)
    except ModuleNotFoundError as exc:
        distribution = _EXTENSION_MODULES.get(exc.name or "")
        if distribution is None:
            raise
        raise ModuleNotFoundError(
            f"Install {distribution} in the Stoner Measurement environment to load {module!r}.",
            name=exc.name,
        ) from exc


def extension_compat_attr(module: str, name: str):
    """Resolve a historical extension import only when the caller requests it."""
    if name.startswith("__"):
        raise AttributeError(name)
    return getattr(import_with_extension_hint(module), name)


def xray_compat_attr(module: str, name: str):
    """Resolve a historical X-ray import only when the caller requests it."""
    return extension_compat_attr(f"stoner_measurement_xray.{module}", name)


def daq_magnet_compat_attr(module: str, name: str):
    """Resolve a historical DAQ magnet import only when requested."""
    return extension_compat_attr(f"stoner_measurement_daq_magnet.{module}", name)


def motor_compat_attr(module: str, name: str):
    """Resolve a historical motor controller import only when requested."""
    return extension_compat_attr(f"stoner_measurement_motor.{module}", name)
