"""Discover and open user guides bundled with installed packages."""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.resources
import logging
import os
import sys
import webbrowser
from dataclasses import dataclass
from importlib.resources.abc import Traversable
from pathlib import Path

from platformdirs import user_cache_path

HELP_FILENAME = "stoner_measurement.chm"
EXTENSION_GUIDE_GROUP = "stoner_measurement.user_guides"
EXTENSION_GUIDE_FILENAME = "guide.html"
EXTENSION_COMPILED_GUIDE_FILENAME = "guide.chm"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExtensionGuide:
    """An installed extension's menu title and offline guide resource."""

    guide_id: str
    title: str
    resource: Traversable

    def open(self) -> None:
        """Launch the local guide in its viewer, or raise OSError."""
        if self.resource.name == EXTENSION_COMPILED_GUIDE_FILENAME:
            target = _cache_guide(self.resource, EXTENSION_COMPILED_GUIDE_FILENAME)
            os.startfile(str(target))  # nosec B606 - fixed packaged resource
            return
        target = _cache_guide(self.resource, EXTENSION_GUIDE_FILENAME)
        if not webbrowser.open(target.as_uri()):
            raise OSError(f"No browser could open {self.title}.")


def discover_extension_guides() -> tuple[ExtensionGuide, ...]:
    """Return packaged guides, sorted by title, without loading controllers.

    The entry-point name is a stable ID. The value names a lightweight
    package and a string attribute containing the menu title. The package
    can bundle a `guide.chm` resource for Windows and a self-contained
    `guide.html` resource for browser viewing.
    """
    guides: dict[str, ExtensionGuide] = {}
    for entry in importlib.metadata.entry_points(group=EXTENSION_GUIDE_GROUP):
        if entry.name in guides:
            logger.warning("Duplicate extension guide ID %s", entry.name)
            continue
        try:
            title = entry.load()
            if not isinstance(title, str) or not title.strip():
                raise ValueError("The guide title must be a non-empty string.")
            package = importlib.resources.files(entry.module)
            resource = package.joinpath(EXTENSION_GUIDE_FILENAME)
            if sys.platform == "win32":
                compiled = package.joinpath(EXTENSION_COMPILED_GUIDE_FILENAME)
                if compiled.is_file():
                    resource = compiled
            if not resource.is_file():
                raise FileNotFoundError(resource.name)
        except Exception as exc:  # noqa: BLE001 - one broken extension must not block the Help menu
            logger.warning("Unable to register extension guide %s: %s", entry.name, exc)
            continue
        guides[entry.name] = ExtensionGuide(entry.name, title.strip(), resource)
    return tuple(
        sorted(guides.values(), key=lambda guide: (guide.title.casefold(), guide.guide_id))
    )


def _cache_guide(resource: Traversable, filename: str) -> Path:
    """Keep a local copy after the viewer launches, including for zip resources."""
    content = resource.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    directory = user_cache_path("stoner_measurement", appauthor=False) / "help" / digest
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    if not target.is_file() or target.read_bytes() != content:
        target.write_bytes(content)
    return target


def open_user_guide() -> None:
    """Open the bundled CHM, raising OSError when it is unavailable.

    Keep a content-addressed local copy alive after launching the external
    viewer, including when package resources come from a temporary extraction.
    """
    if sys.platform != "win32":
        raise OSError("The compiled User Guide requires Windows.")
    resource = importlib.resources.files("stoner_measurement").joinpath("help", HELP_FILENAME)
    if not resource.is_file():
        raise FileNotFoundError(
            "This installation does not include the compiled User Guide. "
            "Install an application package built with the CHM documentation."
        )
    target = _cache_guide(resource, HELP_FILENAME)
    # Open only the fixed-name cached copy of our bundled guide, never a command
    # or a caller-supplied path. The Windows file association owns the viewer.
    os.startfile(str(target))  # nosec B606
