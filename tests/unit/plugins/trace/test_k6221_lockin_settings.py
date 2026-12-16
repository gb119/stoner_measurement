"""Per-instrument settings, migration and fresh overload checks for 6221 lock-ins."""

import json
from unittest.mock import MagicMock, call, patch

import numpy as np
import pytest
from qtpy.QtWidgets import QComboBox, QLabel, QTableWidget

from stoner_measurement.instruments.keithley.k6221 import Keithley6221
from stoner_measurement.instruments.lockin_amplifier import (
    LockInExpandFactor,
    LockInInputCoupling,
    LockInInputSource,
    LockInLineFilter,
    LockInOutput,
    LockInOutputChannel,
)
from stoner_measurement.instruments.signal_recovery import SR7265Error, SR7265Status
from stoner_measurement.instruments.srs import SRS830, SRS830LIAStatus
from stoner_measurement.instruments.transport import NullTransport
from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.trace.k6221_multi_sr830 import (
    Keithley6221_MultiSR830Plugin,
    LockInEntry,
    LockInModel,
    LockInReading,
    WaveformScanMode,
    _lockin_sensitivities,
)
from stoner_measurement.ui.widgets import SISpinBox

_PLUGIN_MODULE = "stoner_measurement.plugins.trace.k6221_multi_sr830"


def test_source_range_menu_and_legacy_calculated_range(managed_plugin_config_tabs):
    plugin = Keithley6221_MultiSR830Plugin()
    settings = dict(managed_plugin_config_tabs(plugin))["Settings"]
    policy = settings.findChild(QComboBox, "source_range_mode")
    ranges = settings.findChild(QComboBox, "source_range")
    assert [policy.itemText(i) for i in range(policy.count())] == ["Auto", "Best Fixed", "Fixed"]
    assert tuple(ranges.itemData(i) for i in range(ranges.count())) == Keithley6221.SOURCE_RANGES
    assert not ranges.isEnabled()

    policy.setCurrentIndex(policy.findData("FIXED"))
    assert ranges.isEnabled()
    ranges.setCurrentIndex(ranges.findData(20e-3))
    saved = plugin.to_json()
    restored = BasePlugin.from_json(saved)
    assert restored._source_range_mode == "FIXED"
    assert restored._source_range == 20e-3

    policy.setCurrentIndex(policy.findData("AUTO"))
    assert not ranges.isEnabled()
    saved.pop("source_range")
    assert BasePlugin.from_json(saved)._source_range_mode == "BEST"


def test_phase_marker_phase_survives_save_and_applies_before_waveform_start(managed_plugin_config_tabs):
    plugin = Keithley6221_MultiSR830Plugin()
    settings = dict(managed_plugin_config_tabs(plugin))["Settings"]
    phase_spin = settings.findChild(SISpinBox, "phase_marker_phase")
    assert phase_spin.value() == 180.0
    phase_spin.setValue(67.5)

    saved = json.loads(json.dumps(plugin.to_json()))
    restored = BasePlugin.from_json(saved)
    restored_settings = dict(managed_plugin_config_tabs(restored))["Settings"]
    assert restored_settings.findChild(SISpinBox, "phase_marker_phase").value() == 67.5
    source = restored._k6221 = MagicMock(spec=Keithley6221)
    restored._lockins = [MagicMock(spec=SRS830)]
    restored.configure()

    source.set_phase_marker_phase.assert_called_once_with(67.5)
    commands = [command for command, _, _ in source.method_calls]
    assert commands.index("reset") < commands.index("set_phase_marker_phase")
    assert commands.index("set_phase_marker_phase") < commands.index("enable_phase_marker")
    assert commands.index("enable_phase_marker") < commands.index("wave_start")

    saved.pop("phase_marker_phase")
    assert BasePlugin.from_json(saved).to_json()["phase_marker_phase"] == 180.0


