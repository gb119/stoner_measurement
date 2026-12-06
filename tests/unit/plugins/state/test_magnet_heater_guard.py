"""Verify field moves enforce the controller's persistent-switch state."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from qtpy.QtCore import QTimer
from qtpy.QtWidgets import QApplication, QMessageBox

import stoner_measurement.magnet_control.engine as magnet_engine_module
from stoner_measurement.instruments.magnet_controller import (
    HeaterState,
    MagnetState,
    MagnetStatus,
)
from stoner_measurement.magnet_control.engine import MagnetControllerEngine
from stoner_measurement.plugins.state_scan import MagnetControllerScanPlugin
from stoner_measurement.plugins.state_sweep import MagnetControllerSweepPlugin


@pytest.fixture
def magnet(qapp):
    engine = MagnetControllerEngine()
    driver = Mock(
        status=MagnetStatus(
            state=MagnetState.AT_TARGET,
            current=0.0,
            field=0.0,
            voltage=0.0,
            persistent=False,
            heater_on=True,
            at_target=True,
            heater_state=HeaterState.ON,
        ),
        target_field=0.0,
        target_current=0.0,
        ramp_rate_field=0.1,
        ramp_rate_current=1.0,
        heater_warmup_seconds=0.0,
    )
    engine._driver = driver  # noqa: SLF001
    try:
        yield engine, driver
    finally:
        engine.shutdown()


@pytest.mark.parametrize(
    ("plugin_class", "move_method"),
    [
        (MagnetControllerScanPlugin, "set_state"),
        (MagnetControllerSweepPlugin, "set_state"),
        (MagnetControllerSweepPlugin, "set_target"),
    ],
)
def test_field_move_requires_live_heater_on(magnet, monkeypatch, plugin_class, move_method):
    engine, driver = magnet
    engine.read_controller_state()
    heater_on = driver.status
    driver.status = replace(heater_on, heater_state=HeaterState.OFF, heater_on=False)

    plugin = plugin_class()
    monkeypatch.setattr(plugin, "_engine", lambda: engine)
    move = getattr(plugin, move_method)
    monkeypatch.setattr(plugin._heater_confirmation, "confirm", lambda _event: False)
    with pytest.raises(KeyboardInterrupt, match="activation declined"):
        move(0.5)

    assert engine.get_engine_state().target_field == 0.0
    driver.heater_on.assert_not_called()
    driver.set_target_field.assert_not_called()
    driver.ramp_to_target.assert_not_called()

    driver.status = heater_on
    move(0.5)
    driver.set_target_field.assert_called_once_with(0.5)
    driver.ramp_to_target.assert_called_once_with()


@pytest.mark.parametrize(
    ("plugin_class", "move_method", "choice"),
    [
        (MagnetControllerScanPlugin, "set_state", "Turn On Heater"),
        (MagnetControllerSweepPlugin, "set_state", "Turn On Heater"),
        (MagnetControllerSweepPlugin, "set_target", "Turn On Heater"),
        (MagnetControllerScanPlugin, "set_state", "Abort Script"),
        (MagnetControllerSweepPlugin, "set_target", "Stop from engine"),
    ],
)
def test_running_script_waits_for_heater_confirmation(
    magnet, engine, qtbot, monkeypatch, plugin_class, move_method, choice
):
    controller, driver = magnet
    heater_on = driver.status
    driver.status = replace(heater_on, heater_state=HeaterState.OFF, heater_on=False)
    plugin = plugin_class()
    engine.add_plugin("magnet", plugin)
    monkeypatch.setattr(plugin, "_engine", lambda: controller)
    steps = []
    plugin.engine_namespace.update(steps=steps)
    dialog_seen = []
    heater_states = []
    completed = []
    failures = []
    engine.script_finished.connect(lambda: completed.append("Idle"))
    engine.status_changed.connect(
        lambda status: completed.append(status) if status == "Stopped" else None
    )
    engine.script_failed.connect(failures.append)

    def activate():
        driver.status = replace(heater_on, heater_state=HeaterState.WARMING)

    def read_heater(connected_driver):
        state = original_read_heater(connected_driver)
        heater_states.append((state, driver.set_target_field.call_count))
        driver.status = heater_on
        return state

    driver.heater_on.side_effect = activate
    original_read_heater = controller.read_switch_heater_state
    monkeypatch.setattr(controller, "read_switch_heater_state", read_heater)

    def respond():
        for box in QApplication.topLevelWidgets():
            if isinstance(box, QMessageBox) and box.windowTitle() == "Magnet Switch Heater":
                timer.stop()
                dialog_seen.append((list(steps), driver.heater_on.call_count))
                if choice == "Stop from engine":
                    engine.stop()
                    return
                for button in box.buttons():
                    if button.text() == choice:
                        button.click()
                        return
                box.reject()

    timer = QTimer()
    timer.timeout.connect(respond)
    timer.start(10)
    try:
        engine.run_script(
            f"steps.append('before')\nmagnet.{move_method}(0.5)\nsteps.append('after')"
        )
        qtbot.waitUntil(lambda: bool(completed or failures), timeout=5000)
    finally:
        timer.stop()

    assert not failures, [failure.message for failure in failures]
    assert dialog_seen == [(["before"], 0)]
    if choice == "Turn On Heater":
        assert completed == ["Idle"]
        assert steps == ["before", "after"]
        assert heater_states == [(HeaterState.WARMING, 0), (HeaterState.ON, 0)]
        driver.heater_on.assert_called_once_with()
        driver.set_target_field.assert_called_once_with(0.5)
        driver.ramp_to_target.assert_called_once_with()
    else:
        assert completed == ["Stopped"]
        assert steps == ["before"]
        driver.heater_on.assert_not_called()
        driver.set_target_field.assert_not_called()
        driver.ramp_to_target.assert_not_called()


def test_confirmation_rechecks_persistent_field_before_activating(magnet, monkeypatch):
    engine, driver = magnet
    driver.status = replace(
        driver.status, heater_state=HeaterState.OFF, heater_on=False,
        persistent=True, persistent_field=0.0,
    )
    plugin = MagnetControllerScanPlugin()
    monkeypatch.setattr(plugin, "_engine", lambda: engine)

    def confirm(_event):
        driver.status = replace(driver.status, persistent_field=0.5)
        return True

    monkeypatch.setattr(plugin._heater_confirmation, "confirm", confirm)
    with pytest.raises(RuntimeError, match="power-supply field matches"):
        plugin.set_state(0.5)

    driver.heater_on.assert_not_called()
    driver.set_target_field.assert_not_called()


def test_switch_opening_delay_blocks_another_ramp_even_with_on_readback(magnet, monkeypatch):
    engine, driver = magnet
    now = 100.0
    monkeypatch.setattr(magnet_engine_module, "time", SimpleNamespace(monotonic=lambda: now))
    heater_on = driver.status
    driver.status = replace(heater_on, heater_state=HeaterState.OFF, heater_on=False)
    driver.heater_warmup_seconds = 15.0

    engine.confirm_heater_on(driver)
    driver.status = heater_on
    with pytest.raises(RuntimeError, match="switch heater is transitioning"):
        engine.ramp_to_field(0.5, require_heater_on=True)

    driver.set_target_field.assert_not_called()
    now += 15.0
    engine.ramp_to_field(0.5, require_heater_on=True)
    driver.heater_on.assert_called_once_with()
    driver.set_target_field.assert_called_once_with(0.5)


def test_already_warming_heater_resumes_without_another_activation(magnet, monkeypatch):
    engine, driver = magnet
    heater_on = driver.status
    driver.status = replace(heater_on, heater_state=HeaterState.WARMING)
    plugin = MagnetControllerSweepPlugin()
    monkeypatch.setattr(plugin, "_engine", lambda: engine)
    confirm = Mock(return_value=False)
    monkeypatch.setattr(plugin._heater_confirmation, "confirm", confirm)

    def read_ready(_driver):
        driver.status = heater_on
        return HeaterState.ON

    monkeypatch.setattr(engine, "read_switch_heater_state", read_ready)
    plugin.set_target(0.5)

    confirm.assert_not_called()
    driver.heater_on.assert_not_called()
    driver.set_target_field.assert_called_once_with(0.5)


@pytest.mark.parametrize(
    ("heater_state", "heater_on", "message"),
    [
        (HeaterState.WARMING, True, "transitioning"),
        (HeaterState.COOLING, False, "transitioning"),
        (HeaterState.FAULT, True, "Cannot verify"),
        (HeaterState.UNKNOWN, None, "Cannot verify"),
    ],
)
def test_guard_rejects_unready_heater(magnet, heater_state, heater_on, message):
    engine, driver = magnet
    driver.status = replace(driver.status, heater_state=heater_state, heater_on=heater_on)

    with pytest.raises(RuntimeError, match=message):
        engine.ramp_to_field(0.5, require_heater_on=True)

    driver.set_target_field.assert_not_called()
    driver.ramp_to_target.assert_not_called()


def test_guard_permits_field_move_without_a_switch_heater(magnet):
    engine, driver = magnet
    driver.status = replace(driver.status, heater_state=HeaterState.NOT_FITTED, heater_on=None)

    engine.ramp_to_field(0.5, require_heater_on=True)

    driver.set_target_field.assert_called_once_with(0.5)
    driver.ramp_to_target.assert_called_once_with()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
