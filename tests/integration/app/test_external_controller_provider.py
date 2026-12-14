"""Exercise external controllers through the ordinary launcher and sequence engine."""

import importlib.metadata as metadata
import json
import tomllib
from pathlib import Path

import pytest
from qtpy.QtCore import QSettings

from stoner_measurement.builtin_controllers import (
    BUILTIN_CONTROLLERS,
    MAGNET_INSTANCE_ID,
    PRESSURE_INSTANCE_ID,
    TEMPERATURE_INSTANCE_ID,
    XRAY_INSTANCE_ID,
)
from stoner_measurement.instruments.simulated import SimulatedMotorController
from stoner_measurement.magnet_control.engine import MagnetControllerEngine
from stoner_measurement.motor_control.engine import MotorControllerEngine
from stoner_measurement.motor_control.provider import MOTOR_INSTANCE_ID
from stoner_measurement.motor_control.types import MotorEngineStatus
from stoner_measurement.plugins.base_plugin import BasePlugin
from stoner_measurement.plugins.command.make_safe import MakeSafeCommand
from stoner_measurement.plugins.command.set_position import SetPositionCommand
from stoner_measurement.plugins.daq_magnet import DaqFieldSweepPlugin
from stoner_measurement.plugins.monitor.magnet_controller import MagneticFieldMonitorPlugin
from stoner_measurement.plugins.monitor.motor_controller import MotorAngleMonitorPlugin
from stoner_measurement.plugins.monitor.pressure_controller import PressureMonitorPlugin
from stoner_measurement.plugins.monitor.temperature_controller import TemperatureMonitorPlugin
from stoner_measurement.plugins.state_scan.motor_controller import MotorControllerScanPlugin
from stoner_measurement.plugins.state_scan.temperature_controller import (
    TemperatureControllerScanPlugin,
)
from stoner_measurement.plugins.state_scan.xray_diffractometer import XrayDiffractometerScanPlugin
from stoner_measurement.plugins.state_sweep.motor_controller import MotorControllerSweepPlugin
from stoner_measurement.pressure_control.engine import PressureControllerEngine
from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
from stoner_measurement.ui.settings_dialog import SettingsDialog
from stoner_measurement.xray_control.engine import XrayControllerEngine