def test_invalid_phase_marker_phase_is_rejected_before_programming(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._phase_marker_phase = 361.0
    source = plugin._k6221 = MagicMock(spec=Keithley6221)
    plugin._lockins = [MagicMock(spec=SRS830)]

    with pytest.raises(ValueError, match="Phase-marker phase"):
        plugin.configure()

    assert not source.mock_calls


@pytest.mark.parametrize(
    "mode, points, setter",
    [
        (WaveformScanMode.AMPLITUDE, [1e-3, 3e-3], "set_waveform_amplitude"),
        (WaveformScanMode.OFFSET, [-1e-3, 3e-3], "set_offset_current"),
        (WaveformScanMode.FREQUENCY, [100.0, 300.0], "set_frequency"),
    ],
)
def test_auto_source_ranges_each_setting_and_waits_for_restart(qapp, mode, points, setter):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._source_range_mode = "AUTO"
    plugin._scan_mode = mode
    plugin.scan_generator.generate = MagicMock(return_value=points)
    source = plugin._k6221 = MagicMock()
    plugin._lockins = [MagicMock()]
    plugin._time_constant = 0.1
    plugin._read_rate_multiple = 5
    plugin._lockins[0].measure_outputs.return_value = {LockInOutput.X: 1e-3, LockInOutput.R: 1e-3}

    with patch(f"{_PLUGIN_MODULE}.time.sleep"):
        plugin.configure()

    source.set_waveform_range_mode.assert_called_once_with("BEST")
    source.set_fixed_range.assert_not_called()
    source.set_sweep_range_mode.assert_not_called()
    source.reset_mock()
    events = MagicMock()
    events.attach_mock(source, "source")
    events.attach_mock(plugin._lockins[0].measure_outputs, "read")
    with (
        patch(f"{_PLUGIN_MODULE}.time.sleep", events.wait),
        patch(f"{_PLUGIN_MODULE}.time.monotonic", return_value=10.0),
    ):
        plugin._acquire_trace({})

    assert events.mock_calls == [
        event
        for point in points
        for event in (
            call.source.wave_abort(),
            call.source.set_compliance_voltage(10.0),
            getattr(call.source, setter)(point),
            call.source.wave_start(),
            call.source.enable_output(True),
            call.wait(0.5),
            call.read((LockInOutput.X, LockInOutput.R)),
        )
    ]


def test_fixed_source_rejects_a_scan_beyond_its_range_before_programming(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._source_range_mode = "FIXED"
    plugin._source_range = 2e-3
    plugin.scan_generator.generate = MagicMock(return_value=[0, -1.5e-3])
    plugin._k6221 = MagicMock()
    plugin._lockins = [MagicMock()]

    with pytest.raises(ValueError, match="fixed range limit"):
        plugin.configure()

    assert not plugin._k6221.mock_calls


def test_old_common_filters_migrate_with_per_entry_overrides(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    saved = plugin.to_json()
    saved.update(filter_slope=24, input_coupling="DC", line_filter="BOTH")
    saved["lockins"] = [
        {"label": "old"},
        {"label": "new", "filter_slope": 6, "line_filter": "LINE"},
    ]
    restored = BasePlugin.from_json(saved)
    old, new = restored._lockin_entries
    assert old.reset_lockin is True
    assert old.auto_sensitivity_min is None
    assert old.auto_sensitivity_max is None
    new.reset_lockin = False
    assert (old.filter_slope, old.input_coupling, old.line_filter) == (
        24,
        LockInInputCoupling.DC,
        LockInLineFilter.BOTH,
    )
    assert (new.filter_slope, new.input_coupling, new.line_filter) == (
        6,
        LockInInputCoupling.DC,
        LockInLineFilter.LINE,
    )
    assert old.input_source is LockInInputSource.A_MINUS_B
    new.input_source = LockInInputSource.A
    current = restored.to_json()
    assert not {"filter_slope", "input_coupling", "line_filter"}.intersection(current)
    round_trip = BasePlugin.from_json(json.loads(json.dumps(current)))
    assert [entry.to_json() for entry in round_trip._lockin_entries] == [
        old.to_json(),
        new.to_json(),
    ]


def test_configuration_applies_independent_input_and_filter_settings(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    entries = [
        LockInEntry(input_source=LockInInputSource.A, filter_slope=6),
        LockInEntry(
            input_source=LockInInputSource.A_MINUS_B,
            filter_slope=24,
            input_coupling=LockInInputCoupling.DC,
            line_filter=LockInLineFilter.BOTH,
        ),
    ]
    for entry in entries:
        lockin = MagicMock()
        plugin._configure_one_lockin(entry, lockin)
        lockin.set_input_source.assert_called_once_with(entry.input_source)
        lockin.set_filter_slope.assert_called_once_with(entry.filter_slope)
        lockin.set_input_coupling.assert_called_once_with(entry.input_coupling)
        lockin.set_line_filter.assert_called_once_with(entry.line_filter)


def test_controls_edit_only_the_selected_lockin(qapp, managed_qt_widget):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._lockin_entries.append(LockInEntry(label="second"))
    widget = managed_qt_widget(plugin._plugin_config_tabs())
    table = widget.findChild(QTableWidget)
    rows = {table.verticalHeaderItem(row).text(): row for row in range(table.rowCount())}
    for label, value in (
        ("Filter slope", 24),
        ("Coupling", LockInInputCoupling.DC),
        ("Line filter", LockInLineFilter.BOTH),
        ("Input", LockInInputSource.A),
    ):
        combo = table.cellWidget(rows[label], 1)
        combo.setCurrentIndex(combo.findData(value))
    first, second = plugin._lockin_entries
    table.cellWidget(rows["Reset Lockin"], 1).setChecked(False)
    assert second.reset_lockin is False
    assert first.to_json() == LockInEntry().to_json()
    assert (
        second.filter_slope,
        second.input_coupling,
        second.line_filter,
        second.input_source,
    ) == (24, LockInInputCoupling.DC, LockInLineFilter.BOTH, LockInInputSource.A)
    labels = [label.text() for label in widget.findChildren(QLabel)]
    assert "Filter slope:" not in labels
    assert table.cellWidget(rows["Input"], 0).findData(LockInInputSource.B) == -1


@pytest.mark.parametrize("model", list(LockInModel))
@pytest.mark.parametrize("source", [LockInInputSource.I_1MOHM, LockInInputSource.I_100MOHM])
def test_current_input_ranges_configure_and_auto_range_in_amperes(qapp, model, source):
    plugin = Keithley6221_MultiSR830Plugin()
    values = _lockin_sensitivities(model, source)
    entry = LockInEntry(
        model=model,
        input_source=source,
        sensitivity=values[8],
        auto_sensitivity=False,
        auto_range_enabled=True,
    )
    plugin._validate_lockin_entry(0, entry)
    lockin = MagicMock()
    plugin._configure_one_lockin(entry, lockin)
    scale = 1e-6 if model is LockInModel.SR830 else 1.0
    assert lockin.set_sensitivity.call_args.args[0] == pytest.approx(values[8] / scale)
    entry.auto_sensitivity = True
    lockin.get_sensitivity.return_value = values[8] / scale
    plugin._configure_one_lockin(entry, lockin)
    assert entry.current_sensitivity == pytest.approx(values[8])
    plugin._apply_auto_sensitivity_one_lockin(entry, lockin, LockInReading({}, 0.0), values)
    assert entry.current_sensitivity == values[7]
    assert lockin.set_sensitivity.call_args.args[0] == pytest.approx(values[7] / scale)
    plugin._lockin_entries = [entry]
    plugin._resistance_enabled = True
    assert [(spec.unit, spec.derived_resistance) for spec in plugin._channel_specs()] == [
        ("A", False)
    ]
    assert not any(name.endswith(".resistance") for name in plugin.reported_values())
    assert not any(name.endswith(".resistance") for name in plugin.reported_value_units())


def test_readback_updates_each_instrument_without_overwriting_its_neighbour(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._lockin_entries.append(LockInEntry(label="second", auto_range_enabled=True))
    settings = dict(
        time_constant=1.0,
        filter_slope=24,
        input_coupling=LockInInputCoupling.DC,
        line_filter=LockInLineFilter.LINE,
        input_source=LockInInputSource.A,
        sensitivity=1e-3,
        harmonic=1,
        phase=0.0,
        offsets={},
    )
    plugin._apply_read_lockin_settings(1, settings)
    assert plugin._lockin_entries[0].to_json() == LockInEntry().to_json()
    assert plugin._lockin_entries[1].input_source is LockInInputSource.A
    assert plugin._lockin_entries[1].filter_slope == 24
    assert not plugin._lockin_entries[1].auto_sensitivity
    assert plugin._lockin_entries[1].auto_range_enabled


@pytest.mark.parametrize("model", list(LockInModel))
@pytest.mark.parametrize("reset", [False, True])
def test_reset_option_controls_connection_and_configuration(qapp, model, reset):
    plugin = Keithley6221_MultiSR830Plugin()
    entry = LockInEntry(model=model, reset_lockin=reset)
    lockin = MagicMock()
    lockin.identify.return_value = model.value
    with (
        patch(
            "stoner_measurement.plugins.trace.k6221_multi_sr830.GpibTransport.from_resource_string"
        ),
        patch(
            "stoner_measurement.plugins.trace.k6221_multi_sr830._lockin_driver_class",
            return_value=MagicMock(return_value=lockin),
        ),
    ):
        plugin._connect_one_lockin(entry)
        assert lockin.reset.call_count == int(reset)
        plugin._configure_one_lockin(entry, lockin)
        assert lockin.reset.call_count == 2 * int(reset)
        plugin._connect_one_lockin(entry, reset=False)
        assert lockin.reset.call_count == 2 * int(reset)
    lockin.set_time_constant.assert_called_once_with(plugin._time_constant)
    calls = [item[0] for item in lockin.method_calls]
    if model is LockInModel.SR830 and reset:
        assert calls.index("reset") < calls.index("wait_for_ifc") < calls.index("set_reference_source")
        assert lockin.wait_for_ifc.call_count == 2
    else:
        lockin.wait_for_ifc.assert_not_called()
    assert calls.index("wait_for_settle") < calls.index("auto_gain")


@pytest.mark.parametrize("model", list(LockInModel))
@pytest.mark.parametrize(
    "observations, fails",
    [
        ([True, False, False], False),
        ([True, True, True, False, False], False),
        ([True, False, True, False, False], False),
        ([True] * 11, True),
        ([True] * 10 + [False], True),
        ([True] * 9 + [False, False], False),
        ([False], False),
    ],
)
def test_configuration_overload_requires_confirmed_recovery(qapp, model, observations, fails):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._lockin_entries[0].model = model
    plugin._time_constant = 0.1
    lockin = MagicMock()
    if model is LockInModel.SR830:
        bad, good = SRS830LIAStatus.FILTER_OVERLOAD, SRS830LIAStatus.NONE
        read = lockin.read_lia_status
    else:
        bad, good = SR7265Status.OVERLOAD, SR7265Status(0)
        read = lockin.read_status
    statuses = [bad if overloaded else good for overloaded in observations]
    if model is LockInModel.SR830:
        statuses = statuses[:1] + [status for value in statuses[1:] for status in (value, value)]
    read.side_effect = statuses
    plugin._lockins = [lockin]
    with patch("stoner_measurement.plugins.trace.k6221_multi_sr830.time.sleep") as sleep:
        if fails:
            with pytest.raises(RuntimeError, match="overloaded after configuration"):
                plugin._clear_configuration_lia_status()
        else:
            plugin._clear_configuration_lia_status()
    assert read.call_count == len(statuses)
    waits = [call.args[0] for call in sleep.call_args_list]
    expected = (
        [0.1] + [value for _ in observations[1:] for value in (0.3, 0.1)]
        if model is LockInModel.SR830
        else [0.3] * (len(observations) - 1)
    )
    assert waits == pytest.approx(expected)
    assert lockin.clear.call_count == (len(observations) if model is LockInModel.SR830 else 0)
    lockin.reset.assert_not_called()
    if model is LockInModel.SR7265 and not fails:
        lockin.check_measurement_status.assert_called_once_with(good)


@pytest.mark.parametrize("multiple,expected", [(0, 3), (3, 3), (5, 5)])
def test_configuration_recovery_respects_time_constant_and_cooldown(qapp, multiple, expected):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._time_constant = 1.0
    plugin._read_rate_multiple = multiple
    assert plugin._configuration_overload_interval() == expected


def test_stopping_during_the_filter_wait_aborts_auto_offset(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin.sequence_engine = MagicMock()
    thread = plugin.sequence_engine._thread
    thread.isRunning.return_value = True
    thread._stop_event.wait.return_value = True
    plugin._k6221 = MagicMock()
    lockin = MagicMock(spec=SRS830)
    lockin.wait_for_settle.side_effect = lambda *, multiples, wait: wait(10.0)
    plugin._lockins = [lockin]

    with pytest.raises(KeyboardInterrupt, match="waiting for a lock-in to settle"):
        plugin.auto_offset()

    thread._stop_event.wait.assert_called_once_with(10.0)
    lockin.auto_offset_channel.assert_not_called()
    plugin._k6221.enable_output.assert_called_with(False)


def test_7265_status_check_does_not_send_scpi_clear(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._lockin_entries[0].model = LockInModel.SR7265
    lockin = MagicMock()
    plugin._lockins = [lockin]
    plugin._clear_configuration_lia_status()
    lockin.write.assert_not_called()
    lockin.check_measurement_status.assert_called_once_with(lockin.read_status.return_value)


@pytest.mark.parametrize("model", list(LockInModel))
def test_current_range_readback_rounding_does_not_disable_auto_ranging(qapp, model):
    plugin = Keithley6221_MultiSR830Plugin()
    entry = LockInEntry(
        model=model,
        input_source=LockInInputSource.I_1MOHM,
        sensitivity=5e-14,
        auto_range_enabled=True,
    )
    plugin._validate_lockin_entry(0, entry)
    lockin = MagicMock()
    plugin._apply_auto_sensitivity_one_lockin(
        entry, lockin, LockInReading({}, 0.0), _lockin_sensitivities(model, entry.input_source)
    )
    assert entry.current_sensitivity == pytest.approx(2e-14, abs=0)
    lockin.set_sensitivity.assert_called_once()


@patch(f"{_PLUGIN_MODULE}.QMessageBox.warning")
def test_higher_harmonic_warns_only_when_startup_uses_instrument_auto_gain(
    warning, managed_plugin_config_tabs
):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._lockin_entries.append(LockInEntry(label="Second lock-in", harmonic=2))
    settings = dict(managed_plugin_config_tabs(plugin))["Settings"]
    table = settings.findChild(QTableWidget)
    rows = {table.verticalHeaderItem(row).text(): row for row in range(table.rowCount())}
    first_harmonic = table.cellWidget(rows["Harmonic"], 0)
    second_harmonic = table.cellWidget(rows["Harmonic"], 1)
    second_sensitivity = table.cellWidget(rows["Sensitivity"], 1)
    second_auto_range = table.cellWidget(rows["Auto-ranging"], 1)
    warning.assert_not_called()

    first_harmonic.setValue(2)
    warning.assert_called_once_with(
        table,
        "Lock-in overload risk",
        "Instrument auto gain for startup sensitivity at harmonics above 1 "
        "can leave the lock-in in overload.\n\n"
        "With Auto-ranging enabled, configuration skips instrument auto gain "
        "and starts at the largest allowed range.",
    )
    assert plugin._lockin_entries[0].harmonic == 2
    warning.reset_mock()

    first_harmonic.setValue(3)
    second_sensitivity.setFloatValue(1e-3)
    second_harmonic.setValue(3)
    second_auto_range.click()
    second_sensitivity.setCurrentIndex(second_sensitivity.findText("Auto"))
    second_harmonic.setValue(1)
    second_harmonic.setValue(2)
    warning.assert_not_called()

    second_auto_range.click()
    warning.assert_called_once()
    assert not plugin._lockin_entries[1].auto_range_enabled
    warning.reset_mock()

    second_sensitivity.setFloatValue(1e-3)
    second_sensitivity.setCurrentIndex(second_sensitivity.findText("Auto"))
    warning.assert_called_once()
    assert plugin._lockin_entries[1].auto_sensitivity
    warning.reset_mock()

    second_auto_range.click()
    warning.assert_not_called()


def test_auto_range_controls_are_in_each_lockin_column(managed_plugin_config_tabs):
    plugin = Keithley6221_MultiSR830Plugin()
    voltage = plugin._lockin_entries[0]
    current = LockInEntry(
        label="Current",
        resource="GPIB0::9::INSTR",
        model=LockInModel.SR7265,
        input_source=LockInInputSource.I_100MOHM,
        sensitivity=1e-10,
    )
    plugin._lockin_entries.append(current)
    settings = dict(managed_plugin_config_tabs(plugin))["Settings"]
    table = settings.findChild(QTableWidget)
    rows = {table.verticalHeaderItem(row).text(): row for row in range(table.rowCount())}
    voltage_check = table.cellWidget(rows["Auto-ranging"], 0)
    current_check = table.cellWidget(rows["Auto-ranging"], 1)
    low_ratio = table.cellWidget(rows["Low ratio"], 0)
    high_ratio = table.cellWidget(rows["High ratio"], 0)
    lower = table.cellWidget(rows["Min. range"], 0)
    upper = table.cellWidget(rows["Max. range"], 0)
    assert all(not editor.isEnabled() for editor in (low_ratio, high_ratio, lower, upper))

    voltage_check.click()
    assert voltage.auto_range_enabled
    assert all(editor.isEnabled() for editor in (low_ratio, high_ratio, lower, upper))
    assert not table.cellWidget(rows["Low ratio"], 1).isEnabled()
    voltage_ranges = _lockin_sensitivities(voltage.model, voltage.input_source)
    assert (lower.currentData(), upper.currentData()) == (voltage_ranges[0], voltage_ranges[-1])
    low_ratio.setValue(0.2)
    lower.setFloatValue(1e-4)

    current_check.click()
    current_lower = table.cellWidget(rows["Min. range"], 1)
    current_upper = table.cellWidget(rows["Max. range"], 1)
    current_ranges = _lockin_sensitivities(current.model, current.input_source)
    assert (current_lower.currentData(), current_upper.currentData()) == (
        current_ranges[0],
        current_ranges[-1],
    )
    assert current_lower.currentText().endswith("A")
    current_upper.setCurrentIndex(current_upper.count() - 2)
    assert lower.currentData() == 1e-4
    assert upper.currentData() == voltage_ranges[-1]

    voltage_check.click()
    assert not voltage.auto_range_enabled
    assert all(not editor.isEnabled() for editor in (low_ratio, high_ratio, lower, upper))
    assert current_lower.isEnabled()

    saved = json.loads(json.dumps(plugin.to_json()))
    restored_voltage, restored_current = BasePlugin.from_json(saved)._lockin_entries
    assert restored_voltage.auto_sensitivity_min == 1e-4
    assert restored_voltage.auto_sensitivity_low == 0.2
    assert not restored_voltage.auto_range_enabled
    assert restored_current.auto_sensitivity_max == current_ranges[-2]
    assert restored_current.auto_sensitivity_low == 0.1
    assert restored_current.auto_range_enabled

    input_combo = table.cellWidget(rows["Input"], 0)
    input_combo.setCurrentIndex(input_combo.findData(LockInInputSource.I_1MOHM))
    assert voltage.auto_sensitivity_min is None
    assert table.cellWidget(rows["Min. range"], 0).currentText().endswith("A")


def test_legacy_ranging_preserves_effective_enables_and_copies_ratio_expressions(qapp):
    saved = Keithley6221_MultiSR830Plugin().to_json()
    saved.update(
        auto_sensitivity_enabled=True,
        auto_sensitivity_low="noise_fraction",
        auto_sensitivity_high=0.8,
    )
    saved["lockins"] = [
        {"label": "Auto startup", "auto_sensitivity": True},
        {"label": "Manual startup", "sensitivity": 0.1, "auto_sensitivity": False},
        {"label": "Explicit enable", "auto_sensitivity": False, "auto_range_enabled": True},
    ]

    restored = BasePlugin.from_json(saved)

    assert [entry.auto_range_enabled for entry in restored._lockin_entries] == [True, False, True]
    assert [entry.auto_sensitivity_low for entry in restored._lockin_entries] == [
        "noise_fraction"
    ] * 3
    assert all(entry.auto_sensitivity_high == 0.8 for entry in restored._lockin_entries)
    assert "auto_sensitivity_enabled" not in restored.to_json()


def test_each_lockin_applies_its_own_ratio(qapp, engine):
    plugin = Keithley6221_MultiSR830Plugin()
    engine.add_plugin("lockin_trace", plugin)
    plugin.engine_namespace["low_ratio"] = 0.3
    first = LockInEntry(auto_range_enabled=True, auto_sensitivity_low="low_ratio")
    second = LockInEntry(resource="GPIB0::9::INSTR", auto_range_enabled=True)
    plugin._lockin_entries = [first, second]
    first_driver, second_driver = plugin._lockins = [MagicMock(), MagicMock()]
    readings = {entry.resource: LockInReading({}, 2e-4) for entry in (first, second)}

    plugin._apply_auto_sensitivity(readings)

    first_driver.set_sensitivity.assert_called_once_with(5e-4)
    second_driver.set_sensitivity.assert_not_called()


@pytest.mark.parametrize(
    "minimum, maximum, message", [(5e-4, 1e-4, "exceeds"), (3e-4, 1e-3, "supported")]
)
def test_auto_range_bound_validation(qapp, minimum, maximum, message):
    entry = LockInEntry(
        auto_range_enabled=True, auto_sensitivity_min=minimum, auto_sensitivity_max=maximum
    )
    with pytest.raises(ValueError, match=message):
        Keithley6221_MultiSR830Plugin._validate_lockin_entry(1, entry)


def test_configure_starts_on_the_largest_allowed_range(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    entry = LockInEntry(
        auto_range_enabled=True, auto_sensitivity_min=1e-4, auto_sensitivity_max=5e-4
    )
    lockin = MagicMock()

    plugin._configure_one_lockin(entry, lockin)

    lockin.auto_gain.assert_not_called()
    lockin.set_sensitivity.assert_called_once_with(5e-4)
    assert entry.current_sensitivity == 5e-4


@pytest.mark.parametrize("model", list(LockInModel))
@pytest.mark.parametrize("maximum_index", [-1, -3])
def test_configure_higher_harmonic_ranges_down_from_maximum_without_auto_gain(
    qapp, model, maximum_index
):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._time_constant = 0.1
    plugin._k6221 = MagicMock()
    entry = plugin._lockin_entries[0]
    entry.model = model
    entry.harmonic = 2
    entry.auto_range_enabled = True
    ranges = _lockin_sensitivities(model, entry.input_source)
    maximum = ranges[maximum_index]
    next_range = ranges[maximum_index - 1]
    if maximum_index != -1:
        entry.auto_sensitivity_max = maximum
    lockin = MagicMock()
    plugin._lockins = [lockin]
    lockin.read_lia_status.return_value = SRS830LIAStatus.NONE
    lockin.read_status.return_value = SR7265Status(0)
    lockin.measure_outputs.return_value = {LockInOutput.R: next_range * 0.15}

    with patch(f"{_PLUGIN_MODULE}.time.sleep"):
        plugin.configure()

    lockin.auto_gain.assert_not_called()
    assert lockin.set_sensitivity.call_args_list == [call(maximum), call(next_range)]
    assert entry.current_sensitivity == next_range


def test_configure_ranges_on_settled_startup_signal_before_calculating_offsets(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._time_constant = 0.1
    plugin._read_rate_multiple = 6
    source = plugin._k6221 = MagicMock()
    entry = plugin._lockin_entries[0]
    entry.auto_range_enabled = True
    entry.offset_auto = True
    entry.auto_offsets["X"] = 10.0  # From the previous configuration.
    fixed = LockInEntry(label="Fixed", resource="GPIB0::9::INSTR", auto_sensitivity=False)
    manual = LockInEntry(
        label="Manual",
        resource="GPIB0::10::INSTR",
        auto_sensitivity=False,
        auto_range_enabled=True,
        offset_pct=5.0,
    )
    plugin._lockin_entries.extend((fixed, manual))
    lockin, fixed_driver, manual_driver = plugin._lockins = [MagicMock() for _ in range(3)]
    lockin.get_sensitivity.return_value = 1e-4
    lockin.last_lia_status = SRS830LIAStatus.NONE
    lockin.read_lia_status.side_effect = [SRS830LIAStatus.FILTER_OVERLOAD] + [SRS830LIAStatus.NONE] * 3
    lockin.measure_outputs.side_effect = [
        {LockInOutput.R: 1e-6},
        {LockInOutput.R: 1e-4},
        {LockInOutput.X: 1e-4},
    ]
    events = MagicMock()
    events.attach_mock(source.enable_output, "output")
    events.attach_mock(lockin.auto_gain, "auto_gain")
    events.attach_mock(lockin.measure_outputs, "read")
    events.attach_mock(lockin.set_sensitivity, "set_range")
    events.attach_mock(lockin.clear, "clear")
    lockin.wait_for_settle.side_effect = lambda *, multiples, wait: events.settle(multiples)

    with patch(f"{_PLUGIN_MODULE}.time.sleep", events.wait):
        plugin.configure()

    events.assert_has_calls(
        [
            call.auto_gain(),
            call.output(True),
            call.settle(6),
            call.clear(),
            call.wait(0.1),
            call.read((LockInOutput.R,)),
            call.set_range(2e-4),
            call.wait(pytest.approx(0.6)),
            call.clear(),
            call.wait(0.1),
            call.read((LockInOutput.R,)),
        ]
    )
    lockin.set_output_offset.assert_called_once_with(
        LockInOutputChannel.X, 50.0, LockInExpandFactor.X1
    )
    assert entry.current_sensitivity == 2e-4
    assert entry.sensitivity == 1e-3
    fixed_driver.measure_outputs.assert_not_called()
    manual_driver.measure_outputs.assert_not_called()
    manual_driver.set_sensitivity.assert_called_once_with(manual.sensitivity)


def test_configure_7265_at_range_limit_still_checks_overload_recovery(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._time_constant = 0.1
    plugin._k6221 = MagicMock()
    entry = plugin._lockin_entries[0]
    entry.model = LockInModel.SR7265
    entry.auto_range_enabled = True
    entry.auto_sensitivity_max = 1e-4
    lockin = MagicMock()
    plugin._lockins = [lockin]
    lockin.measure_outputs.side_effect = SR7265Error("overload", status=SR7265Status.OVERLOAD)
    lockin.read_status.side_effect = [SR7265Status.OVERLOAD, SR7265Status(0), SR7265Status(0)]

    with patch(f"{_PLUGIN_MODULE}.time.sleep"):
        plugin.configure()

    lockin.set_sensitivity.assert_called_once_with(1e-4)
    lockin.measure_outputs.assert_called_once_with((LockInOutput.R,))
    lockin.check_measurement_status.assert_called_once_with(SR7265Status(0))


def test_auto_range_returns_to_bounds_tightened_after_configuration(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    entry = plugin._lockin_entries[0]
    entry.auto_range_enabled = True
    entry.auto_sensitivity_max = 1e-4
    lockin = MagicMock()
    lockin.measure_outputs.return_value = {LockInOutput.R: 1e-3, LockInOutput.X: 1e-3}
    plugin._lockins = [lockin]

    with patch(f"{_PLUGIN_MODULE}.time.sleep"):
        plugin._read_settled_lockins()

    lockin.set_sensitivity.assert_called_once_with(1e-4)
    assert lockin.measure_outputs.call_count == 2


@pytest.mark.parametrize(
    "start, magnitude, multiple, steps, wait",
    [(1e-4, 4e-3, 2, [2e-4, 5e-4], 0.5), (5e-4, 0.0, 8, [2e-4, 1e-4], 0.8)],
)
def test_trace_steps_to_its_bound_and_records_the_settled_reading(
    qapp, start, magnitude, multiple, steps, wait
):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._time_constant = 0.1
    plugin._read_rate_multiple = multiple
    plugin._sweep_values = np.array([1.0])
    plugin._k6221 = MagicMock()
    entry = plugin._lockin_entries[0]
    entry.sensitivity = start
    entry.auto_range_enabled = True
    entry.auto_sensitivity = False
    entry.auto_sensitivity_min = 1e-4
    entry.auto_sensitivity_max = 5e-4
    lockin = MagicMock()
    plugin._lockins = [lockin]
    lockin.measure_outputs.side_effect = [
        {LockInOutput.R: magnitude, LockInOutput.X: value} for value in (1e-6, 2e-6, 3e-6)
    ]
    events = MagicMock()
    events.attach_mock(lockin.measure_outputs, "read")
    events.attach_mock(lockin.set_sensitivity, "set_range")

    with patch(f"{_PLUGIN_MODULE}.time.sleep", events.wait):
        _, channels, _ = plugin._acquire_trace({})

    read = call.read((LockInOutput.X, LockInOutput.R))
    assert events.mock_calls == [
        read,
        call.set_range(steps[0]),
        call.wait(wait),
        read,
        call.set_range(steps[1]),
        call.wait(wait),
        read,
    ]
    assert entry.current_sensitivity == steps[-1]
    assert entry.sensitivity == start
    assert channels[entry.label] == [3e-6]
    lockin.clear.assert_not_called()


def test_auto_range_keeps_larger_range_when_adjacent_ranges_straddle_ratios(qapp):
    plugin = Keithley6221_MultiSR830Plugin()
    entry = plugin._lockin_entries[0]
    entry.auto_range_enabled = True
    entry.auto_sensitivity_low = 0.5
    entry.auto_sensitivity_high = 0.8
    entry.sensitivity = 2e-4
    lockin = MagicMock()
    plugin._lockins = [lockin]
    lockin.measure_outputs.return_value = {LockInOutput.R: 1.8e-4, LockInOutput.X: 1.7e-4}

    with patch(f"{_PLUGIN_MODULE}.time.sleep"):
        readings = plugin._read_settled_lockins()

    lockin.set_sensitivity.assert_called_once_with(5e-4)
    assert lockin.measure_outputs.call_count == 2
    assert readings[entry.resource].output_values[LockInOutput.X] == 1.7e-4


@pytest.mark.parametrize(
    "status, summary, at_maximum",
    [
        (SRS830LIAStatus.INPUT_OR_RESERVE_OVERLOAD, 0, False),
        (SRS830LIAStatus.FILTER_OVERLOAD, 0, False),
        (SRS830LIAStatus.OUTPUT_OVERLOAD, 8, False),
        (SRS830LIAStatus.OUTPUT_OVERLOAD, 0, True),
    ],
)
def test_sr830_overload_overrides_a_low_magnitude(qapp, monkeypatch, status, summary, at_maximum):
    plugin = Keithley6221_MultiSR830Plugin()
    plugin._time_constant = 0.1
    entry = plugin._lockin_entries[0]
    entry.auto_range_enabled = True
    entry.sensitivity = 1e-4
    entry.auto_sensitivity_max = 1e-4 if at_maximum else 2e-4
    responses = [b"1e-6,1e-6\n", f"{status.value}\n".encode()]
    if not at_maximum:
        responses.extend([b"2e-6,2e-6\n", b"0\n"])
    transport = NullTransport(responses=responses)
    transport.open()
    lockin = SRS830(transport=transport)
    summary_bytes = iter((summary, 0))
    monkeypatch.setattr(lockin, "read_status_byte", lambda: next(summary_bytes))
    plugin._lockins = [lockin]

    waits = []

    def record_wait(delay):
        waits.append((delay, transport.write_log.copy()))

    with patch(f"{_PLUGIN_MODULE}.time.sleep", side_effect=record_wait):
        reading = plugin._read_settled_lockins()[entry.resource]

    commands = [b"SNAP?1,3\n", b"LIAS?\n"]
    if at_maximum:
        assert waits == []
        assert entry.current_sensitivity == 1e-4
        assert reading.output_values[LockInOutput.X] == 1e-6
    else:
        commands.append(b"SENS 15\n")
        assert waits == [(0.5, commands), (0.1, [*commands, b"*CLS\n"])]
        commands.extend([b"*CLS\n", b"SNAP?1,3\n", b"LIAS?\n"])
        assert entry.current_sensitivity == 2e-4
        assert reading.output_values[LockInOutput.X] == 2e-6
    assert transport.write_log == commands


@pytest.mark.parametrize("recovers", [True, False])
def test_7265_overload_can_range_up_but_remains_an_error_at_maximum(qapp, recovers):
    plugin = Keithley6221_MultiSR830Plugin()
    entry = plugin._lockin_entries[0]
    entry.auto_range_enabled = True
    entry.model = LockInModel.SR7265
    entry.sensitivity = 1e-4
    entry.auto_sensitivity_max = 2e-4
    overload = SR7265Error("overload", status=SR7265Status.OVERLOAD)
    good = {LockInOutput.R: 1e-4, LockInOutput.X: 1e-4}
    lockin = MagicMock()
    lockin.measure_outputs.side_effect = [overload, good if recovers else overload]
    plugin._lockins = [lockin]

    with patch(f"{_PLUGIN_MODULE}.time.sleep"):
        if recovers:
            assert plugin._read_settled_lockins()[entry.resource].ratio_signal == 1e-4
        else:
            with pytest.raises(SR7265Error, match="overload"):
                plugin._read_settled_lockins()

    lockin.set_sensitivity.assert_called_once_with(2e-4)
    lockin.clear.assert_not_called()


@pytest.mark.parametrize("overrides", [{"filter_slope": 1}, {"input_source": LockInInputSource.B}])
def test_invalid_per_instrument_settings_rejected(qapp, overrides):
    with pytest.raises(ValueError):
        Keithley6221_MultiSR830Plugin._validate_lockin_entry(0, LockInEntry(**overrides))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
