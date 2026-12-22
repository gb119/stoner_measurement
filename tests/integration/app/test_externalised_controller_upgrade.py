"""Check the core compatibility path for an extracted controller."""

from importlib.util import find_spec

import pytest

from stoner_measurement.app_config import configured_controller_instances
from stoner_measurement.core.controller_providers import (
    ControllerInstance,
    ControllerProvider,
    ControllerRegistry,
    ControllerUnavailable,
)
from stoner_measurement.core.serializer import sequence_from_json
from stoner_measurement.plugins import command
from stoner_measurement.ui.settings_dialog import SettingsDialog


def test_builtin_command_exports_resolve_without_pressure():
    for name in command.__all__:
        assert getattr(command, name) is not None


@pytest.mark.parametrize("module", [
    "motor_control",
    "pressure_control",
    "xray_control",
    "daq_magnet_control",
    "instruments.daq_magnet_backend",
    "instruments.daq_magnet_profile",
    "instruments.daq_magnet_scale",
    "instruments.leybold",
    "instruments.mass_flow_controller",
    "instruments.mks",
    "instruments.pressure_controller",
    "instruments.protocol.leybold",
    "instruments.protocol.mks",
    "instruments.thorlabs",
    "instruments.xray",
    "instruments.xray_diffractometer",
])
def test_retired_extension_modules_are_absent_from_core(module):
    spec = find_spec(f"stoner_measurement.{module}")

    # Editable checkouts can retain an empty namespace if an old bytecode cache remains.
    assert spec is None or spec.origin is None


@pytest.mark.parametrize(("feature", "provider"), [("xray", "xray"), ("pressure", "pressure"), ("motor_position", "motor")])
@pytest.mark.parametrize("enabled", [True, False])
def test_explicit_profile_overrides_the_legacy_feature(feature, provider, enabled):
    provider_id = f"stoner_measurement.{provider}"
    provider = ControllerProvider(provider_id, feature, lambda _settings: None)
    registry = ControllerRegistry((provider,))
    config = {
        "features": {feature: not enabled},
        "controller_profiles": {
            "version": 1,
            "active": "rig",
            "profiles": {"rig": {"instances": {
                feature: {"provider_id": provider_id, "enabled": enabled, "label": "Profile controller"},
            }}},
        },
    }
    expected = (ControllerInstance(feature, provider_id, "Profile controller"),) if enabled else ()

    assert configured_controller_instances(config, registry) == expected


@pytest.mark.parametrize(("feature", "entry", "old_module", "new_module", "class_name"), [
    (
        "xray", "xray_diffractometer_scan", "plugins.state_scan.xray_diffractometer",
        "plugins.scan", "XrayDiffractometerScanPlugin",
    ),
    (
        "pressure", "pressure_monitor", "plugins.monitor.pressure_controller",
        "plugins.monitor", "PressureMonitorPlugin",
    ),
    (
        "pressure", "pressure_set_flow", "plugins.command",
        "plugins.set_flow", "SetFlowCommand",
    ),
    (
        "daq_magnet", "daq_set_field", "plugins.daq_magnet",
        "plugins", "DaqSetFieldCommand",
    ),
    (
        "motor", "set_position", "plugins.command.set_position",
        "plugins.set_position", "SetPositionCommand",
    ),
])
def test_core_only_startup_and_missing_extension_diagnostic(
    managed_measurement_app, managed_qt_widget, feature, entry, old_module, new_module, class_name
):
    provider_id = f"stoner_measurement.{feature}"
    instance_id = "motor_position" if feature == "motor" else feature
    package = f"stoner_measurement_{feature}"
    if find_spec(package) is not None:
        pytest.skip("Requires an installation without this extension")

    app = managed_measurement_app()
    assert app.controller_registry.provider(provider_id) is None
    assert instance_id not in app._provider_controls
    assert app._plugin_manager.get(entry) is None
    dialog = managed_qt_widget(SettingsDialog(parent=app))
    assert instance_id not in dialog._provider_checkboxes
    assert instance_id not in dialog._feature_checkboxes
    distribution = f"stoner-measurement-{feature.replace('_', '-')}"
    for module in (
        f"stoner_measurement.{old_module}",
        f"{package}.{new_module}",
    ):
        class_path = f"{module}:{class_name}"
        sequence = {"steps": [{"plugin": {"class": class_path, "instance_name": "optional_step"}}]}
        with pytest.raises(ImportError, match="extension providing this plugin is installed") as error:
            sequence_from_json(sequence)
        assert class_path in str(error.value)
        assert "'optional_step'" in str(error.value)

    registry = ControllerRegistry()
    registry.start((ControllerInstance(instance_id, provider_id),))
    with pytest.raises(ControllerUnavailable, match=f"Install or repair {distribution}"):
        registry.require(instance_id, object)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
