"""Application-level configuration helpers."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from stoner_measurement.config_utils import deep_merge, load_yaml_mapping
from stoner_measurement.core.controller_providers import ControllerInstance, ControllerRegistry
from stoner_measurement.core.externalised_controllers import EXTERNALISED_CONTROLLERS
from stoner_measurement.resources import bundled_resource_path, save_user_yaml, user_config_file
from stoner_measurement.ui.theme import DEFAULT_THEME

APP_CONFIG_FILENAME = "application.yaml"
logger = logging.getLogger(__name__)

KEY_DEFAULT_DATA_DIR = "app/default_data_directory"
KEY_RIG = "app/rig"
KEY_THEME = "app/theme"
KEY_FONT_SIZE = "app/font_size"
KEY_EDITOR_FONT_SIZE = "app/editor_font_size"
KEY_CONSOLE_FONT_SIZE = "app/console_font_size"
KEY_TOOLBAR_ICON_SIZE = "app/toolbar_icon_size"
DEFAULT_FONT_SIZE = 10
DEFAULT_EDITOR_FONT_SIZE = 10
DEFAULT_CONSOLE_FONT_SIZE = 9
DEFAULT_TOOLBAR_ICON_SIZE = 32

FEATURE_DEFINITIONS: tuple[dict[str, str], ...] = (
    {"key": "temperature", "label": "Temperature", "config_key": "features/temperature"},
    {"key": "magnetic_field", "label": "Magnetic field", "config_key": "features/magnetic_field"},
    {"key": "motor_position", "label": "Motor position", "config_key": "features/motor_position"},
    {"key": "pressure", "label": "Pressure", "config_key": "features/pressure"},
    {"key": "xray", "label": "X-ray diffractometer", "config_key": "features/xray"},
)

FEATURE_KEYS: dict[str, str] = {
    entry["key"]: entry["config_key"] for entry in FEATURE_DEFINITIONS
}

DEFAULT_APP_CONFIG: dict[str, Any] = {
    "app": {
        "default_data_directory": "C:/Data/",
        "rig": "",
        "theme": DEFAULT_THEME,
        "font_size": DEFAULT_FONT_SIZE,
        "editor_font_size": DEFAULT_EDITOR_FONT_SIZE,
        "console_font_size": DEFAULT_CONSOLE_FONT_SIZE,
        "toolbar_icon_size": DEFAULT_TOOLBAR_ICON_SIZE,
    },
    "features": {
        entry["key"]: True for entry in FEATURE_DEFINITIONS
    },
}


def app_config_path() -> Path:
    """Return the per-user application configuration path."""
    return user_config_file(APP_CONFIG_FILENAME)


def controller_instances(
    config: Mapping[str, Any], *, include_disabled: bool = False
) -> tuple[ControllerInstance, ...]:
    """Read the configured instances of the selected controller profile."""
    section = config.get("controller_profiles", {})
    if not section:
        return ()
    if not isinstance(section, Mapping) or section.get("version") != 1:
        logger.warning("Unsupported controller profile configuration; expected version 1.")
        return ()
    profile_id = section.get("active")
    profiles = section.get("profiles", {})
    profile = (
        profiles.get(profile_id)
        if isinstance(profiles, Mapping) and isinstance(profile_id, str)
        else None
    )
    if not isinstance(profile, Mapping):
        logger.warning("Controller profile %r is unavailable.", profile_id)
        return ()
    instances = []
    records = profile.get("instances", {})
    if not isinstance(records, Mapping):
        logger.warning("Controller profile %r requires an instance mapping.", profile_id)
        return ()
    for instance_id, record in records.items():
        if not isinstance(instance_id, str) or not isinstance(record, Mapping):
            logger.warning("Invalid controller record %r in profile %r.", instance_id, profile_id)
            continue
        enabled = record.get("enabled", True)
        if not isinstance(enabled, bool):
            logger.warning("Expected a boolean enabled setting for controller %r.", instance_id)
            continue
        if not enabled and not include_disabled:
            continue
        provider_id = record.get("provider_id")
        label = record.get("label", "")
        settings = record.get("settings", {})
        if (
            not isinstance(provider_id, str)
            or not isinstance(label, str)
            or not isinstance(settings, Mapping)
        ):
            logger.warning("Invalid controller configuration for instance %r.", instance_id)
            continue
        instances.append(ControllerInstance(instance_id, provider_id, label, settings, enabled))
    return tuple(instances)


def set_controller_enabled(
    config: dict, profile_id: str, instance_id: str, provider_id: str, enabled: bool
) -> None:
    """Save enablement against the same profile and provider shown in Preferences."""
    section = config.get("controller_profiles")
    if not isinstance(section, dict) or section.get("active") != profile_id:
        return
    record = section.get("profiles", {}).get(profile_id, {}).get("instances", {}).get(instance_id)
    if isinstance(record, dict) and record.get("provider_id") == provider_id:
        record["enabled"] = enabled


def set_controller_instance(
    config: dict, profile_id: str | None, instance: ControllerInstance
) -> str:
    """Save an instance to the active profile, creating a first profile if needed."""
    section = config.get("controller_profiles")
    if not section and profile_id is None:
        profile_id = "default"
        section = {"version": 1, "active": profile_id, "profiles": {profile_id: {}}}
        config["controller_profiles"] = section
    if (
        not isinstance(section, dict) or section.get("version") != 1
        or not isinstance(profile_id, str) or section.get("active") != profile_id
    ):
        raise ValueError("The active controller profile has changed or is invalid.")
    profiles = section.get("profiles")
    profile = profiles.get(profile_id) if isinstance(profiles, dict) else None
    if not isinstance(profile, dict):
        raise ValueError("The active controller profile is unavailable.")
    records = profile.setdefault("instances", {})
    if not isinstance(records, dict):
        raise ValueError("The active controller profile has an invalid instance list.")
    previous = records.get(instance.instance_id)
    if previous is not None and (
        not isinstance(previous, dict) or previous.get("provider_id") != instance.provider_id
    ):
        raise ValueError(f"Controller ID {instance.instance_id!r} is already in use.")
    records[instance.instance_id] = {
        **(previous or {}),
        "provider_id": instance.provider_id,
        "label": instance.label,
        "enabled": instance.enabled,
        "settings": dict(instance.settings),
    }
    return profile_id


def configured_controller_instances(
    config: Mapping[str, Any], registry: ControllerRegistry
) -> tuple[ControllerInstance, ...]:
    """Resolve profiles and the legacy defaults for installed extracted controllers."""
    profile = controller_instances(config, include_disabled=True)
    occupied_ids = {instance.instance_id for instance in profile}
    configured_providers = {instance.provider_id for instance in profile}
    legacy = (
        ControllerInstance(instance_id, provider_id, provider.name)
        for instance_id, (provider_id, _) in EXTERNALISED_CONTROLLERS.items()
        if instance_id not in occupied_ids
        and provider_id not in configured_providers
        and (provider := registry.provider(provider_id)) is not None
        and bool(config.get("features", {}).get(instance_id, True))
    )
    return (*[instance for instance in profile if instance.enabled], *legacy)


def save_controller_settings(
    profile_id: str, instance: ControllerInstance, settings: Mapping[str, Any]
) -> None:
    """Persist a running panel's settings to its original profile and instance."""
    config = load_app_config()
    for current in controller_instances(config, include_disabled=True):
        if current.instance_id == instance.instance_id and current.provider_id == instance.provider_id:
            set_controller_instance(config, profile_id, replace(current, settings=settings))
            save_app_config(config)
            return
    raise ValueError("The controller is no longer in the active profile.")


