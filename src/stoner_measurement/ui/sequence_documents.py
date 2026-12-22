"""Sequence documents and their shared measurement editor."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from qtpy.QtCore import QObject
from qtpy.QtWidgets import QFileDialog, QMessageBox

from stoner_measurement.qt_compat import pyqtSignal
from stoner_measurement.resources import find_predefined_sequence, find_sequence_template

if TYPE_CHECKING:
    from stoner_measurement.core.sequence_engine import SequenceEngine
    from stoner_measurement.ui.main_window import MainWindow


@dataclass
class SequenceDocument:
    """Serialized state and file metadata for one open measurement sequence."""

    document_id: str
    display_name: str
    data: dict[str, Any]
    path: Path | None = None
    clean_digest: str = ""


class SequenceDocumentController(QObject):
    """Manage sequence tabs backed by a single live editor and engine.

    Inactive documents retain serialized state. Activating a tab restores its
    sequence into the shared editor before publishing its steps to the engine.
    """

    document_changed = pyqtSignal()
    file_opened = pyqtSignal()
    recent_file_used = pyqtSignal(object)

    def __init__(self, view: MainWindow, engine: SequenceEngine, *, default_directory: str) -> None:
        super().__init__(view)
        self._view = view
        self._engine = engine
        self.default_directory = default_directory
        self._documents: dict[str, SequenceDocument] = {}
        self._active_id: str | None = None
        self._untitled_counter = 0
        self._switching = False
        self._tabs = view.sequence_tabs
        self._tabs.currentChanged.connect(self._on_tab_changed)
        self._tabs.tabCloseRequested.connect(self.close_tab)
        self._tabs.tabMoved.connect(self._on_tab_moved)

    def sync_steps(self) -> None:
        """Publish the steps captured from the GUI to the sequence engine."""
        self._engine.update_sequence_tree(self._view.dock_panel.sequence_steps)

    @property
    def active_title(self) -> str | None:
        """Return the active sequence name with its live dirty indicator."""
        document = self.active_document
        if document is None:
            return None
        dirty = self._digest(self.current_data()) != document.clean_digest
        return f"{document.display_name} *" if dirty else document.display_name

    def _start_directory(self, path: Path | None) -> str:
        return str(path.parent) if path is not None else self.default_directory

    @property
    def active_document(self) -> SequenceDocument | None:
        """Return the active sequence document, if one has been created."""
        if self._active_id is None:
            return None
        return self._documents.get(self._active_id)

    @staticmethod
    def _digest(data: dict[str, Any]) -> str:
        """Return the SHA-256 digest of canonical sequence JSON data."""
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(canonical).hexdigest()

    def current_data(self) -> dict[str, Any]:
        """Serialize the sequence currently displayed in the shared editor."""
        from stoner_measurement.core.serializer import sequence_to_json

        return sequence_to_json(
            self._view.dock_panel.sequence_steps,
            display_plugin=self._engine.preferred_display_plugin,
        )

    def _new_document(
        self,
        data: dict[str, Any],
        *,
        path: Path | None = None,
        migrated: bool = False,
        dirty: bool = False,
    ) -> SequenceDocument:
        """Create a sequence document with a stable identity and tab name."""
        data = dict(data)
        data.setdefault("display_plugin", "cartesian")
        if path is None:
            self._untitled_counter += 1
            display_name = f"Untitled {self._untitled_counter}"
        else:
            display_name = path.name
        clean_digest = "" if migrated or dirty else self._digest(data)
        return SequenceDocument(
            document_id=uuid4().hex,
            display_name=display_name,
            data=data,
            path=path,
            clean_digest=clean_digest,
        )

    def _add_document(
        self,
        document: SequenceDocument,
        *,
        activate: bool = True,
    ) -> int:
        """Add *document* to the backing store and sequence tab bar."""
        self._documents[document.document_id] = document
        tabs = self._tabs
        self._switching = True
        try:
            index = tabs.addTab(document.display_name)
            tabs.setTabData(index, document.document_id)
            if activate:
                tabs.setCurrentIndex(index)
        finally:
            self._switching = False
        if activate:
            if not self._activate_document(document.document_id):
                self._select_tab(self._active_id)
        else:
            self._refresh_tab_titles()
        return index

    def _document_at(self, index: int) -> SequenceDocument | None:
        """Return the document represented by sequence-tab *index*."""
        if index < 0:
            return None
        document_id = self._tabs.tabData(index)
        return self._documents.get(document_id)

    def _tab_index(self, document_id: str) -> int:
        """Return the tab index for *document_id*, or ``-1``."""
        tabs = self._tabs
        for index in range(tabs.count()):
            if tabs.tabData(index) == document_id:
                return index
        return -1

    def _select_tab(self, document_id: str | None) -> None:
        """Reflect a controller-driven selection without restoring the editor again."""
        self._switching = True
        try:
            index = self._tab_index(document_id) if document_id is not None else -1
            self._tabs.setCurrentIndex(index)
        finally:
            self._switching = False

    def store_active(self) -> None:
        """Commit the live editor and store it in the active document."""
        document = self.active_document
        if document is None:
            return
        self._view.config_panel.commit_pending_changes()
        document.data = self.current_data()
        self._refresh_tab_titles()

    def _activate_document(self, document_id: str) -> bool:
        """Load one stored sequence into the shared measurement editor."""
        document = self._documents.get(document_id)
        if document is None:
            return False
        if document_id == self._active_id:
            self._refresh_tab_titles()
            return True
        try:
            steps, migrated = self._steps_from_json(document.data)
            self._resolve_sequence_display(document)
        except (KeyError, ImportError, AttributeError, ValueError, TypeError, RuntimeError) as exc:
            QMessageBox.critical(
                self._view.window(),
                "Switch Sequence",
                f"Could not restore sequence {document.display_name!r}:\n{exc}",
            )
            return False
        self._view.config_panel.show_plugin(None)
        self._view.dock_panel.load_sequence(steps)
        self._active_id = document_id
        if migrated:
            document.data = self.current_data()
            document.clean_digest = ""
        self.sync_steps()
        self._refresh_tab_titles()
        self.document_changed.emit()
        return True

    def _resolve_sequence_display(self, document: SequenceDocument) -> None:
        """Let the user reconcile an incoming sequence's display preference."""
        requested = document.data["display_plugin"]
        host = self._view.plot_display_host
        current = host.factory_id
        if requested == current:
            self._engine.preferred_display_plugin = requested
            return
        factories = host.registry.factories
        requested_name = getattr(factories.get(requested), "name", requested)
        current_name = getattr(factories.get(current), "name", current)
        dialog = QMessageBox(self._view.window())
        dialog.setWindowTitle("Sequence display")
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setText(
            f"Sequence {document.display_name!r} requests {requested_name!r}, "
            f"but the current display is {current_name!r}."
        )
        dialog.setInformativeText(
            "Use the current display for this sequence, switch to its requested "
            "display, or ignore the difference. Switching displays clears plotted "
            "state and retains acquired data. If you ignore the difference, the "
            "generated script will still select the sequence's requested display."
        )
        use_current = dialog.addButton(
            "Use current display for sequence", QMessageBox.ButtonRole.AcceptRole
        )
        switch = dialog.addButton("Switch to sequence display", QMessageBox.ButtonRole.ActionRole)
        ignore = dialog.addButton("Ignore", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(switch)
        dialog.setEscapeButton(ignore)
        dialog.exec()
        if dialog.clickedButton() is use_current:
            document.data["display_plugin"] = current
            self._engine.preferred_display_plugin = current
        elif dialog.clickedButton() is switch:
            self._engine.select_display_plugin(requested)
        else:
            self._engine.preferred_display_plugin = requested

    def _on_tab_changed(self, index: int) -> None:
        """Snapshot the outgoing sequence and restore the selected document."""
        if self._switching:
            return
        target = self._document_at(index)
        if target is None or target.document_id == self._active_id:
            return
        previous_id = self._active_id
        if self._engine.is_running:
            self._select_tab(previous_id)
            return
        self.store_active()
        if not self._activate_document(target.document_id):
            self._select_tab(previous_id)

    def _on_tab_moved(self, _from: int, _to: int) -> None:
        """Keep backing-store iteration order aligned with visual tab order."""
        tabs = self._tabs
        ordered_ids = [tabs.tabData(index) for index in range(tabs.count())]
        self._documents = {
            document_id: self._documents[document_id]
            for document_id in ordered_ids
            if document_id in self._documents
        }

    def is_dirty(self, document: SequenceDocument) -> bool:
        """Return whether *document* differs from its clean baseline."""
        return self._digest(document.data) != document.clean_digest

    def _refresh_tab_titles(self) -> None:
        """Refresh sequence tab names and dirty markers from document state."""
        tabs = self._tabs
        for index in range(tabs.count()):
            document = self._document_at(index)
            if document is None:
                continue
            suffix = " *" if self.is_dirty(document) else ""
            tabs.setTabText(index, f"{document.display_name}{suffix}")

    def mark_active_clean(self) -> None:
        """Set the current sequence as the saved/loaded clean baseline."""
        document = self.active_document
        if document is not None:
            document.data = self.current_data()
            document.clean_digest = self._digest(document.data)
        self._refresh_tab_titles()
        self.document_changed.emit()

    @staticmethod
    def _steps_from_json(data: dict) -> tuple[list, bool]:
        """Deserialize sequence JSON and report whether reserved names changed."""
        from stoner_measurement.core.serializer import sequence_from_json

        renamed_instances: list[tuple[str, str]] = []
        steps = sequence_from_json(
            data,
            on_reserved_name_renamed=lambda old, new: renamed_instances.append((old, new)),
        )
        return steps, bool(renamed_instances)

    def _load_template_sequence(self) -> bool:
        """Load the default sequence template, or an empty sequence if none is found.

        The template is loaded from ``sequence_template.json`` using the same
        lookup order as predefined toolbar sequences:

        * ``<user-config-dir>/sequences/sequence_template.json``
        * bundled ``stoner_measurement.conf/sequences/sequence_template.json``

        If no template is found, or the file cannot be parsed, an empty
        sequence is loaded instead.

        Returns:
            (bool):
                ``True`` when reserved instance names were migrated while
                loading the template, otherwise ``False``.
        """
        template_path = find_sequence_template()
        if template_path is not None:
            try:
                data = json.loads(template_path.read_text(encoding="utf-8"))
                steps, migrated = self._steps_from_json(data)
                self._engine.select_display_plugin(data.get("display_plugin", "cartesian"))
                self._view.dock_panel.load_sequence(steps)
                return migrated
            except (
                OSError,
                json.JSONDecodeError,
                KeyError,
                ImportError,
                AttributeError,
                RuntimeError,
            ):
                pass
        self._view.dock_panel.load_sequence([])
        return False

    def new(self) -> None:
        """Open a new sequence document populated from the default template."""
        if self._engine.is_running:
            return
        self.store_active()
        template_migrated = self._load_template_sequence()
        document = self._new_document(
            self.current_data(),
            migrated=template_migrated,
        )
        self._add_document(document, activate=False)
        self._active_id = document.document_id
        self._select_tab(document.document_id)
        self.sync_steps()
        self._refresh_tab_titles()
        self.document_changed.emit()

    def open(self) -> None:
        """Open a saved measurement sequence from a JSON file.

        Prompts the user to select a ``.json`` file, loads it, deserialises
        the sequence, and populates the sequence tree.  Displays an error
        message if the file cannot be parsed.
        """
        document = self.active_document
        start_dir = self._start_directory(document.path if document is not None else None)
        path, _ = QFileDialog.getOpenFileName(
            self._view.window(),
            "Open Sequence",
            start_dir,
            "JSON Files (*.json);;All Files (*)",
        )
        if path:
            self.open_file(Path(path))

    def open_file(self, file_path: Path) -> None:
        """Open a sequence from disk or switch to its existing tab."""
        if self._engine.is_running:
            return
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
            _steps, migrated = self._steps_from_json(data)
        except (OSError, ValueError, KeyError, ImportError, AttributeError) as exc:
            QMessageBox.critical(
                self._view.window(),
                "Open Sequence",
                f"Could not load sequence from {file_path.name!r}:\n{exc}",
            )
            return
        resolved_path = file_path.resolve()
        for document in self._documents.values():
            if document.path is not None and document.path.resolve() == resolved_path:
                self._tabs.setCurrentIndex(self._tab_index(document.document_id))
                break
        else:
            self.store_active()
            document = self._new_document(data, path=file_path, migrated=migrated)
            self._add_document(document)
        if self._active_id == document.document_id:
            self.file_opened.emit()
            self.recent_file_used.emit(file_path)

    def import_from_data(self) -> None:
        """Reconstruct a measurement sequence from saved data-file metadata."""
        from stoner_measurement.core.sequence_metadata import sequence_json_from_data_file

        document = self.active_document
        start_dir = self._start_directory(document.path if document is not None else None)
        path, _ = QFileDialog.getOpenFileName(
            self._view.window(),
            "Import Sequence from Data",
            start_dir,
            "Saved Data (*.txt *.nxs *.h5 *.hdf5);;TDI Text Files (*.txt);;"
            "NeXus Files (*.nxs *.h5 *.hdf5);;All Files (*)",
        )
        if not path:
            return
        file_path = Path(path)
        try:
            data = sequence_json_from_data_file(file_path)
            _steps, _migrated = self._steps_from_json(data)
        except (
            OSError,
            ValueError,
            KeyError,
            ImportError,
            RuntimeError,
            AttributeError,
        ) as exc:
            QMessageBox.critical(
                self._view.window(),
                "Import Sequence from Data",
                f"Could not reconstruct a sequence from {file_path.name!r}:\n{exc}",
            )
            return
        if self._engine.is_running:
            return
        self.store_active()
        document = self._new_document(data, dirty=True)
        self._add_document(document)

    def save(self) -> None:
        """Save the current measurement sequence to the last-used file.

        Falls back to :meth:`save_as` when no file has been
        chosen yet.
        """
        document = self.active_document
        if document is None:
            return
        self.store_active()
        if document.path is None:
            self.save_as()
            return
        self.save_document(document, document.path)

    def save_as(self) -> bool:
        """Prompt the user for a file path and save the measurement sequence.

        The chosen JSON path becomes the destination for subsequent saves.
        """
        document = self.active_document
        if document is None:
            return False
        self.store_active()
        return self._save_document_as(document)

    def _save_document_as(self, document: SequenceDocument) -> bool:
        """Prompt for a path and save one sequence document."""
        start_dir = self._start_directory(document.path)
        path, _ = QFileDialog.getSaveFileName(
            self._view.window(),
            "Save Sequence",
            start_dir,
            "JSON Files (*.json);;All Files (*)",
        )
        if not path:
            return False
        file_path = Path(path)
        if file_path.suffix.lower() != ".json":
            file_path = file_path.with_suffix(".json")
        return self.save_document(document, file_path)

    def save_document(
        self,
        document: SequenceDocument,
        path: Path,
    ) -> bool:
        """Write a stored sequence document to *path*."""
        try:
            path.write_text(json.dumps(document.data, indent=2), encoding="utf-8")
        except (OSError, TypeError, ValueError) as exc:
            QMessageBox.critical(
                self._view.window(),
                "Save Sequence",
                f"Could not save sequence to {path.name!r}:\n{exc}",
            )
            return False
        document.path = path
        document.display_name = path.name
        document.clean_digest = self._digest(document.data)
        self._refresh_tab_titles()
        self.document_changed.emit()
        self.recent_file_used.emit(path)
        return True

    def _confirm_close_sequence(self, document: SequenceDocument) -> bool:
        """Resolve unsaved changes before closing one sequence document."""
        if not self.is_dirty(document):
            return True
        answer = QMessageBox.question(
            self._view.window(),
            "Unsaved Sequence Changes",
            f"Sequence {document.display_name!r} has unsaved changes. Save them before closing?",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.No:
            return True
        if document.path is None:
            return self._save_document_as(document)
        return self.save_document(document, document.path)

    def close_tab(self, index: int) -> None:
        """Close one sequence tab after resolving its dirty state."""
        if self._engine.is_running:
            return
        document = self._document_at(index)
        if document is None:
            return
        if document.document_id == self._active_id:
            self.store_active()
        if not self._confirm_close_sequence(document):
            return

        tabs = self._tabs
        closing_active = document.document_id == self._active_id
        next_document_id: str | None = None
        if closing_active and tabs.count() > 1:
            next_index = index + 1 if index + 1 < tabs.count() else index - 1
            next_document = self._document_at(next_index)
            next_document_id = next_document.document_id if next_document is not None else None

        self._switching = True
        try:
            tabs.removeTab(index)
        finally:
            self._switching = False
        del self._documents[document.document_id]

        if not closing_active:
            self._refresh_tab_titles()
            return

        self._active_id = None
        if next_document_id is None:
            self.new()
            return
        self._activate_document(next_document_id)
        self._select_tab(next_document_id)

    def confirm_close_all(self) -> bool:
        """Resolve dirty state for every sequence tab before application exit."""
        self.store_active()
        tabs = self._tabs
        documents = [
            document
            for index in range(tabs.count())
            if (document := self._document_at(index)) is not None
        ]
        return all(self._confirm_close_sequence(document) for document in documents)

    def open_predefined(self, sequence_name: str) -> None:
        """Open a predefined toolbar sequence as an untitled document."""
        path = find_predefined_sequence(sequence_name)
        if path is None:
            QMessageBox.warning(
                self._view.window(),
                "Load Sequence",
                f"Could not locate predefined sequence '{sequence_name}'.",
            )
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            _steps, migrated = self._steps_from_json(data)
        except (OSError, json.JSONDecodeError, KeyError, ImportError, AttributeError) as exc:
            QMessageBox.critical(
                self._view.window(), "Load Sequence", f"Could not load sequence:\n{exc}"
            )
            return
        if self._engine.is_running:
            return
        self.store_active()
        document = self._new_document(data, migrated=migrated)
        self._add_document(document)
