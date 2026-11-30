"""Display an uncaught sequence-script exception and its traceback."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from qtpy.QtCore import Qt
from qtpy.QtGui import QFontDatabase
from qtpy.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from stoner_measurement.ui.font_aware_tabs import FontAwareTabWidget

if TYPE_CHECKING:
    from stoner_measurement.core.sequence_engine import ScriptFailure


class ScriptErrorDialog(QDialog):
    """Show the exception separately and offer the complete diagnostic as text."""

    def __init__(self, failure: ScriptFailure, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Script failed")
        self.resize(680, 460)
        self._report = failure.traceback_text

        layout = QVBoxLayout(self)
        if failure.step:
            step = QLabel(f"Sequence step: {failure.step}", self)
            step.setTextFormat(Qt.TextFormat.PlainText)
            step.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            step.setWordWrap(True)
            layout.addWidget(step)
            self._report = f"{step.text()}\n\n{self._report}"

        message = QPlainTextEdit(failure.message, self)
        message.setObjectName("exceptionMessage")
        message.setAccessibleName("Exception message")
        message.setReadOnly(True)
        message.setFixedHeight(3 * message.fontMetrics().lineSpacing() + 14)
        layout.addWidget(message)

        details = FontAwareTabWidget(self)
        code_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        if failure.frames:
            frames = QTreeWidget(details)
            frames.setObjectName("tracebackFrames")
            frames.setAccessibleName("Traceback frames")
            frames.setHeaderHidden(True)
            for frame in failure.frames:
                filename = Path(frame.filename).name
                location = "Sequence script" if filename == "<sequence>" else filename
                function = "top level" if frame.name == "<module>" else frame.name
                item = QTreeWidgetItem(frames, [f"{location}:{frame.lineno} in {function}"])
                if frame.line:
                    source = QTreeWidgetItem(item, [frame.line])
                    source.setFont(0, code_font)
                if frame.filename != filename:
                    QTreeWidgetItem(item, [frame.filename])
            details.addTab(frames, "Frames")
            last_frame = frames.topLevelItem(frames.topLevelItemCount() - 1)
            last_frame.setExpanded(True)
            frames.setCurrentItem(last_frame)

        traceback_view = QPlainTextEdit(failure.traceback_text, details)
        traceback_view.setObjectName("fullTraceback")
        traceback_view.setAccessibleName("Full traceback")
        traceback_view.setReadOnly(True)
        traceback_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        traceback_view.setFont(code_font)
        details.addTab(traceback_view, "Full traceback")
        layout.addWidget(details, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        self._copy_button = buttons.addButton("Copy report", QDialogButtonBox.ButtonRole.ActionRole)
        self._copy_button.clicked.connect(self._copy_report)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _copy_report(self) -> None:
        """Copy the exception, traceback and any sequence-step attribution."""
        QApplication.clipboard().setText(self._report)
        self._copy_button.setText("Report copied")
