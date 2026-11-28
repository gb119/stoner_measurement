"""Evaluate a Python expression as a sequence step."""

from __future__ import annotations

import math
from typing import Any

from qtpy.QtWidgets import QFormLayout, QLineEdit, QWidget

from stoner_measurement.core.plugin_outputs import PluginOutputs, ScalarOutput
from stoner_measurement.core.validation import validate_expression
from stoner_measurement.plugins.command.base import CommandPlugin


class EvaluateExpressionCommand(CommandPlugin):
    """Calculate a value from the current state of the sequence.

    Enter a Python expression in the **Expression** field on **General**.
    The text is saved with the sequence. Each time the step runs, it evaluates
    the expression using the current sequence variables, including other
    steps by instance name. Python built-ins, NumPy (as ``np`` and
    ``numpy``), and the sequence logger ``log`` are available, as in Curve Fit.
    Public NumPy names such as ``sqrt`` are also available directly.

    Use ``<instance>.value`` in later expressions. For a numeric result,
    select ``<instance>:Value`` in Plot Points or scan and sweep collection.
    A runtime error clears the previous result and is reported as a
    sequence error.

    Attributes:
        expression (str): Python expression, initially ``0.0``.
        value (Any): Latest result with its original Python type, or NaN
            before evaluation or after an execution error.
        instance_name (str): Inherited identifier used in the sequence.
        sequence_engine (SequenceEngine | None): Inherited owning engine.

    Keyword Parameters:
        parent (QObject | None): Optional Qt parent.

    Examples:
        With a sequence instance named ``evaluate_expression``, set its
        expression in the QtConsole. Inspect the result after the step runs::

            evaluate_expression.expression = "np.sqrt(9)"
            # After the sequence reaches the step:
            evaluate_expression.value
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.expression = "0.0"
        self.value: Any = math.nan

    @property
    def name(self) -> str:
        return "Evaluate Expression"

    def validate(self) -> bool:
        """Check expression syntax without evaluating the expression."""
        return validate_expression(
            self.expression.strip(), self.engine_namespace, label=f"{self.instance_name}.expression"
        )

    def execute(self) -> None:
        """Evaluate the expression in the live sequence namespace."""
        self.value = math.nan
        engine = self.sequence_engine
        if engine is None:
            raise RuntimeError("Attach Evaluate Expression to a sequence before executing it.")
        self.value = engine.evaluate_expression(self.expression.strip())

    def declared_outputs(self) -> PluginOutputs:
        """Expose the result in the sequence value catalogue."""
        var = self.instance_name
        return PluginOutputs(values={f"{var}:Value": ScalarOutput(f"{var}.value")})

    def config_widget(self, parent: QWidget | None = None) -> QWidget:
        """Build the single-line expression editor."""
        widget = QWidget(parent)
        layout = QFormLayout(widget)
        expression = QLineEdit(self.expression, widget)
        expression.setObjectName("expression")
        expression.setToolTip("Python expression evaluated when this step runs.")
        expression.textChanged.connect(lambda text: setattr(self, "expression", text))
        layout.addRow("&Expression:", expression)
        return widget

    def to_json(self) -> dict[str, Any]:
        """Save the expression text with the command settings."""
        data = super().to_json()
        data["expression"] = self.expression
        return data

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        super()._restore_from_json(data)
        self.expression = data.get("expression", self.expression)
