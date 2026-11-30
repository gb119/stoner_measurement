"""The script editor presents uncaught failures and copies full diagnostics."""

import pytest
from qtpy.QtCore import Qt
from qtpy.QtWidgets import QPlainTextEdit, QPushButton, QTreeWidget

from stoner_measurement.ui.script_error_dialog import ScriptErrorDialog


def test_script_editor_error_shows_frames_and_copies_chained_traceback(
    managed_measurement_app, qapp, qtbot
):
    app = managed_measurement_app()
    script = (
        "def read():\n"
        "    try:\n"
        "        raise OSError('controller disconnected')\n"
        "    except OSError as exc:\n"
        "        raise ValueError('<invalid reading>') from exc\n"
        "read()\n"
    )
    script_tab = app._main_window.script_tab
    script_tab.add_tab(script, customised=True)
    console_errors = []
    app._engine.error_output.connect(console_errors.append)
    with qtbot.waitSignal(app._engine.script_failed, timeout=5000):
        app._on_run_from_editor()

    dialog = app.findChild(ScriptErrorDialog)
    assert dialog.isVisible()
    assert app._status_bar.currentMessage() == "Error"
    assert not app._engine.is_running
    assert any("Traceback (in sequence script)" in text for text in console_errors)
    summary = dialog.findChild(QPlainTextEdit, "exceptionMessage")
    assert summary.toPlainText() == "ValueError: <invalid reading>"

    frames = dialog.findChild(QTreeWidget, "tracebackFrames")
    frame = frames.topLevelItem(frames.topLevelItemCount() - 1)
    assert frame.text(0) == "Sequence script:5 in read"
    assert frame.isExpanded()
    assert frame.child(0).text(0) == "raise ValueError('<invalid reading>') from exc"

    clipboard = qapp.clipboard()
    previous_text = clipboard.text()
    try:
        copy = next(
            button for button in dialog.findChildren(QPushButton) if button.text() == "Copy report"
        )
        qtbot.mouseClick(copy, Qt.MouseButton.LeftButton)
        report = clipboard.text()
        assert report == dialog.findChild(QPlainTextEdit, "fullTraceback").toPlainText()
        assert "OSError: controller disconnected" in report
        assert "ValueError: <invalid reading>" in report
        assert "direct cause" in report
        assert "raise ValueError('<invalid reading>') from exc" in report
        assert "sequence_engine.py" in report
    finally:
        clipboard.setText(previous_text)
        dialog.close()

    with qtbot.waitSignal(app._engine.script_finished, timeout=5000):
        app._engine.run_script("script_recovered = True")
    assert app._engine.namespace["script_recovered"] is True


def test_console_error_and_script_stop_do_not_open_dialog(managed_measurement_app, qtbot):
    app = managed_measurement_app()
    with qtbot.waitSignal(app._engine.error_output, timeout=5000):
        app._engine.execute_command("raise ValueError('console error')")
    with qtbot.waitSignal(
        app._engine.status_changed, timeout=5000, check_params_cb=lambda s: s == "Stopped"
    ):
        app._engine.run_script("raise KeyboardInterrupt")
    assert app.findChild(ScriptErrorDialog) is None


def test_script_system_exit_reports_failure_and_leaves_worker_running(engine, qtbot):
    with qtbot.waitSignal(engine.script_failed, timeout=5000) as failed:
        engine.run_script("raise SystemExit('script exit')")
    assert failed.args[0].message == "SystemExit: script exit"

    with qtbot.waitSignal(engine.script_finished, timeout=5000):
        engine.run_script("after_exit = 1")
    assert engine.namespace["after_exit"] == 1


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
