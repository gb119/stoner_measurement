"""Tests for the Wait Until sequence command."""

from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from qtpy.QtWidgets import QLineEdit

from stoner_measurement.core.serializer import sequence_from_json, sequence_to_json
from stoner_measurement.core.validation import ValidationError
from stoner_measurement.plugins.command import WaitUntilCommand, wait_until


@pytest.fixture
def clock(monkeypatch):
    timer = SimpleNamespace(now=0.0)

    def advance(seconds):
        timer.now += seconds

    timer.sleep = Mock(side_effect=advance)
    monkeypatch.setattr(wait_until, "monotonic", lambda: timer.now)
    monkeypatch.setattr(wait_until, "sleep", timer.sleep)
    return timer


def test_editors_preserve_both_expressions_in_saved_sequence(qapp, managed_plugin_config_tabs):
    command = WaitUntilCommand()
    tabs = dict(managed_plugin_config_tabs(command))
    condition = "  temp_monitor.stable_1  "
    timeout = "  settling_time * 2  "
    tabs["General"].findChild(QLineEdit, "condition").setText(condition)
    tabs["General"].findChild(QLineEdit, "timeout_expr").setText(timeout)

    (restored,) = sequence_from_json(sequence_to_json([command]))
    assert restored.condition == condition
    assert restored.timeout_expr == timeout
    assert "About" in tabs


def test_generated_step_rechecks_live_flag_then_resumes_sequence(engine, qtbot, clock):
    command = WaitUntilCommand()
    command.condition = "check_stability(temp_monitor.stable_1)"
    command.timeout_expr = "settling_timeout()"
    engine.add_plugin("wait_until", command)
    monitor = SimpleNamespace(stable_1=float("nan"))
    settling_timeout = Mock(return_value=1.0)
    check_times = []

    def check_stability(value):
        check_times.append(clock.now)
        return value

    command.engine_namespace.update(
        temp_monitor=monitor, settling_timeout=settling_timeout, check_stability=check_stability
    )
    advance = clock.sleep.side_effect

    def update_reading(seconds):
        advance(seconds)
        monitor.stable_1 = float(clock.now >= 0.2)

    clock.sleep.side_effect = update_reading
    action = command.generate_action_code(0, [], lambda *_: [])
    with qtbot.waitSignal(engine.script_finished, timeout=5000):
        engine.run_script("\n".join([*action, "result = 'continued'"]))

    assert engine.namespace["result"] == "continued"
    assert check_times == pytest.approx([0.0, 0.1, 0.2])
    settling_timeout.assert_called_once_with()


def test_timeout_caps_final_sleep_and_stops_polling(engine, clock):
    command = WaitUntilCommand()
    command.condition = "condition()"
    command.timeout_expr = "0.15"
    engine.add_plugin("wait_until", command)
    check_condition = Mock(return_value=False)
    command.engine_namespace["condition"] = check_condition

    with pytest.raises(TimeoutError, match=r"condition\(\).*0.15 s"):
        command.execute()
    assert clock.now == pytest.approx(0.15)
    assert check_condition.call_count == 2


def test_zero_timeout_checks_once_without_sleeping(engine, clock):
    command = WaitUntilCommand()
    command.timeout_expr = "0"
    engine.add_plugin("wait_until", command)

    command.execute()
    command.condition = "False"
    with pytest.raises(TimeoutError):
        command.execute()
    clock.sleep.assert_not_called()


@pytest.mark.parametrize("expression", ["-1", "np.nan", "np.inf"])
def test_invalid_timeout_is_rejected_before_checking_condition(engine, expression):
    command = WaitUntilCommand()
    command.condition = "1 / 0"
    command.timeout_expr = expression
    engine.add_plugin("wait_until", command)

    assert command.validate() is True
    with pytest.raises(ValueError, match="finite, non-negative"):
        command.execute()


def test_validation_checks_syntax_and_runtime_condition_errors_propagate(engine):
    command = WaitUntilCommand()
    engine.add_plugin("wait_until", command)
    command.condition = "x = 1"
    with pytest.raises(ValidationError, match=r"\.condition"):
        command.validate()
    command.condition = "1 / 0"
    command.timeout_expr = "x = 1"
    with pytest.raises(ValidationError, match=r"\.timeout_expr"):
        command.validate()
    command.timeout_expr = "1"
    assert command.validate() is True
    with pytest.raises(ZeroDivisionError):
        command.execute()


def test_stop_interrupts_the_wait_and_skips_the_next_statement(engine, qtbot):
    command = WaitUntilCommand()
    command.condition = "still_waiting()"
    engine.add_plugin("wait_until", command)
    condition_checked = Event()

    def still_waiting():
        condition_checked.set()
        return False

    command.engine_namespace["still_waiting"] = still_waiting
    engine.run_script("wait_until()\nafter_wait = True")
    qtbot.waitUntil(condition_checked.is_set, timeout=5000)
    with qtbot.waitSignal(
        engine.status_changed, check_params_cb=lambda status: status == "Stopped", timeout=5000
    ):
        engine.stop()
    assert "after_wait" not in engine.namespace


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
