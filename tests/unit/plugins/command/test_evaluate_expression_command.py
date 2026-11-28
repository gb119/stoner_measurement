"""Tests for the Evaluate Expression sequence command."""

import math

import numpy as np
import pytest
from qtpy.QtWidgets import QLineEdit

from stoner_measurement.core.serializer import sequence_from_json, sequence_to_json
from stoner_measurement.core.validation import ValidationError
from stoner_measurement.plugins.command import EvaluateExpressionCommand


def test_editor_preserves_expression_in_saved_sequence(qapp, managed_plugin_config_tabs):
    command = EvaluateExpressionCommand()
    tabs = dict(managed_plugin_config_tabs(command))
    editor = tabs["General"].findChild(QLineEdit, "expression")
    expression = "  np.sqrt(previous.value)  "
    editor.setText(expression)
    command.value = 2.0

    (restored,) = sequence_from_json(sequence_to_json([command]))
    assert restored.expression == expression
    assert math.isnan(restored.value)
    assert "About" in tabs


def test_generated_action_evaluates_live_namespace_for_each_visit(engine, qtbot):
    upstream = EvaluateExpressionCommand()
    upstream.instance_name = "upstream"
    upstream.expression = "point"
    engine.add_plugin("upstream", upstream)
    command = EvaluateExpressionCommand()
    command.instance_name = "calculated"
    command.expression = (
        "(lambda offset: numpy.sqrt(upstream.value) + np.arange(2) + offset)(len('ab') + sqrt(4))"
    )
    engine.add_plugin("calculated", command)
    engine.update_step_plugin_catalog([upstream, command])
    output = engine.values_catalog["calculated:Value"].expression
    assert output == "calculated.value"
    upstream_code = upstream.generate_action_code(1, [], lambda *_: [])
    command_code = command.generate_action_code(1, [], lambda *_: [])
    code = "\n".join(
        [
            "results = []",
            "for point in (9, 25):",
            *upstream_code,
            *command_code,
            f"    results.append({output})",
        ]
    )

    with qtbot.waitSignal(engine.script_finished, timeout=5000):
        engine.run_script(code)

    np.testing.assert_array_equal(engine.namespace["results"], [[7, 8], [9, 10]])
    np.testing.assert_array_equal(command.value, [9, 10])


def test_validation_does_not_execute_and_runtime_error_clears_result(engine):
    command = EvaluateExpressionCommand()
    engine.add_plugin("evaluate_expression", command)
    command.expression = "'literal {braces}'"
    command.execute()
    assert command.value == "literal {braces}"

    command.expression = "1 / 0"
    assert command.validate() is True
    with pytest.raises(ZeroDivisionError):
        command.execute()
    assert math.isnan(command.value)

    command.expression = "temporary = 1"
    with pytest.raises(ValidationError, match="invalid expression"):
        command.validate()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
