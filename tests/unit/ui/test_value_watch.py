"""Value-watch window behaviour."""

from __future__ import annotations

import pytest
from qtpy.QtWidgets import QCheckBox, QLabel, QLineEdit

from stoner_measurement.plugins.state_scan import CounterPlugin
from stoner_measurement.ui.value_watch import ValueSelectionWidget, ValueWatchWindow


def test_selected_catalogue_value_is_displayed_and_updated(
    qapp,
    engine,
    managed_qt_widget,
):
    """Selecting an available value creates a live readout in the grid."""
    plugin = CounterPlugin()
    plugin.value = 12.5
    engine._namespace[plugin.instance_name] = plugin  # noqa: SLF001
    engine.update_step_plugin_catalog([plugin])
    key = "counter:Value"
    window = managed_qt_widget(ValueWatchWindow(engine))

    window.show()
    window._btn_config.click()  # noqa: SLF001
    qapp.processEvents()

    checkbox = window._selector._checkboxes[key]  # noqa: SLF001
    checkbox.setChecked(True)
    qapp.processEvents()

    display = window._displays[key]  # noqa: SLF001
    assert window._display_layout.indexOf(display) >= 0  # noqa: SLF001
    assert display._value_label.text() == "12.5"  # noqa: SLF001

    plugin.value = 18.75
    engine.notify_namespace_updated()
    qapp.processEvents()

    assert display._value_label.text() == "18.75"  # noqa: SLF001


def test_catalog_refresh_preserves_one_checkbox_per_key(qapp, managed_qt_widget):
    selector = managed_qt_widget(ValueSelectionWidget())
    selector.show()
    catalog = {"A": "1", "B": "2", "C": "3"}
    selector.set_catalog(catalog, {"C"})
    selector.set_catalog(catalog)
    qapp.processEvents()

    assert [box.text() for box in selector.findChildren(QCheckBox) if box.isVisible()] == ["A", "B", "C"]
    assert selector.selected_keys == {"C"}

    selector.findChild(QLineEdit).setText("C")
    selector.set_catalog(catalog)
    qapp.processEvents()
    assert [box.text() for box in selector.findChildren(QCheckBox) if box.isVisible()] == ["C"]

    selector.set_catalog({})
    qapp.processEvents()
    assert not selector.selected_keys
    assert not any(box.isVisible() for box in selector.findChildren(QCheckBox))
    assert any(label.isVisible() and "No watchable values" in label.text() for label in selector.findChildren(QLabel))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
