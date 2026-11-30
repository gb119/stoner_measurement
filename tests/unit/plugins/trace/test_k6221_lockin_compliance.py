"""Compliance controls and waveform limits for 6221/lock-in traces."""

from unittest.mock import MagicMock

import pytest
from qtpy.QtWidgets import QComboBox

from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.trace import ComplianceMode, WaveformScanMode
from stoner_measurement.plugins.trace.k6221_multi_sr830 import Keithley6221_MultiSR830Plugin
from stoner_measurement.ui.widgets import SISpinBox


def test_compliance_controls_and_expression_roundtrip(qapp, managed_plugin_config_tabs):
    plugin = Keithley6221_MultiSR830Plugin()
    tabs = managed_plugin_config_tabs(plugin)
    page = dict(tabs)["Settings"]
    mode = page.findChild(QComboBox, "compliance_mode")
    level = page.findChild(SISpinBox, "compliance_level")
    level.setValue(7.0)
    mode.setCurrentIndex(mode.findData(ComplianceMode.RESISTANCE))
    level.setValue(2500.0)
    mode.setCurrentIndex(mode.findData(ComplianceMode.VOLTAGE))
    assert level.value() == pytest.approx(7.0)
    assert plugin._compliance_resistance == 2500.0
    plugin._compliance = "2 + 3"
    restored = BasePlugin.from_json(plugin.to_json())
    assert restored._compliance == "2 + 3"
    assert restored._compliance_mode is ComplianceMode.VOLTAGE
    legacy = plugin.to_json()
    for key in ("compliance", "compliance_mode", "compliance_resistance"):
        legacy.pop(key)
    assert BasePlugin.from_json(legacy)._compliance_voltage() == 10.0


@pytest.mark.parametrize(
    "mode,value,expected",
    [
        (WaveformScanMode.AMPLITUDE, 0.004, 6.0),
        (WaveformScanMode.OFFSET, -0.005, 6.0),
        (WaveformScanMode.FREQUENCY, 100.0, 3.0),
    ],
)
def test_resistance_limit_tracks_waveform_peak(qapp, mode, value, expected):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._compliance_mode = ComplianceMode.RESISTANCE
    plugin._compliance_resistance = 1000.0
    plugin._waveform_amplitude = 0.001
    plugin._waveform_offset = -0.002
    plugin._scan_mode = mode
    plugin._k6221 = MagicMock()
    plugin._apply_scan_value(value)
    plugin._k6221.set_compliance_voltage.assert_called_once_with(expected)


@pytest.mark.parametrize("voltage", [-1.0, 106.0, float("nan"), float("inf")])
def test_invalid_limit_rejected_before_changing_source(qapp, voltage):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._k6221 = MagicMock()
    plugin._compliance = voltage
    with pytest.raises(ValueError, match="Compliance voltage"):
        plugin._apply_scan_value(0.001)
    assert not plugin._k6221.mock_calls


def test_configure_sets_compliance_before_starting_waveform(qapp, monkeypatch):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._k6221 = MagicMock()
    plugin._lockins = [MagicMock()]
    plugin._compliance = 4.5
    for name in (
        "_configure_one_lockin",
        "_run_auto_phase",
        "_configure_output_offsets",
        "_clear_configuration_lia_status",
    ):
        monkeypatch.setattr(plugin, name, MagicMock())
    plugin.configure()
    calls = plugin._k6221.method_calls
    names = [call[0] for call in calls]
    plugin._k6221.set_compliance_voltage.assert_called_once_with(4.5)
    assert names.index("reset") < names.index("set_compliance_voltage") < names.index("wave_start")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
