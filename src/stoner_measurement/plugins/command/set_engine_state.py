"""Shared implementation for commands that set an engine target."""

from __future__ import annotations

import math
import time
from abc import abstractmethod
from typing import Any

from qtpy.QtWidgets import QFormLayout, QLineEdit, QWidget

from stoner_measurement.core.controller_polling import raise_for_controller_failure
from stoner_measurement.core.plugin_outputs import PluginOutputs, ScalarOutput
from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.ui.widgets import SISpinBox, WrappingLabel


class SetEngineStateCommand(CommandPlugin):
    """Set, optionally await, and snapshot a controller target.

    Controller errors, disconnects and shutdown abort the command rather than
    consuming its settling timeout. Successful outputs from a previous run
    are cleared before a new action starts.
    """

    setpoint_suffix = ""
    poll_interval = 0.5

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setpoint_expr: str = "0.0"
        self.wait_expr: str = "True"
        self.timed_out: bool = False
        self._final_values: dict[str, float] = {}

    @property
    def wait_timeout_seconds(self) -> float | None:
        """Maximum wait time in seconds, or ``None`` to wait indefinitely."""
        return None

    @property
    @abstractmethod
    def output_names(self) -> tuple[str, ...]:
        """Names of scalar values captured from the final engine snapshot."""

    @abstractmethod
    def _ensure_engine(self):
        """Return a connected controller engine."""

    @abstractmethod
    def _set_target(self, engine, setpoint: float) -> None:
        """Apply *setpoint* to *engine*."""

    @abstractmethod
    def _read_state(self, engine):
        """Return a fresh engine state, falling back to the cached state if necessary."""

    @abstractmethod
    def _target_reached(self, state, setpoint: float) -> bool:
        """Return whether *state* reports that *setpoint* has been reached."""

    @abstractmethod
    def _state_values(self, state) -> dict[str, float]:
        """Convert *state* to the published scalar output mapping."""

    def _add_specific_config(self, layout: QFormLayout, widget: QWidget) -> None:
        """Add engine-specific configuration rows."""

    def _specific_to_json(self) -> dict[str, Any]:
        """Return engine-specific serialised settings."""
        return {}

    def _restore_specific_json(self, data: dict[str, Any]) -> None:
        """Restore engine-specific serialised settings."""

    def _stop_requested(self) -> bool:
        sequence_engine = self.sequence_engine
        thread = getattr(sequence_engine, "_thread", None)
        stop_event = getattr(thread, "_stop_event", None)
        return bool(stop_event is not None and stop_event.is_set())

    def _raise_for_failure(self, state) -> None:
        """Reject failed controller snapshots before accepting a target.

        Args:
            state: Latest controller snapshot.

        Raises:
            RuntimeError: The controller reports an error, disconnect or shutdown.
        """
        raise_for_controller_failure(state, self.name, getattr(self, "controller_id", None))

    def execute(self) -> None:
        """Set the evaluated target, optionally wait for it, and capture final state."""
        self.timed_out = False
        self._final_values = {}
        setpoint = self.eval_float(self.setpoint_expr)
        wait_for_target = bool(self.eval(self.wait_expr))
        engine = self._ensure_engine()
        self._set_target(engine, setpoint)
        updates = getattr(getattr(engine, "_service", None) or engine, "_state_updates", None)
        revision = updates.revision if updates is not None else None
        state = self._read_state(engine)
        self._raise_for_failure(state)
        timeout = self.wait_timeout_seconds
        deadline = None if timeout is None else time.monotonic() + timeout
        while wait_for_target:
            self._raise_for_failure(state)
            if self._target_reached(state, setpoint):
                break
            if self._stop_requested():
                break
            if deadline is not None and time.monotonic() >= deadline:
                self.timed_out = True
                break
            remaining = self.poll_interval
            if deadline is not None:
                remaining = min(remaining, max(0.0, deadline - time.monotonic()))
            thread = getattr(self.sequence_engine, "_thread", None)
            stop_event = getattr(thread, "_stop_event", None)
            if updates is not None and updates.wait(revision, remaining, stop_event):
                revision = updates.revision
                state = engine.get_engine_state()
            else:
                if updates is None:
                    if stop_event is None:
                        time.sleep(remaining)
                    else:
                        stop_event.wait(remaining)
                if self._stop_requested():
                    break
                revision = updates.revision if updates is not None else None
                state = self._read_state(engine)
        self._final_values = self._state_values(state)

    def output_value(self, name: str) -> float:
        """Return one value from the state snapshot captured by :meth:`execute`."""
        return self._final_values.get(name, math.nan)

    def declared_outputs(self) -> PluginOutputs:
        """Declare configured outputs and their physical units together."""
        var = self.instance_name
        return PluginOutputs(
            values={
                f"{var}:{name}": ScalarOutput(f"{var}.output_value({name!r})")
                for name in self.output_names
            }
        )

    def config_widget(self, parent: QWidget | None = None) -> QWidget:
        """Build the common expression controls plus engine-specific settings."""
        widget = QWidget(parent)
        layout = QFormLayout(widget)
        self._add_specific_config(layout, widget)

        setpoint = SISpinBox(
            widget,
            value=self.setpoint_expr,
            suffix=self.setpoint_suffix,
            siPrefix=True,
            allow_expressions=True,
        )
        setpoint.setObjectName("setpoint_expression")
        setpoint.setToolTip(
            "Numeric expression evaluated in the sequence namespace when the command runs."
        )
        setpoint.editingFinished.connect(
            lambda: setattr(self, "setpoint_expr", str(setpoint.value()))
        )
        layout.addRow("Setpoint expression:", setpoint)

        wait = QLineEdit(self.wait_expr, widget)
        wait.setObjectName("wait_expression")
        wait.setToolTip(
            "Boolean expression evaluated once after setting the target. Default: True."
        )
        wait.editingFinished.connect(
            lambda: setattr(self, "wait_expr", wait.text().strip() or "True")
        )
        layout.addRow("Wait expression:", wait)
        layout.addRow(
            WrappingLabel(
                "<i>The final fresh engine state is published as this command's scalar outputs.</i>",
                widget,
            )
        )
        return widget

    def to_json(self) -> dict[str, Any]:
        data = super().to_json()
        data.update(
            {
                "setpoint_expr": self.setpoint_expr,
                "wait_expr": self.wait_expr,
                **self._specific_to_json(),
            }
        )
        return data

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        if "setpoint_expr" in data:
            self.setpoint_expr = str(data["setpoint_expr"])
        self.wait_expr = str(data.get("wait_expr", "True"))
        self._restore_specific_json(data)
