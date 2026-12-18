"""Configure a DAQ magnet instance and discover its NI MAX resources."""

from __future__ import annotations

from collections.abc import Mapping
from concurrent.futures import Future
from threading import Thread

from qtpy.QtCore import QTimer
from qtpy.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from stoner_measurement.instruments.daq_magnet_profile import MagnetProfile
from stoner_measurement.ui.font_aware_tabs import FontAwareTabWidget
from stoner_measurement.ui.widgets import SISpinBox
from stoner_measurement.ui.widgets.daqmx_task_widget import (
    DaqmxChannelFamily,
    DaqmxTaskKind,
    discover_daqmx_system,
)


def _number(value, unit="") -> SISpinBox:
    return SISpinBox(value=float(value), suffix=unit, siPrefix=bool(unit), decimals=8)


def _select(combo, options, value) -> None:
    combo.clear()
    for text, data in options:
        combo.addItem(text, data)
    if value and combo.findData(value) < 0:
        label = " / ".join(value.values()) if isinstance(value, dict) else str(value)
        combo.addItem(label, value)
    index = combo.findData(value)
    combo.setCurrentIndex(max(0, index))


def _source_options(snapshot, *, output: bool):
    kind = DaqmxTaskKind.OUTPUT if output else DaqmxTaskKind.ACQUISITION
    options = [("Select a channel" if output else "None", {})]
    for device in snapshot.devices:
        physical = device.analog_outputs if output else device.analog_inputs
        options.extend((name, {"channel": name}) for name in physical)
    for resource in snapshot.global_channels:
        if resource.task_kind == kind and resource.channel_family == DaqmxChannelFamily.ANALOG:
            options.append((f"MAX channel · {resource.name}", {"global_channel": resource.name}))
    for resource in snapshot.saved_tasks:
        channels = resource.analog_outputs if output else resource.analog_inputs
        for channel in channels:
            options.append(
                (
                    f"MAX task · {resource.name} / {channel}",
                    {"task": resource.name, "task_channel": channel},
                )
            )
    return options


class _VoltageSettings(QWidget):
    """Select a channel and its calibration for one analogue signal."""

    def __init__(self, settings, limits, *, output=False, required=False):
        super().__init__()
        self.output = output
        self.required = required
        if isinstance(settings, str):
            settings = {"channel": settings}
        settings = settings or {}
        form = QFormLayout(self)
        self.source = QComboBox(self)
        source = {
            key: settings[key]
            for key in ("channel", "global_channel", "task", "task_channel")
            if key in settings
        }
        _select(self.source, [("Select a channel" if required else "None", {})], source)
        form.addRow("DAQmx channel", self.source)
        self.scale = QComboBox(self)
        self.scale.setToolTip("Use the selected MAX scale or inherit the channel's attached scale.")
        _select(self.scale, [("Use channel scale if defined", "")], settings.get("scale", ""))
        form.addRow("NI MAX scale", self.scale)
        low, high = settings.get("limits", limits)
        self.low, self.high = _number(low, "V"), _number(high, "V")
        form.addRow("Minimum DAQ voltage", self.low)
        form.addRow("Maximum DAQ voltage", self.high)
        self.terminal = QComboBox(self)
        if not output:
            _select(
                self.terminal,
                [
                    ("Use channel setting", ""),
                    ("Default", "DEFAULT"),
                    ("Referenced single-ended", "RSE"),
                    ("Non-referenced single-ended", "NRSE"),
                    ("Differential", "DIFF"),
                    ("Pseudo-differential", "PSEUDO_DIFF"),
                ],
                settings.get("terminal") or "",
            )
            form.addRow("Terminal configuration", self.terminal)
            self.gain = _number(settings.get("gain", 1.0))
            self.offset = _number(settings.get("offset", 0.0))
            form.addRow("Manual gain", self.gain)
            form.addRow("Manual offset", self.offset)

    def discover(self, snapshot):
        _select(
            self.source, _source_options(snapshot, output=self.output), self.source.currentData()
        )
        _select(
            self.scale,
            [("Use channel scale if defined", ""), *((name, name) for name in snapshot.scales)],
            self.scale.currentData(),
        )

    def settings(self):
        source = self.source.currentData()
        if not source:
            if self.required:
                raise ValueError("Select the programming output and feedback channels.")
            return None
        result = dict(source)
        if scale := self.scale.currentData():
            result["scale"] = scale
        if not self.output:
            result["limits"] = [float(self.low.value()), float(self.high.value())]
            result["gain"] = float(self.gain.value())
            result["offset"] = float(self.offset.value())
            if terminal := self.terminal.currentData():
                result["terminal"] = terminal
        return result


