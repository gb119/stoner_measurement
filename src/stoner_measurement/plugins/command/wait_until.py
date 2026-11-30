"""Wait for a condition in the live sequence namespace."""

from __future__ import annotations

import math
from time import monotonic, sleep
from typing import Any

from qtpy.QtWidgets import QFormLayout, QLineEdit, QWidget

from stoner_measurement.core.validation import validate_expression
from stoner_measurement.plugins.command.base import CommandPlugin

_POLL_INTERVAL = 0.1


class WaitUntilCommand(CommandPlugin):
    """Pause the sequence until a condition becomes true.

    Use this step after starting a field ramp or changing a temperature
    setpoint to wait for the corresponding monitor. On **General**, enter a
    Python **Condition** and a **Timeout expression (s)**. Both are saved with
    the sequence and have access to the same live namespace as Evaluate
    Expression, including monitor instances and NumPy.

    Each visit to the step evaluates the timeout once, then checks the
    condition immediately and again every 100 ms while time remains. The
    condition succeeds on ``True`` or a numeric flag of ``1``. A NaN monitor
    reading keeps the step waiting. A zero timeout allows one check.
    The timeout is checked between evaluations. If it expires, the step
    raises ``TimeoutError`` and the sequence stops. The sequence's Stop
    control also interrupts the wait.

    Attributes:
        condition (str): Python expression to check, initially ``"True"``.
        timeout_expr (str): Expression for the time limit in seconds, initially
            ``"60.0"``. Its result must be finite and non-negative.
        instance_name (str): Inherited identifier used in the sequence.
        comment (str): Inherited optional note displayed beside the step.
        sequence_engine (SequenceEngine | None): Inherited owning engine.

    Keyword Parameters:
        parent (QObject | None): Optional Qt parent.

    Examples:
        With sequence instances named ``wait_until`` and ``temp_monitor``,
        configure a five-minute wait for temperature loop 1 in the QtConsole::

            wait_until.condition = "temp_monitor.stable_1"
            wait_until.timeout_expr = "5 * 60"
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.condition = "True"
        self.timeout_expr = "60.0"

    @property
    def name(self) -> str:
        return "Wait Until"

    def validate(self) -> bool:
        """Check both expressions without evaluating either of them."""
        namespace = self.engine_namespace
        validate_expression(
            self.condition.strip(), namespace, label=f"{self.instance_name}.condition"
        )
        return validate_expression(
            self.timeout_expr.strip(), namespace, label=f"{self.instance_name}.timeout_expr"
        )

    def execute(self) -> None:
        """Check the condition repeatedly against the live sequence namespace.

        Raises:
            RuntimeError: The command is detached from a sequence engine.
            TypeError: The timeout cannot be converted to seconds.
            ValueError: The timeout is invalid, negative or non-finite.
            TimeoutError: The condition failed to become true within the limit.
        """
        engine = self.sequence_engine
        if engine is None:
            raise RuntimeError("Attach Wait Until to a sequence before executing it.")
        condition = self.condition.strip()
        timeout = float(engine.evaluate_expression(self.timeout_expr.strip()))
        if not math.isfinite(timeout) or timeout < 0.0:
            raise ValueError("Wait Until timeout must be a finite, non-negative number of seconds.")

        deadline = monotonic() + timeout
        while engine.evaluate_expression(condition) != 1:
            remaining = deadline - monotonic()
            if remaining <= 0.0:
                break
            sleep(min(_POLL_INTERVAL, remaining))
            if monotonic() >= deadline:
                break
        else:
            return
        raise TimeoutError(f"Wait Until condition {condition!r} timed out after {timeout:g} s.")

    def config_widget(self, parent: QWidget | None = None) -> QWidget:
        """Build the condition and timeout expression editors for General."""
        widget = QWidget(parent)
        layout = QFormLayout(widget)
        condition = QLineEdit(self.condition, widget)
        condition.setObjectName("condition")
        condition.setToolTip("Python expression checked repeatedly while this step runs.")
        condition.textChanged.connect(lambda text: setattr(self, "condition", text))
        layout.addRow("&Condition:", condition)

        timeout = QLineEdit(self.timeout_expr, widget)
        timeout.setObjectName("timeout_expr")
        timeout.setToolTip("Python expression for the maximum wait in seconds.")
        timeout.textChanged.connect(lambda text: setattr(self, "timeout_expr", text))
        layout.addRow("&Timeout expression (s):", timeout)
        return widget

    def to_json(self) -> dict[str, Any]:
        """Save the condition and timeout expressions with the command."""
        data = super().to_json()
        data.update(condition=self.condition, timeout_expr=self.timeout_expr)
        return data

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        super()._restore_from_json(data)
        self.condition = data.get("condition", self.condition)
        self.timeout_expr = data.get("timeout_expr", self.timeout_expr)
