"""Sequence tree access for scripts and the console."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from stoner_measurement.core.sequence_metadata import SequenceStep
    from stoner_measurement.plugins.base_plugin import BasePlugin


def _copy_steps(steps: list[SequenceStep]) -> list[SequenceStep]:
    """Copy each level of the tree while retaining the live plugin instances."""
    return [(step[0], _copy_steps(step[1])) if isinstance(step, tuple) else step for step in steps]


class SequenceView:
    """Live view of the current sequence tree exposed in the script namespace."""

    def __init__(self, steps_provider: Callable[[], list[SequenceStep]] = list) -> None:
        self._steps_provider = steps_provider

    def set_steps(self, steps: list[SequenceStep]) -> None:
        """Publish a detached tree so script reads can avoid the editor widgets."""
        # Replace the provider once the new tree is complete so readers see a
        # complete snapshot even if the GUI publishes a new one concurrently.
        self._steps_provider = partial(_copy_steps, _copy_steps(steps))

    @property
    def steps(self) -> list[SequenceStep]:
        """Return the current nested sequence-step structure."""
        return self._steps_provider()

    @property
    def top_level_plugins(self) -> list[BasePlugin]:
        """Return the plugin instance from each top-level sequence step."""
        return [step[0] if isinstance(step, tuple) else step for step in self.steps]

    @property
    def plugins(self) -> list[BasePlugin]:
        """Return all plugin instances in the sequence tree."""
        result = []

        def visit(plugin):
            result.append(plugin)
            members = getattr(plugin, "member_plugins", None)
            if callable(members):
                for child in members():
                    visit(child)

        for plugin in self.top_level_plugins:
            visit(plugin)
        return result

    def full_refresh(self) -> None:
        """Recursively refresh all plugins in the current sequence."""
        for plugin in self.top_level_plugins:
            refresh = getattr(plugin, "full_refresh", None)
            if callable(refresh):
                refresh()
