"""A running script can observe edits to its shared step instances."""

from threading import Event, get_ident

import pytest
from qtpy.QtWidgets import QLineEdit

from stoner_measurement.plugins.command import StatusCommand
from stoner_measurement.plugins.sequence import RunSequentiallyPlugin


def test_running_script_reads_live_edit_without_accessing_the_tree(
    managed_measurement_app, monkeypatch, qtbot
):
    app = managed_measurement_app()
    engine = app._engine
    dock = app._main_window.dock_panel
    gui_thread = get_ident()
    original_steps = type(dock).sequence_steps.fget

    def gui_sequence_steps(panel):
        assert get_ident() == gui_thread, "The script tried to read the Qt sequence tree"
        return original_steps(panel)

    monkeypatch.setattr(type(dock), "sequence_steps", property(gui_sequence_steps))
    parent = RunSequentiallyPlugin()
    status = StatusCommand()
    status.instance_name = "report_status"
    status.status_expr = repr("Before edit")
    dock.load_sequence([(parent, [status])])
    dock._sequence_tree.setCurrentItem(dock._sequence_tree.topLevelItem(0).child(0))
    editor = next(
        edit
        for edit in app._main_window.config_panel.findChildren(QLineEdit)
        if edit.text() == status.status_expr
    )
    assert app._generate_sequence_code(dock.sequence_steps) is not None

    waiting_for_edit = Event()
    edit_finished = Event()
    status.engine_namespace.update(waiting_for_edit=waiting_for_edit, edit_finished=edit_finished)
    statuses = []
    errors = []
    engine.status_changed.connect(statuses.append)
    engine.error_output.connect(errors.append)
    script = (
        "report_status()\n"
        "waiting_for_edit.set()\n"
        "if not edit_finished.wait(10):\n"
        "    raise TimeoutError('The GUI edit did not complete')\n"
        "container, children = sequence.steps[0]\n"
        "assert children[0] is report_status\n"
        "children[0]()\n"
    )
    with qtbot.waitSignal(
        engine.status_changed,
        timeout=10000,
        check_params_cb=lambda status: status in {"Idle", "Error", "Stopped"},
    ):
        engine.run_script(script)
        try:
            qtbot.waitUntil(waiting_for_edit.is_set, timeout=5000)
            assert engine.is_running
            editor.setText(repr("After edit"))
            editor.editingFinished.emit()
        finally:
            edit_finished.set()

    assert not errors
    assert [message for message in statuses if message in {"Before edit", "After edit"}] == [
        "Before edit",
        "After edit",
    ]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
