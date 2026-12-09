"""Stability settings and live diagnostics in the Magnet Control panel."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
import yaml
from qtpy.QtWidgets import QCheckBox, QLabel, QMessageBox, QPushButton, QTableWidget

from stoner_measurement.instruments.magnet_controller import MagnetState, MagnetStatus
from stoner_measurement.magnet_control import (
    MagnetControllerEngine,
    MagnetStabilityBand,
    MagnetStabilityConfig,
)
from stoner_measurement.magnet_control import config as config_module
from stoner_measurement.magnet_control import engine as engine_module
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


def test_live_diagnostics_show_criteria_and_continuous_time_within_tolerance(
    legacy_configuration, managed_qt_widget, monkeypatch
):
    engine, _ = legacy_configuration
    engine.set_polling_rate(0)
    engine.set_stability_config(
        MagnetStabilityConfig(
            bands=(MagnetStabilityBand(1.0), MagnetStabilityBand(2.0, 0.01, 0.03, 3.0))
        )
    )
    panel = managed_qt_widget(MagnetControlPanel())
    checkbox = panel.findChild(QCheckBox, "magnet_stability_diagnostics_toggle")
    label = panel.findChild(QLabel, "magnet_stability_diagnostics")
    panel._tabs.setCurrentWidget(panel._stability_settings)  # noqa: SLF001
    panel.show()
    assert not label.isVisible()

    start = datetime(2026, 1, 1, tzinfo=UTC)
    clock = Mock()
    clock.now.side_effect = [start + timedelta(seconds=seconds) for seconds in range(0, 13, 2)]
    monkeypatch.setattr(engine_module, "datetime", clock)
    driver = Mock(
        target_field=-2.0,
        target_current=-2.0,
        ramp_rate_field=0.1,
        ramp_rate_current=0.1,
        status=MagnetStatus(
            state=MagnetState.STANDBY,
            field=-2.0,
            current=-2.0,
            voltage=0.0,
            persistent=False,
            heater_on=True,
            at_target=True,
        ),
    )
    engine._driver = driver  # noqa: SLF001
    for field in (-1.997, -2.003):
        driver.status = replace(driver.status, field=field)
        engine.read_controller_state()
    assert not label.isVisible()

    checkbox.click()
    assert label.isVisible()
    assert clock.now.call_count == 2
    assert "Time within tolerance 2.0 s / 3 s — Window pending" in label.text()

    driver.status = replace(driver.status, field=-2.001)
    state = engine.read_controller_state()
    assert not state.stable
    assert "Field error -0.001 T (min -0.003, max -0.001, limit ±0.01) — Within tolerance" in label.text()
    assert "limit ±0.03) — At or above limit" in label.text()
    assert "Time within tolerance 4.0 s / 3 s — Window met" in label.text()

    driver.status = replace(driver.status, field=-1.999)
    state = engine.read_controller_state()
    assert state.stable
    assert state.stability_diagnostics.field_rate_t_per_min == pytest.approx(state.reading.field_rate)
    assert "Field error +0.001 T (min -0.001, max +0.001, limit ±0.01)" in label.text()
    assert "Field drift -0.012 T/min (min -0.06, max -0.012, limit ±0.03) — Below limit" in label.text()
    assert "Time within tolerance 6.0 s / 3 s — Window met" in label.text()

    driver.target_field = -2.002
    engine.read_controller_state()
    assert "Field error +0.003 T (min +0.003, max +0.003, limit ±0.01)" in label.text()
    assert "Time within tolerance 0.0 s / 3 s — Window pending" in label.text()

    engine.read_controller_state()
    assert "Time within tolerance 2.0 s / 3 s — Window pending" in label.text()
    driver.status = replace(driver.status, field=-1.99)
    state = engine.read_controller_state()
    assert state.at_target  # The sweep uses the broader target-arrival check.
    assert "Outside tolerance" in label.text()
    assert "Time within tolerance 0.0 s / 3 s — Window pending" in label.text()

    engine.disconnect_instrument()
    assert label.text() == "No stability data"
    checkbox.click()
    assert not label.isVisible()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
