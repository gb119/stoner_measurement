"""Helpers for loading magnet-controller engine configuration."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from stoner_measurement.config_utils import deep_merge, load_yaml_mapping
from stoner_measurement.magnet_control.types import MagnetStabilityBand, MagnetStabilityConfig
from stoner_measurement.resources import bundled_resource_path, user_config_file

_MAX_CONFIG_BACKUPS = 20


def machine_config_path() -> Path:
    """Return the per-machine magnet-controller config path.

    Returns:
        (Path):
            Path of the user override YAML file for the magnet controller.
    """
    return user_config_file("magnet_controller.yaml")


def load_magnet_controller_config() -> dict[str, Any]:
    """Load merged bundled and per-machine engine configuration.

    Returns:
        (dict[str, Any]):
            Deep-merged magnet-controller configuration mapping.
    """
    bundled = load_yaml_mapping(
        bundled_resource_path("", "magnet_controller.yaml") or Path("__missing__")
    )
    machine = load_yaml_mapping(machine_config_path())
    return deep_merge(bundled, machine)


def stability_config_from_mapping(
    mapping: dict, fallback: MagnetStabilityConfig
) -> MagnetStabilityConfig:
    """Read an ordered band table or the older scalar stability settings."""
    tolerance = float(mapping.get("tolerance_t", fallback.tolerance_t))
    window = float(mapping.get("window_s", fallback.window_s))
    rate = float(mapping.get("min_rate", fallback.min_rate))
    entries = mapping.get("bands")
    if entries is not None and not isinstance(entries, list):
        raise ValueError("Magnet stability bands must be a list.")
    bands = []
    for entry in entries or ():
        if not isinstance(entry, dict) or "max_field_t" not in entry:
            raise ValueError("Each magnet stability band requires max_field_t.")
        bands.append(
            MagnetStabilityBand(
                max_field_t=float(entry["max_field_t"]),
                tolerance_t=float(entry.get("tolerance_t", tolerance)),
                min_rate=float(entry.get("min_rate", rate)),
                window_s=float(entry.get("window_s", window)),
            )
        )
    return MagnetStabilityConfig(
        tolerance_t=tolerance,
        window_s=window,
        min_rate=rate,
        unstable_holdoff_s=float(mapping.get("unstable_holdoff_s", fallback.unstable_holdoff_s)),
        bands=tuple(bands),
    )


def save_magnet_controller_config(config: dict[str, Any]) -> Path:
    """Save machine-specific magnet-controller configuration.

    Args:
        config (dict[str, Any]):
            Configuration mapping to write.

    Returns:
        (Path):
            Path written to disk.
    """
    path = machine_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    if path.exists():
        # This stable UTC machine filename is deliberately not locale-formatted.
        timestamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")  # nosemgrep
        backup = path.with_name(f"{path.stem}.{timestamp}{path.suffix}")
        path.replace(backup)

        backups = sorted(path.parent.glob(f"{path.stem}.*{path.suffix}"))
        while len(backups) > _MAX_CONFIG_BACKUPS:
            backups.pop(0).unlink(missing_ok=True)

    tmp_path = path.with_suffix(f"{path.suffix}.tmp")
    with tmp_path.open("w", encoding="utf-8") as stream:
        yaml.safe_dump(config, stream, sort_keys=False)
    tmp_path.replace(path)
    return path