@pytest.fixture
def fake_extension(monkeypatch):
    """Use the installed wheel when present, or its real entry-point declarations in CI."""
    try:
        metadata.distribution("stoner-fake-controller-provider")
    except metadata.PackageNotFoundError:
        package = Path(__file__).parents[2] / "data" / "external_controller_provider"
        project = tomllib.loads((package / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        monkeypatch.syspath_prepend(str(package))
        installed = metadata.entry_points

        def entry_points(*, group):
            fixture = project["entry-points"].get(group, {})
            existing = tuple(installed(group=group))
            declarations = {(entry.name, entry.value) for entry in existing}
            return (
                *existing,
                *(
                    metadata.EntryPoint(key, value, group)
                    for key, value in fixture.items()
                    if (key, value) not in declarations
                ),
            )

        monkeypatch.setattr(metadata, "entry_points", entry_points)
    import fake_controller

    return fake_controller


def test_motor_commands_scan_sweep_and_monitor_share_the_panel_service(managed_measurement_app):
    app = managed_measurement_app()
    motor = app._engine.require_controller(MOTOR_INSTANCE_ID, MotorControllerEngine)
    motor.set_polling_rate(0)
    motor.connect_instrument(SimulatedMotorController())

    assert app._motor_panel._engine is motor
    assert MotorControllerEngine.instance() is motor
    for plugin in (
        MotorControllerScanPlugin(),
        MotorControllerSweepPlugin(),
        MotorAngleMonitorPlugin(),
    ):
        plugin.sequence_engine = app._engine
        assert plugin._engine() is motor
    command = SetPositionCommand()
    command.sequence_engine = app._engine
    assert command._ensure_engine() is motor

    app._act_stop_motor_engine.trigger()
    assert motor.status is MotorEngineStatus.STOPPED
    assert MotorControllerEngine.instance() is motor
    assert app._engine.require_controller(MOTOR_INSTANCE_ID, MotorControllerEngine) is motor


def test_existing_controllers_share_the_registered_service_and_stop_in_place(
    managed_measurement_app, monkeypatch
):
    app = managed_measurement_app()
    cases = (
        (MAGNET_INSTANCE_ID, MagnetControllerEngine, MagneticFieldMonitorPlugin),
        (TEMPERATURE_INSTANCE_ID, TemperatureControllerEngine, TemperatureMonitorPlugin),
        (PRESSURE_INSTANCE_ID, PressureControllerEngine, PressureMonitorPlugin),
        (XRAY_INSTANCE_ID, XrayControllerEngine, XrayDiffractometerScanPlugin),
    )
    secondary_scan = TemperatureControllerScanPlugin()
    secondary_scan.sequence_engine = app._engine
    secondary_scan.controller_id = "secondary"
    for instance_id, engine_type, plugin_type in cases:
        service = app._engine.require_controller(instance_id, engine_type)
        assert (
            app._controllers.provider(BUILTIN_CONTROLLERS[instance_id].provider_id)
            is BUILTIN_CONTROLLERS[instance_id]
        )
        controls = app._provider_controls[instance_id]
        assert controls.panel._engine is service
        assert engine_type.instance() is service
        plugin = plugin_type()
        plugin.sequence_engine = app._engine
        with monkeypatch.context() as patch:

            def fail_fallback():
                pytest.fail(f"Attached plugin used the legacy singleton for {instance_id}")

            patch.setattr(engine_type, "instance", fail_fallback)
            assert plugin._engine() is service
            if instance_id == TEMPERATURE_INSTANCE_ID:
                assert secondary_scan._engine() is service.controller("secondary")
        controls.stop_action.trigger()
        assert service.status.value == "stopped"
        assert engine_type.instance() is service

    app.shutdown()
    for _instance_id, engine_type, _plugin_type in cases:
        assert engine_type._singleton is None


def test_external_wheel_service_is_shared_and_outlives_its_views(
    fake_extension, managed_measurement_app, managed_qt_widget, monkeypatch, qtbot
):
    config = {
        "controller_profiles": {
            "version": 1,
            "active": "test",
            "profiles": {
                "test": {
                    "instances": {
                        fake_extension.INSTANCE_ID: {
                            "provider_id": "fake_controller.device",
                            "settings": {"value": 42},
                        },
                        "second": {
                            "provider_id": "fake_controller.device",
                            "settings": {"value": 13},
                        },
                        "missing": {"provider_id": "fake_controller.missing"},
                    }
                }
            },
        },
    }
    monkeypatch.setattr("stoner_measurement.app.load_app_config", lambda: config)
    app = managed_measurement_app()
    engine = app._engine
    instance_id = fake_extension.INSTANCE_ID
    service = engine.require_controller(instance_id, fake_extension.FakeController)
    second_service = engine.require_controller("second", fake_extension.FakeController)
    assert second_service is not service
    assert app._provider_controls["missing"].indicator.status_text == "unavailable"
    assert any("fake_controller_absent_sdk" in message for message in app._controllers.diagnostics)

    host = app._main_window.plot_display_host
    assert host.switch_display("fake-controller-display")
    assert host._display.service is service
    controls = app._provider_controls[instance_id]
    assert controls.panel is None
    assert app._toolbar.widgetForAction(controls.open_action) is not None
    controls.open_action.trigger()
    panel = managed_qt_widget(controls.panel)
    assert panel.service is service
    assert panel in service.views
    panel.close()
    assert panel not in service.views
    controls.open_action.trigger()
    assert controls.panel is panel
    assert panel in service.views
    assert host.switch_display("cartesian")
    assert service.views == {panel}

    menu = managed_qt_widget(controls._connection_menu())
    menu.actions()[0].trigger()
    assert controls.indicator.status_text == "connected"
    controls.make_safe_action.trigger()
    qtbot.waitUntil(controls.make_safe_action.isEnabled)
    assert service.safe_calls == 1

    command = app._plugin_manager.get("fake_controller_read")
    restored = BasePlugin.from_json(command.to_json())
    assert isinstance(restored, fake_extension.ReadFakeController)
    engine.add_plugin("fake_controller_read", restored)
    script = engine.generate_sequence_code(
        ["fake_controller_read"], {"fake_controller_read": restored}
    )
    with qtbot.waitSignal(engine.script_finished, timeout=5000):
        engine.run_script(script)
    assert restored.value == 42
    assert restored.service is service

    safe = MakeSafeCommand()
    safe.temperature = safe.magnet = safe.motor = False
    safe.controller_ids.add(instance_id)
    restored_safe = MakeSafeCommand.from_json(safe.to_json())
    restored_safe.sequence_engine = engine
    restored_safe.execute()
    assert service.safe_calls == 2

    app._app_config["features"] = dict.fromkeys(app._feature_ui, False)
    app._apply_app_config()
    app._act_make_all_safe.trigger()
    second_controls = app._provider_controls["second"]
    qtbot.waitUntil(controls.make_safe_action.isEnabled)
    qtbot.waitUntil(second_controls.make_safe_action.isEnabled)
    assert service.safe_calls == 3
    assert second_service.safe_calls == 1

    app.shutdown()
    app.shutdown()
    assert service.shutdown_calls == 1


def test_saved_display_with_missing_instance_falls_back_at_startup(
    fake_extension, managed_measurement_app, monkeypatch, tmp_path
):
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    settings.setValue(
        "plotDisplay/preferences",
        json.dumps({"version": 1, "factory_id": "fake-controller-display", "renderers": {}}),
    )
    monkeypatch.setattr("stoner_measurement.app.QSettings", lambda: settings)
    app = managed_measurement_app()
    host = app._main_window.plot_display_host
    assert host.factory_id == "cartesian"
    assert any(fake_extension.INSTANCE_ID in message for message in host.diagnostics)
    display = host.display_widget
    assert not host.switch_display("fake-controller-display")
    assert host.display_widget is display


def test_features_only_lists_configured_registered_providers(
    fake_extension, managed_measurement_app, managed_qt_widget, monkeypatch
):
    records = {
        "known": {"provider_id": fake_extension.PROVIDER.provider_id, "enabled": False},
        "missing": {
            "provider_id": "fake_controller.missing",
            "enabled": True,
            "settings": {"keep": 42},
        },
    }
    config = {
        "controller_profiles": {
            "version": 1,
            "active": "lab",
            "profiles": {"lab": {"instances": records}},
        }
    }
    monkeypatch.setattr("stoner_measurement.app.load_app_config", lambda: config)
    monkeypatch.setattr("stoner_measurement.ui.settings_dialog.load_app_config", lambda: config)
    saved = []
    monkeypatch.setattr("stoner_measurement.ui.settings_dialog.save_app_config", saved.append)
    app = managed_measurement_app()
    dialog = managed_qt_widget(SettingsDialog(parent=app))
    assert set(dialog._provider_checkboxes) == {"known"}
    _, checkbox = dialog._provider_checkboxes["known"]
    assert not checkbox.isChecked()
    checkbox.setChecked(True)
    dialog._save_app_settings()
    assert saved and records["known"]["enabled"]
    assert records["missing"] == {
        "provider_id": "fake_controller.missing",
        "enabled": True,
        "settings": {"keep": 42},
    }
    assert all(instance.instance_id != "known" for instance in app.controller_registry.instances)


def test_external_capture_can_use_field_timing_during_a_sweep(
    fake_extension, managed_measurement_app, monkeypatch, qtbot
):
    instances = {
        fake_extension.INSTANCE_ID: {
            "provider_id": fake_extension.PROVIDER.provider_id,
            "settings": {"value": 42},
        },
        "daq_magnet": {
            "provider_id": "stoner_measurement.daq_magnet",
            "settings": {"device": "ExposureSimulation"},
        },
    }
    config = {
        "controller_profiles": {
            "version": 1,
            "active": "test",
            "profiles": {"test": {"instances": instances}},
        }
    }
    monkeypatch.setattr("stoner_measurement.app.load_app_config", lambda: config)
    app = managed_measurement_app()
    engine = app._engine
    capture = app._plugin_manager.get("fake_controller_capture")
    assert isinstance(capture, fake_extension.CaptureFakeFrame)
    sweep = DaqFieldSweepPlugin()
    sweep.sweep_generator.segments = [(0.04, 0.13, True)]
    sweep.sweep_generator.poll_seconds = 0.04
    engine.add_plugin("sweep", sweep)
    script = engine.generate_sequence_code(
        [("sweep", ["capture"])], {"sweep": sweep, "capture": capture}
    )
    failures, completions = [], []
    engine.script_failed.connect(failures.append)
    engine.script_finished.connect(lambda: completions.append(True))
    engine.run_script(script)
    qtbot.waitUntil(lambda: bool(completions or failures), timeout=6000)
    assert not failures, failures[0].traceback_text if failures else ""
    assert len(capture.frames) >= 2
    assert len({frame["run_id"] for frame in capture.frames}) == 1
    assert all(frame["field_operation"] == sweep.operation.operation_id for frame in capture.frames)
    assert all(frame["field_time"] <= frame["exposure_time"] for frame in capture.frames)
