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


def _recent_actions(app, title):
    file_menu = next(
        action.menu() for action in app.menuBar().actions() if action.text() == "&File"
    )
    submenu = next(action.menu() for action in file_menu.actions() if action.text() == title)
    submenu.aboutToShow.emit()
    return submenu.actions()


def _recent_paths(app, title):
    return [Path(action.data()) for action in _recent_actions(app, title) if action.data()]


def test_recent_sequences_track_open_and_save_and_focus_the_existing_tab(
    managed_measurement_app, isolated_settings, monkeypatch, tmp_path
):
    app = managed_measurement_app()
    original = tmp_path / "source & sample.json"
    original.write_text(json.dumps(app._active_sequence_document.data), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(original), ""))
    app._act_open.trigger()
    opened_document = app._active_sequence_document
    assert opened_document.path == original

    app._act_new.trigger()
    saved = tmp_path / "second.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(saved.with_suffix("")), ""))
    app._act_save_as.trigger()
    assert saved.is_file()
    assert _recent_paths(app, "Recent Sequences") == [saved, original]
    assert _recent_paths(app, "Recent Scripts") == []

    tab_count = app._main_window.sequence_tabs.count()
    app._main_window.tabs.setCurrentIndex(app._TAB_EDITOR)
    original_action = _recent_actions(app, "Recent Sequences")[1]
    assert original_action.text() == "source && sample.json"
    assert original_action.toolTip() == str(original)
    original_action.trigger()
    assert app._main_window.tabs.currentIndex() == app._TAB_MEASUREMENT
    assert app._main_window.sequence_tabs.count() == tab_count
    assert app._active_sequence_document is opened_document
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
    assert _recent_paths(app, "Recent Scripts") == []

    app._main_window.tabs.setCurrentIndex(app._TAB_EDITOR)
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
    assert _recent_paths(app, "Recent Sequences") == []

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
