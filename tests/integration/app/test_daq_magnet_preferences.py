"""Exercise discovery, configuration and launcher integration for DAQ magnets."""

from copy import deepcopy

from qtpy.QtWidgets import QDialog, QToolBar

from stoner_measurement.app_config import controller_instances
from stoner_measurement.daq_magnet_control.engine import DaqMagnetService
from stoner_measurement.plugins.daq_magnet import DaqSetFieldCommand
from stoner_measurement.ui.daq_magnet_settings import DaqMagnetSettingsDialog
from stoner_measurement.ui.settings_dialog import SettingsDialog
from stoner_measurement.ui.widgets.daqmx_task_widget import (
    DaqmxChannelFamily,
    DaqmxDeviceInfo,
    DaqmxNamedResource,
    DaqmxSystemInfo,
    DaqmxTaskKind,
)


def test_bundled_feature_enables_simulator_and_launcher_controls(
    managed_measurement_app, managed_qt_widget, monkeypatch
):
    config = {}
    monkeypatch.setattr("stoner_measurement.app.load_app_config", lambda: deepcopy(config))
    monkeypatch.setattr(
        "stoner_measurement.ui.settings_dialog.load_app_config", lambda: deepcopy(config)
    )
    monkeypatch.setattr(
        "stoner_measurement.ui.settings_dialog.save_app_config",
        config.update,
    )
    first = managed_measurement_app()
    assert "daq_magnet" not in first._provider_controls
    assert not first._plugin_is_visible("daq_set_field", DaqSetFieldCommand())
    preferences = managed_qt_widget(SettingsDialog(parent=first))
    _, checked = preferences._provider_checkboxes["daq_magnet"]
    assert checked.isEnabled()
    assert not checked.isChecked()
    checked.setChecked(True)
    preferences.accept()
    assert preferences.controller_configuration_changed
    [saved] = controller_instances(config)
    assert saved.settings["backend"] == "simulated"
    first.shutdown()

    restarted = managed_measurement_app()
    controls = restarted._provider_controls["daq_magnet"]
    assert controls.open_action.isEnabled()
    assert any(controls.open_action in bar.actions() for bar in restarted.findChildren(QToolBar))
    controls.open_action.trigger()
    assert controls.get_panel().isVisible()
    assert restarted._plugin_is_visible("daq_set_field", DaqSetFieldCommand())
    service = restarted.controller_registry.require("daq_magnet", DaqMagnetService)
    assert service.state.connection == "disconnected"
    assert service.profile.backend == "simulated"


def test_preferences_dialog_discovers_ni_sources_and_saves_hardware_settings(
    managed_qt_widget, qtbot
):
    snapshot = DaqmxSystemInfo(
        devices=(
            DaqmxDeviceInfo("Dev1", analog_inputs=("Dev1/ai0",), analog_outputs=("Dev1/ao0",)),
        ),
        scales=("Hall calibration",),
        global_channels=(
            DaqmxNamedResource("Hall", DaqmxTaskKind.ACQUISITION, DaqmxChannelFamily.ANALOG),
        ),
        saved_tasks=(
            DaqmxNamedResource(
                "Supply",
                DaqmxTaskKind.OUTPUT,
                DaqmxChannelFamily.ANALOG,
                analog_outputs=("Demand",),
            ),
        ),
    )
    dialog = managed_qt_widget(DaqMagnetSettingsDialog("Coil", {}, discover=lambda: snapshot))
    dialog.backend.setCurrentIndex(dialog.backend.findData("nidaqmx"))
    field = dialog.channels["field"]
    qtbot.waitUntil(lambda: field.source.findText("MAX channel · Hall") >= 0)
    field.source.setCurrentIndex(field.source.findText("MAX channel · Hall"))
    field.scale.setCurrentIndex(field.scale.findData("Hall calibration"))
    output = dialog.channels["output"]
    output.source.setCurrentIndex(output.source.findText("MAX task · Supply / Demand"))
    feedback = dialog.channels["feedback"]
    feedback.source.setCurrentIndex(feedback.source.findText("Dev1/ai0"))
    dialog.calibration.setText("Bench calibration")
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.settings["output"] == {"task": "Supply", "task_channel": "Demand"}
    assert dialog.settings["field"]["global_channel"] == "Hall"
    assert dialog.settings["field"]["scale"] == "Hall calibration"
    assert dialog.settings["feedback"]["channel"] == "Dev1/ai0"
    assert dialog.settings["commissioned"] is False
