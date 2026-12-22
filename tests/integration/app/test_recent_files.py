"""Integration tests for the main window's recent-file menus."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from qtpy.QtCore import QSettings
from qtpy.QtWidgets import QFileDialog, QMessageBox

import stoner_measurement.app as app_module


@pytest.fixture
def isolated_settings(monkeypatch, tmp_path):
    """Use a fresh settings file shared by the test's application windows."""
    filename = str(tmp_path / "settings.ini")
    monkeypatch.setattr(
        app_module, "QSettings", lambda: QSettings(filename, QSettings.Format.IniFormat)
    )


def _file_menu(app):
    return next(action.menu() for action in app.menuBar().actions() if action.text() == "&File")


def _recent_actions(app, title):
    submenu = next(action.menu() for action in _file_menu(app).actions() if action.text() == title)
    submenu.aboutToShow.emit()
    return submenu.actions()


def _recent_paths(app, title):
    return [Path(action.data()) for action in _recent_actions(app, title) if action.data()]


def test_recent_sequences_track_open_and_save_and_focus_the_existing_tab(
    managed_measurement_app, isolated_settings, monkeypatch, tmp_path
):
    app = managed_measurement_app()
    file_actions = {action.text(): action for action in _file_menu(app).actions()}
    recent_sequences = file_actions["Recent Sequences"]
    recent_scripts = file_actions["Recent Scripts"]
    import_sequence = file_actions["Import Sequence from &Data…"]
    assert recent_sequences.isVisible()
    assert not recent_scripts.isVisible()
    assert import_sequence.isVisible() and import_sequence.isEnabled()

    original = tmp_path / "source & sample.json"
    original.write_text(json.dumps(app._sequence_controller.active_document.data), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(original), ""))
    app._act_open.trigger()
    opened_document = app._sequence_controller.active_document
    assert opened_document.path == original

    app._act_new.trigger()
    saved = tmp_path / "second.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(saved.with_suffix("")), ""))
    app._act_save_as.trigger()
    assert saved.is_file()
    assert _recent_paths(app, "Recent Sequences") == [saved, original]

    tab_count = app._main_window.sequence_tabs.count()
    app._main_window.tabs.setCurrentIndex(app._TAB_EDITOR)
    assert not recent_sequences.isVisible()
    assert recent_scripts.isVisible()
    assert not import_sequence.isVisible()
    assert _recent_paths(app, "Recent Scripts") == []

    app._main_window.tabs.setCurrentIndex(app._TAB_MEASUREMENT)
    assert recent_sequences.isVisible()
    assert not recent_scripts.isVisible()
    assert import_sequence.isVisible() and import_sequence.isEnabled()
    original_action = _recent_actions(app, "Recent Sequences")[1]
    assert original_action.text() == "source && sample.json"
    assert original_action.toolTip() == str(original)
    original_action.trigger()
    assert app._main_window.tabs.currentIndex() == app._TAB_MEASUREMENT
    assert app._main_window.sequence_tabs.count() == tab_count
    assert app._sequence_controller.active_document is opened_document
    assert _recent_paths(app, "Recent Sequences") == [original, saved]

    app._main_window.sequence_tabs.setCurrentIndex(tab_count - 1)
    app._act_save.trigger()
    assert _recent_paths(app, "Recent Sequences") == [saved, original]

    reopened = managed_measurement_app()
    assert _recent_paths(reopened, "Recent Sequences") == [saved, original]


def test_recent_scripts_track_open_and_save_across_windows_but_ignore_generation(
    managed_measurement_app, isolated_settings, monkeypatch, tmp_path
):
    app = managed_measurement_app()
    monkeypatch.setattr(app, "_generate_sequence_code", lambda _steps: ("x = 1", {}))
    app._act_generate.trigger()
    assert app._main_window.script_tab.text == "x = 1"

    app._main_window.tabs.setCurrentIndex(app._TAB_EDITOR)
    assert _recent_paths(app, "Recent Scripts") == []
    saved = tmp_path / "saved.py"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(saved), ""))
    app._act_save_as.trigger()
    assert saved.read_text(encoding="utf-8") == "x = 1"
    script_tab = app._main_window.script_tab
    saved_pane = script_tab.current_pane()

    original = tmp_path / "original.py"
    original.write_text("x = 2", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(original), ""))
    app._act_open.trigger()
    assert _recent_paths(app, "Recent Scripts") == [original, saved]

    original_pane = script_tab.current_pane()
    script_tab._script_tabs.setCurrentWidget(saved_pane)
    app._act_save.trigger()
    assert _recent_paths(app, "Recent Scripts") == [saved, original]

    # Generation can replace a pane that already has a file path.
    script_tab._script_tabs.setCurrentWidget(original_pane)
    app._act_generate.trigger()
    assert script_tab.text == "x = 1"
    assert original.read_text(encoding="utf-8") == "x = 2"
    assert _recent_paths(app, "Recent Scripts") == [saved, original]

    reopened = managed_measurement_app()
    assert _recent_paths(reopened, "Recent Sequences") == []
    reopened._main_window.tabs.setCurrentIndex(reopened._TAB_EDITOR)
    _recent_actions(reopened, "Recent Scripts")[1].trigger()
    assert reopened._main_window.tabs.currentIndex() == reopened._TAB_EDITOR
    assert reopened._main_window.script_tab.current_pane().path == original
    assert reopened._main_window.script_tab.text == "x = 2"
    assert _recent_paths(reopened, "Recent Scripts") == [original, saved]


def test_failed_script_io_does_not_record_recent_files(
    managed_measurement_app, isolated_settings, monkeypatch, tmp_path
):
    app = managed_measurement_app()
    app._main_window.tabs.setCurrentIndex(app._TAB_EDITOR)
    error = Mock()
    monkeypatch.setattr(QMessageBox, "critical", error)
    original = tmp_path / "original.py"
    original.write_text("x = 1", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(original), ""))
    app._act_open.trigger()

    missing = tmp_path / "missing" / "script.py"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(missing), ""))
    app._act_save_as.trigger()
    assert app._main_window.script_tab.current_pane().path == original

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(missing), ""))
    app._act_open.trigger()
    assert error.call_count == 2
    assert _recent_paths(app, "Recent Scripts") == [original]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