class DaqMagnetSettingsDialog(QDialog):
    """Edit a staged DAQ profile without opening a controller connection."""

    def __init__(self, label, settings: Mapping, parent=None, *, discover=discover_daqmx_system):
        super().__init__(parent)
        self.setWindowTitle("Configure DAQ Magnet")
        self.setMinimumWidth(510)
        self.label = label
        self.settings = dict(settings)
        self._discover = discover
        self._discovery = None
        self._timer = QTimer(self)
        self._timer.setInterval(75)
        self._timer.timeout.connect(self._poll_discovery)
        self._snapshot = None

        layout = QVBoxLayout(self)
        self.tabs = FontAwareTabWidget(self)
        self.tabs.addTab(self._general_tab(settings), "General")
        self.tabs.addTab(self._channels_tab(settings), "Channels")
        self.tabs.addTab(self._limits_tab(settings), "Limits")
        self.tabs.addTab(self._reversal_tab(settings.get("reversal") or {}), "Reversal")
        layout.addWidget(self.tabs)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.backend.currentIndexChanged.connect(self._backend_changed)
        QTimer.singleShot(0, self._backend_changed)

    def _general_tab(self, settings):
        page = QWidget(self)
        form = QFormLayout(page)
        self.name_edit = QLineEdit(self.label, page)
        form.addRow("Menu label", self.name_edit)
        self.backend = QComboBox(page)
        _select(
            self.backend,
            [("Simulator", "simulated"), ("NI-DAQmx", "nidaqmx")],
            settings.get("backend", "simulated"),
        )
        form.addRow("Backend", self.backend)
        self.programming = QComboBox(page)
        _select(
            self.programming,
            [("Supply current", "current"), ("Supply voltage", "voltage")],
            settings.get("command_kind", "current"),
        )
        form.addRow("Supply programming mode", self.programming)
        self.calibration = QLineEdit(str(settings.get("calibration", "")), page)
        form.addRow("Calibration revision", self.calibration)
        self.commissioned = QCheckBox("Confirm this hardware profile has been commissioned", page)
        self.commissioned.setChecked(settings.get("commissioned") is True)
        form.addRow(self.commissioned)
        return page

    def _channels_tab(self, settings):
        page = QWidget(self)
        layout = QVBoxLayout(page)
        header = QHBoxLayout()
        self.signal = QComboBox(page)
        self.channel_pages = QStackedWidget(page)
        self.channels = {}
        for key, title in (
            ("output", "Programming output"),
            ("feedback", "Programming voltage readback"),
            ("field", "Field readback"),
            ("current", "Supply current readback"),
            ("voltage", "Supply voltage readback"),
        ):
            output = key == "output"
            editor = _VoltageSettings(
                settings.get(key),
                settings.get("output_limits", (-5.0, 5.0)) if output else (-10.0, 10.0),
                output=output,
                required=key in {"output", "feedback"},
            )
            self.channels[key] = editor
            self.signal.addItem(title)
            self.channel_pages.addWidget(editor)
        self.signal.currentIndexChanged.connect(self.channel_pages.setCurrentIndex)
        self.refresh = QPushButton("Refresh NI MAX", page)
        self.refresh.clicked.connect(self._refresh)
        header.addWidget(self.signal, 1)
        header.addWidget(self.refresh)
        layout.addLayout(header)
        layout.addWidget(self.channel_pages)
        self.discovery_status = QLabel(page)
        self.discovery_status.setWordWrap(True)
        layout.addWidget(self.discovery_status)
        layout.addStretch(1)
        return page

    def _limits_tab(self, settings):
        page = QWidget(self)
        form = QFormLayout(page)
        self.fields = {}
        low, high = settings.get("field_limits", (-1.0, 1.0))
        for key, label, default, unit in (
            ("field_min", "Minimum field", low, "T"),
            ("field_max", "Maximum field", high, "T"),
            ("safe_field", "Safe field", 0.0, "T"),
            ("maximum_rate", "Maximum field rate", 2.0, "T/s"),
            ("sample_rate", "DAQ sample rate", 100.0, "Hz"),
            ("settle_tolerance", "Field tolerance", 0.005, "T"),
            ("settle_dwell", "Settling dwell", 0.05, "s"),
            ("max_sample_age", "Maximum sample age", 0.5, "s"),
            ("feedback_tolerance", "Programming voltage tolerance", 0.02, "V"),
            ("units_per_tesla", "Manual supply units per tesla", 1.0, ""),
            ("volts_per_unit", "Manual DAQ volts per supply unit", 1.0, ""),
            ("voltage_offset", "Manual programming voltage offset", 0.0, "V"),
            ("tesla_per_amp", "Coil-current conversion (zero to omit)", 0.0, "T/A"),
        ):
            self.fields[key] = _number(settings.get(key, default) or 0, unit)
            form.addRow(label, self.fields[key])
        self.field_scale = QComboBox(page)
        _select(
            self.field_scale, [("Manual conversion", "")], settings.get("supply_field_scale", "")
        )
        form.addRow("NI MAX supply-to-field scale", self.field_scale)
        self.max_samples = QSpinBox(page)
        self.max_samples.setRange(2, 1_000_000)
        self.max_samples.setValue(int(settings.get("max_samples", 100_000)))
        form.addRow("Maximum waveform samples", self.max_samples)
        self.clock = QComboBox(page)
        self.clock.setEditable(True)
        _select(self.clock, [("Output sample clock", "")], settings.get("sample_clock", ""))
        form.addRow("AI sample clock", self.clock)
        return page

    def _reversal_tab(self, settings):
        page = QWidget(self)
        form = QFormLayout(page)
        self.reverse = QCheckBox("Use a unipolar supply with a reversing unit", page)
        self.reverse.setChecked(bool(settings))
        form.addRow(self.reverse)
        self.reversal_lines = {}
        for key, label in (
            ("output", "Polarity output"),
            ("negative_output", "Optional negative pulse output"),
            ("permission", "Hardware permission input"),
            ("position", "Polarity position input"),
        ):
            combo = QComboBox(page)
            _select(combo, [("None", "")], settings.get(key, ""))
            self.reversal_lines[key] = combo
            form.addRow(label, combo)
        self.reversal_values = {}
        for key, label in (
            ("positive_level", "High output selects positive polarity"),
            ("permission_level", "High input grants permission"),
            ("positive_feedback", "High input confirms positive polarity"),
        ):
            check = QCheckBox(label, page)
            check.setChecked(settings.get(key, True))
            self.reversal_values[key] = check
            form.addRow(check)
        self.reversal_numbers = {}
        for key, label, unit, default in (
            ("max_switch_current", "Maximum switch current", "A", 0),
            ("settle_seconds", "Polarity confirmation timeout", "s", 1),
            ("pulse_seconds", "Pulse duration (zero for level)", "s", 0),
        ):
            self.reversal_numbers[key] = _number(settings.get(key, default), unit)
            form.addRow(label, self.reversal_numbers[key])
        return page

    def _backend_changed(self):
        hardware = self.backend.currentData() == "nidaqmx"
        self.programming.setEnabled(hardware)
        self.commissioned.setEnabled(hardware)
        self.tabs.setTabEnabled(1, hardware)
        self.tabs.setTabEnabled(3, hardware)
        if hardware and self._snapshot is None:
            self._refresh()

    def _refresh(self):
        if self._discovery is not None:
            return
        self.refresh.setEnabled(False)
        self.discovery_status.setText("Discovering NI-DAQmx resources…")
        result = Future()
        self._discovery = result
        discover = self._discover

        def run():
            try:
                result.set_result(discover())
            except Exception as error:
                result.set_exception(error)

        Thread(target=run, name="Discover DAQ magnet channels", daemon=True).start()
        self._timer.start()

    def _poll_discovery(self):
        if not self._discovery.done():
            return
        self._timer.stop()
        result, self._discovery = self._discovery, None
        self.refresh.setEnabled(True)
        try:
            snapshot = result.result()
        except Exception as error:
            self.discovery_status.setText(str(error))
            return
        self._snapshot = snapshot
        for channel in self.channels.values():
            channel.discover(snapshot)
        _select(
            self.field_scale,
            [("Manual conversion", ""), *((name, name) for name in snapshot.scales)],
            self.field_scale.currentData(),
        )
        clock = self._clock_name()
        terminals = sorted({name for device in snapshot.devices for name in device.terminals})
        _select(
            self.clock, [("Output sample clock", ""), *((name, name) for name in terminals)], clock
        )
        for key, combo in self.reversal_lines.items():
            attribute = (
                "digital_outputs" if key in {"output", "negative_output"} else "digital_inputs"
            )
            lines = sorted(
                {
                    line
                    for device in snapshot.devices
                    for line in getattr(device, attribute)
                    if "/line" in line
                }
            )
            _select(combo, [("None", ""), *((line, line) for line in lines)], combo.currentData())
        self.discovery_status.setText(
            "\n".join(snapshot.warnings) or f"{len(snapshot.devices)} DAQmx device(s) discovered."
        )

    def _clock_name(self):
        text = self.clock.currentText().strip()
        index = self.clock.currentIndex()
        return self.clock.itemData(index) if text == self.clock.itemText(index) else text

    def _collect(self):
        values = {key: float(widget.value()) for key, widget in self.fields.items()}
        values["field_limits"] = [values.pop("field_min"), values.pop("field_max")]
        values["backend"] = self.backend.currentData()
        values["max_samples"] = self.max_samples.value()
        if values["backend"] == "simulated":
            previous = (
                self.settings if self.settings.get("backend", "simulated") == "simulated" else {}
            )
            return {**previous, **values}
        values.update(
            command_kind=self.programming.currentData(),
            calibration=self.calibration.text().strip(),
            commissioned=self.commissioned.isChecked(),
            supply_field_scale=self.field_scale.currentData(),
            sample_clock=self._clock_name(),
        )
        for key, editor in self.channels.items():
            values[key] = editor.settings()
        output = self.channels["output"]
        values["output_limits"] = [float(output.low.value()), float(output.high.value())]
        if self.reverse.isChecked():
            values["reversal"] = {
                **{key: combo.currentData() for key, combo in self.reversal_lines.items()},
                **{key: check.isChecked() for key, check in self.reversal_values.items()},
                **{key: float(spin.value()) for key, spin in self.reversal_numbers.items()},
            }
        return values

    def accept(self):
        """Save the staged settings only after structural validation."""
        try:
            settings = self._collect()
            MagnetProfile.from_settings({**settings, "commissioned": True})
        except (KeyError, TypeError, ValueError) as error:
            QMessageBox.warning(self, "DAQ Magnet Configuration", str(error))
            return
        self.settings = settings
        self.label = self.name_edit.text().strip() or "DAQ magnet"
        super().accept()
