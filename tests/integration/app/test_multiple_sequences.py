"""Integration tests for serialized multi-sequence document tabs."""

from __future__ import annotations

import json
import sys
from unittest.mock import PropertyMock

import pytest
from qtpy.QtGui import QCloseEvent
from qtpy.QtWidgets import QFileDialog, QMessageBox

from stoner_measurement.app import MeasurementApp
from stoner_measurement.plugins.trace import DummyPlugin


@pytest.fixture(autouse=True)
def _manage_measurement_apps(monkeypatch, managed_measurement_app):
    """Shut down every application created by a test before Qt deletion."""
    monkeypatch.setattr(sys.modules[__name__], "MeasurementApp", managed_measurement_app)


def test_startup_creates_one_sequence_document_and_tab(qapp):
    app = MeasurementApp()
    try:
        tabs = app._main_window.sequence_tabs
        documents = app._sequence_controller
        assert tabs.count() == len(documents._documents) == 1
        assert documents.active_document is not None
        assert documents.active_document.document_id == tabs.tabData(0)
    finally:
        app._engine.shutdown()


def test_new_sequence_snapshots_outgoing_tree_and_switch_restores_it(qapp):
    app = MeasurementApp()
    try:
        documents = app._sequence_controller
        first = documents.active_document
        tabs = app._main_window.sequence_tabs
        first_index = tabs.currentIndex()
        editor = app._main_window.dock_panel
        engine = app._engine
        editor.load_sequence([DummyPlugin()])

        app._act_new.trigger()

        assert tabs.count() == 2
        assert documents.active_document is not first
        assert len(first.data["steps"]) == 1

        tabs.setCurrentIndex(first_index)

        assert documents.active_document is first
        assert app._main_window.dock_panel is editor
        assert app._engine is engine
        (restored,) = editor.sequence_steps
        assert isinstance(restored, DummyPlugin)
        assert engine.namespace["sequence"].steps[0] is restored
    finally:
        app._engine.shutdown()


def test_dirty_sequence_close_cancel_keeps_tab_open(qapp, monkeypatch):
    app = MeasurementApp()
    try:
        app._main_window.dock_panel.load_sequence([DummyPlugin()])
        index = app._main_window.sequence_tabs.currentIndex()
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args: QMessageBox.StandardButton.Cancel,
        )

        app._main_window.sequence_tabs.tabCloseRequested.emit(index)

        assert app._main_window.sequence_tabs.count() == 1
        assert len(app._sequence_controller._documents) == 1
        assert len(app._main_window.dock_panel.sequence_steps) == 1
    finally:
        app._engine.shutdown()


def test_close_all_checks_documents_in_tab_order_and_stops_on_cancel(qapp, monkeypatch):
    app = MeasurementApp()
    try:
        app._act_new.trigger()
        app._act_new.trigger()
        tabs = app._main_window.sequence_tabs
        tabs.moveTab(2, 0)
        ordered_ids = [tabs.tabData(index) for index in range(tabs.count())]
        checked: list[str] = []

        def confirm(document):
            checked.append(document.document_id)
            return len(checked) < 2

        monkeypatch.setattr(app._sequence_controller, "_confirm_close_sequence", confirm)

        event = QCloseEvent()
        app.closeEvent(event)
        assert not event.isAccepted()
        assert tabs.count() == 3
        assert checked == ordered_ids[:2]
    finally:
        app._engine.shutdown()


def test_inactive_document_can_be_saved_without_loading_it(qapp, tmp_path):
    app = MeasurementApp()
    try:
        first = app._sequence_controller.active_document
        assert first is not None
        app._main_window.dock_panel.load_sequence([DummyPlugin()])
        app._sequence_controller.store_active()
        app._act_new.trigger()
        assert app._sequence_controller.active_document is not first
        destination = tmp_path / "first.json"

        assert app._sequence_controller.save_document(first, destination) is True

        assert json.loads(destination.read_text(encoding="utf-8")) == first.data
        assert app._sequence_controller.is_dirty(first) is False
        assert app._sequence_controller.active_document is not first
    finally:
        app._engine.shutdown()


def test_opening_an_already_open_path_focuses_existing_tab(qapp, monkeypatch, tmp_path):
    app = MeasurementApp()
    try:
        sequence_path = tmp_path / "sequence.json"
        sequence_path.write_text(
            json.dumps(app._sequence_controller.active_document.data),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            QFileDialog,
            "getOpenFileName",
            lambda *_args: (str(sequence_path), "JSON Files"),
        )

        app._act_open.trigger()
        opened_id = app._sequence_controller.active_document.document_id
        app._main_window.sequence_tabs.setCurrentIndex(0)
        app._act_open.trigger()

        assert app._main_window.sequence_tabs.count() == 2
        assert app._sequence_controller.active_document.document_id == opened_id
    finally:
        app._engine.shutdown()


def test_sequence_tabs_keep_the_active_document_while_engine_is_running(qapp, monkeypatch):
    app = MeasurementApp()
    try:
        app._act_new.trigger()
        tabs = app._main_window.sequence_tabs
        active = app._sequence_controller.active_document
        with monkeypatch.context() as running:
            running.setattr(type(app._engine), "is_running", PropertyMock(return_value=True))
            app._on_engine_status_changed("Running")
            assert not tabs.isEnabled()
            tabs.setCurrentIndex(0)
            tabs.tabCloseRequested.emit(1)
            assert tabs.currentIndex() == 1
            assert tabs.count() == 2
            assert app._sequence_controller.active_document is active

        app._on_engine_status_changed("Idle")
        assert tabs.isEnabled()
    finally:
        app._engine.shutdown()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
