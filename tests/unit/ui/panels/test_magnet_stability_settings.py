"""Stability-band editing and persistence in the Magnet Control panel."""

from __future__ import annotations

import pytest
import yaml
from qtpy.QtWidgets import QMessageBox, QPushButton, QTableWidget

from stoner_measurement.magnet_control import MagnetControllerEngine
from stoner_measurement.magnet_control import config as config_module
from stoner_measurement.ui.magnet_panel import MagnetControlPanel
from stoner_measurement.ui.widgets import SISpinBox


@pytest.fixture
def legacy_configuration(monkeypatch, tmp_path, qapp):
    """Load a machine file with scalar settings through the real engine."""
    path = tmp_path / "magnet_controller.yaml"
    path.write_text(
        "stability:\n  tolerance_t: 0.004\n  window_s: 12\n  min_rate: 0.003\n  unstable_holdoff_s: 3\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "machine_config_path", lambda: path)
    singleton = MagnetControllerEngine._singleton  # noqa: SLF001
    if singleton is not None:
        singleton.shutdown()
    engine = MagnetControllerEngine.instance()
    yield engine, path
    engine.shutdown()


def _click(panel, label):
    next(button for button in panel.findChildren(QPushButton) if button.text() == label).click()


def test_ordered_table_applies_and_round_trips_through_panel_save(
    legacy_configuration, managed_qt_widget, monkeypatch
):
    engine, path = legacy_configuration
    panel = managed_qt_widget(MagnetControlPanel())
    table = panel.findChild(QTableWidget, "magnet_stability_table")
    holdoff = panel.findChild(SISpinBox, "magnet_stability_holdoff")
    assert panel._tabs.tabText(panel._tabs.indexOf(panel._stability_settings)) == "Stability"  # noqa: SLF001
    assert table.rowCount() == 1
    assert float(table.item(0, 1).text()) == pytest.approx(0.004)
    assert float(table.item(0, 2).text()) == pytest.approx(0.003)
    assert float(table.item(0, 3).text()) == pytest.approx(12.0)
    assert holdoff.value() == pytest.approx(3.0)

    _click(panel, "Add Band")
    table.item(1, 1).setText("0.02")
    _click(panel, "Apply Stability Table")
    assert engine.stability_config.band_for_target(-1.0).tolerance_t == pytest.approx(0.004)
    assert engine.stability_config.band_for_target(100.0).tolerance_t == pytest.approx(0.02)

    table.selectRow(1)
    _click(panel, "Move Up")
    holdoff.setValue(5.5)
    monkeypatch.setattr(QMessageBox, "information", lambda *_: None)
    _click(panel, "Save Settings to YAML")

    saved = yaml.safe_load(path.read_text(encoding="utf-8"))["stability"]
    assert [band["max_field_t"] for band in saved["bands"]] == [2.0, 1.0]
    reloaded = MagnetControllerEngine()
    try:
        assert reloaded.stability_config == engine.stability_config
        assert reloaded.stability_config.band_for_target(-1.0).tolerance_t == pytest.approx(0.02)
        assert reloaded.stability_config.unstable_holdoff_s == pytest.approx(5.5)
    finally:
        reloaded.shutdown()


def test_invalid_band_leaves_active_table_unchanged(
    legacy_configuration, managed_qt_widget, monkeypatch
):
    engine, path = legacy_configuration
    panel = managed_qt_widget(MagnetControlPanel())
    table = panel.findChild(QTableWidget, "magnet_stability_table")
    original_config = engine.stability_config
    original_file = path.read_text(encoding="utf-8")
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _, _title, text: errors.append(text))
    monkeypatch.setattr(QMessageBox, "critical", lambda _, _title, text: errors.append(text))

    _click(panel, "Remove Band")
    assert table.rowCount() == 1
    table.item(0, 0).setText("-2")
    _click(panel, "Apply Stability Table")
    _click(panel, "Save Settings to YAML")
    assert len(errors) == 2
    assert all("Band 1" in message for message in errors)
    assert engine.stability_config == original_config
    assert path.read_text(encoding="utf-8") == original_file


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
