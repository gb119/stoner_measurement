"""Exercise sequence saving, closing and importing through the window actions."""

import json
from unittest.mock import Mock

import pytest
from qtpy.QtWidgets import QFileDialog, QMessageBox

from stoner_measurement.core.serializer import sequence_to_json
from stoner_measurement.plugins.trace import DummyPlugin


def test_closing_last_clean_sequence_creates_a_new_tab(managed_measurement_app, monkeypatch):
    app = managed_measurement_app()
    documents = app._sequence_controller
    previous = documents.active_document
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: pytest.fail("A clean sequence should close quietly")
    )

    app._act_close_tab.trigger()

    assert app._main_window.sequence_tabs.count() == 1
    assert documents.active_document is not previous
    assert documents.active_document.path is None
    assert not documents.is_dirty(documents.active_document)


@pytest.mark.parametrize(
    ("answer", "destination", "closed"),
    [
        (QMessageBox.StandardButton.No, None, True),
        (QMessageBox.StandardButton.Cancel, None, False),
        (QMessageBox.StandardButton.Yes, "saved", True),
        (QMessageBox.StandardButton.Yes, None, False),
        (QMessageBox.StandardButton.Yes, "missing/saved", False),
    ],
)
def test_dirty_tab_close_honours_prompt_and_save_result(
    managed_measurement_app, monkeypatch, tmp_path, answer, destination, closed
):
    app = managed_measurement_app()
    documents = app._sequence_controller
    original = documents.active_document
    dock = app._main_window.dock_panel
    dock.load_sequence([DummyPlugin()])
    question = Mock(return_value=answer)
    monkeypatch.setattr(QMessageBox, "question", question)
    save_dialog = Mock(return_value=(str(tmp_path / destination) if destination else "", ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", save_dialog)

    app._act_close_tab.trigger()

    question.assert_called_once()
    assert (documents.active_document is not original) is closed
    assert save_dialog.call_count == int(answer == QMessageBox.StandardButton.Yes)
    if destination == "saved":
        saved = tmp_path / "saved.json"
        assert json.loads(saved.read_text(encoding="utf-8")) == original.data
        assert original.path == saved
        assert not documents.is_dirty(original)
    if not closed:
        assert original.path is None
        assert [type(step) for step in dock.sequence_steps] == [DummyPlugin]
        assert documents.is_dirty(original)


@pytest.mark.parametrize(("name", "migrated"), [("reading", False), ("filter", True)])
def test_open_sequence_marks_migrated_documents_dirty(
    managed_measurement_app, monkeypatch, tmp_path, name, migrated
):
    app = managed_measurement_app()
    data = sequence_to_json([DummyPlugin()])
    data["steps"][0]["plugin"]["instance_name"] = name
    path = tmp_path / "sequence.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))

    app._act_open.trigger()

    documents = app._sequence_controller
    document = documents.active_document
    assert document.path == path
    assert documents.is_dirty(document) is migrated
    assert app._main_window.sequence_tabs.tabText(1) == f"sequence.json{' *' if migrated else ''}"


def test_import_data_activates_a_new_unsaved_sequence(
    managed_measurement_app, monkeypatch, tmp_path
):
    app = managed_measurement_app()
    documents = app._sequence_controller
    previous = documents.active_document
    app._main_window.dock_panel.load_sequence([DummyPlugin()])
    outgoing_data = documents.current_data()
    data_path = tmp_path / "measurement.txt"
    imported = DummyPlugin()
    imported.instance_name = "from_data"
    read_metadata = Mock(return_value=sequence_to_json([imported]))
    monkeypatch.setattr(
        "stoner_measurement.core.sequence_metadata.sequence_json_from_data_file", read_metadata
    )
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(data_path), ""))

    app._act_import_data.trigger()

    read_metadata.assert_called_once_with(data_path)
    assert previous.data == outgoing_data
    assert documents.active_document is not previous
    assert documents.active_document.path is None
    assert documents.is_dirty(documents.active_document)
    assert [step.instance_name for step in app._main_window.dock_panel.sequence_steps] == [
        "from_data"
    ]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
