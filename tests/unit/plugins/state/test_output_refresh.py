"""Refresh state collection selections from the current sequence catalogue."""

import ast

import pytest
from qtpy.QtWidgets import QCheckBox, QPushButton

from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.state.output_selection import OutputSelectionTable
from stoner_measurement.plugins.state_scan import CounterPlugin
from stoner_measurement.plugins.state_sweep import SweepTimePlugin


def _add_step(engine, name, plugin_class=CounterPlugin):
    plugin = plugin_class()
    plugin.instance_name = name
    engine.add_plugin(name, plugin)
    return plugin


@pytest.mark.parametrize("plugin_class", [CounterPlugin, SweepTimePlugin])
@pytest.mark.parametrize("refresh", ["button", "compile"])
def test_refresh_updates_cached_page_selection_and_schema(
    engine, managed_plugin_config_tabs, plugin_class, refresh
):
    axis = _add_step(engine, "axis", plugin_class)
    keep = _add_step(engine, "keep")
    removed = _add_step(engine, "removed")
    engine.update_step_plugin_catalog([axis, keep, removed])
    page = dict(managed_plugin_config_tabs(axis))["Data"]
    table = page.findChild(OutputSelectionTable)
    table.findChild(QCheckBox, "collectOutput:keep:Index").setChecked(False)
    axis.collect_output_labels = {"keep:Value": "Reference", "removed:Value": "Old"}
    axis.collect_output_roles = {"keep:Value": "x", "removed:Value": "y"}

    added = _add_step(engine, "added")
    engine.update_step_plugin_catalog([axis, keep, added])
    if refresh == "compile":
        # Run Selection must keep the rest of the editor's catalogue available.
        script = engine.generate_sequence_code([axis], {})
        config = next(
            ast.literal_eval(call.args[0])
            for call in ast.walk(ast.parse(script))
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "from_json"
        )
        assert config["collect_outputs"] == axis.collect_outputs
    else:
        next(button for button in page.findChildren(QPushButton) if button.text() == "Refresh output list").click()

    rows = {table.item(row, 1).text(): row for row in range(table.rowCount())}
    assert "removed:Value" not in rows
    assert table.cellWidget(rows["added:Value"], 0).isChecked()
    assert not table.cellWidget(rows["keep:Index"], 0).isChecked()
    assert table.cellWidget(rows["keep:Value"], 2).text() == "Reference"
    assert table.cellWidget(rows["keep:Value"], 3).currentText() == "x"
    assert axis.collect_output_labels == {"keep:Value": "Reference"}
    assert axis.collect_output_roles == {"keep:Value": "x"}
    assert "added:Value" in axis.collect_outputs
    assert "removed:Value" not in axis.collect_outputs
    assert "keep:Index" not in axis.collect_outputs
    assert "added:Value" in engine.namespace["_trace_schemas"]["axis.data"].columns


def test_compile_reconciles_saved_choices_without_opening_data_page(engine):
    axis = _add_step(engine, "axis")
    keep = _add_step(engine, "keep")
    engine.generate_sequence_code([axis, keep], {})
    axis.collect_outputs = ["keep:Value"]
    restored = BasePlugin.from_json(axis.to_json())
    added = _add_step(engine, "added")

    engine.generate_sequence_code([restored, keep, added], {})

    assert set(restored.collect_outputs) == {"keep:Value", "added:Index", "added:Value"}


def test_legacy_explicit_selection_becomes_the_initial_baseline(engine, managed_plugin_config_tabs):
    axis = _add_step(engine, "axis")
    keep = _add_step(engine, "keep")
    axis.collect_outputs = ["keep:Value"]
    legacy_config = axis.to_json()
    engine.update_step_plugin_catalog([axis, keep])
    managed_plugin_config_tabs(axis)

    assert axis.to_json() == legacy_config

    engine.generate_sequence_code([axis, keep], {})

    assert axis.collect_outputs == ["keep:Value"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