def load_app_config() -> dict[str, Any]:
    """Load merged bundled and per-user application configuration."""
    bundled = load_yaml_mapping(
        bundled_resource_path("", APP_CONFIG_FILENAME) or Path("__missing__")
    )
    user = load_yaml_mapping(app_config_path())
    return deep_merge(deep_merge(DEFAULT_APP_CONFIG, bundled), user)


def save_app_config(config: dict[str, Any]) -> Path:
    """Persist the application configuration to the per-user override file."""
    return save_user_yaml(APP_CONFIG_FILENAME, config)


def _split_key(key: str) -> tuple[str, ...]:
    return tuple(part for part in key.split("/") if part)


def get_app_config_value(
    key: str,
    default: Any = None,
    *,
    config: dict[str, Any] | None = None,
) -> Any:
    """Return a nested application config value addressed by slash-delimited *key*."""
    current: Any = load_app_config() if config is None else config
    for part in _split_key(key):
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


def set_app_config_value(config: dict[str, Any], key: str, value: Any) -> dict[str, Any]:
    """Set a nested slash-delimited config key in *config*."""
    current: dict[str, Any] = config
    parts = _split_key(key)
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[parts[-1]] = value
    return config


def default_data_directory(*, config: dict[str, Any] | None = None) -> str:
    """Return the configured default data directory."""
    return str(get_app_config_value(KEY_DEFAULT_DATA_DIR, "", config=config) or "").strip()


def rig_setting(*, config: dict[str, Any] | None = None) -> str:
    """Return the local measurement-rig identifier."""
    return str(get_app_config_value(KEY_RIG, "", config=config) or "").strip()


def theme_setting(*, config: dict[str, Any] | None = None) -> str:
    """Return the configured theme name."""
    value = str(get_app_config_value(KEY_THEME, DEFAULT_THEME, config=config) or "").strip().lower()
    return value or DEFAULT_THEME


def _font_size_setting(
    key: str,
    default: int,
    *,
    config: dict[str, Any] | None = None,
) -> int:
    value = get_app_config_value(key, default, config=config)
    try:
        point_size = int(value)
    except (TypeError, ValueError):
        point_size = default
    return max(6, min(48, point_size))


def font_size_setting(*, config: dict[str, Any] | None = None) -> int:
    """Return the configured application UI font size in points."""
    return _font_size_setting(KEY_FONT_SIZE, DEFAULT_FONT_SIZE, config=config)


def editor_font_size_setting(*, config: dict[str, Any] | None = None) -> int:
    """Return the configured code-editor font size in points."""
    return _font_size_setting(
        KEY_EDITOR_FONT_SIZE, DEFAULT_EDITOR_FONT_SIZE, config=config
    )


def console_font_size_setting(*, config: dict[str, Any] | None = None) -> int:
    """Return the configured console font size in points."""
    return _font_size_setting(
        KEY_CONSOLE_FONT_SIZE, DEFAULT_CONSOLE_FONT_SIZE, config=config
    )


def toolbar_icon_size_setting(*, config: dict[str, Any] | None = None) -> int:
    """Return the configured toolbar icon size in logical pixels."""
    value = get_app_config_value(
        KEY_TOOLBAR_ICON_SIZE,
        DEFAULT_TOOLBAR_ICON_SIZE,
        config=config,
    )
    try:
        size = int(value)
    except (TypeError, ValueError):
        size = DEFAULT_TOOLBAR_ICON_SIZE
    return max(16, min(128, size))


def feature_enabled(feature: str, *, config: dict[str, Any] | None = None) -> bool:
    """Return whether a named controller feature is enabled."""
    return bool(get_app_config_value(FEATURE_KEYS[feature], True, config=config))
