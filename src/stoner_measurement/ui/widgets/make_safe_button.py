"""Shared Make Safe button and menu action for controller windows."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from qtpy.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from qtpy.QtGui import QAction
from qtpy.QtWidgets import QMessageBox, QPushButton, QWidget

from stoner_measurement.ui.theme import button_swatch_stylesheet, colour, contrasting_text_colour

if TYPE_CHECKING:
    from stoner_measurement.ui.temperature_tasks import TemperatureTasks

logger = logging.getLogger(__name__)
_MAKE_SAFE_TOOLTIP = "Run the controller's Make Safe action"


class _MakeSafeResult(QObject):
    finished = Signal(object)


class _MakeSafeWork(QRunnable):
    """Run a controller action away from the Qt GUI thread."""

    def __init__(self, operation) -> None:
        super().__init__()
        self.operation = operation
        self.result = _MakeSafeResult()

    def run(self) -> None:
        error = None
        try:
            self.operation()
        except Exception as exc:
            logger.exception("Make Safe failed")
            error = exc
        self.result.finished.emit(error)


def start_make_safe(operation, finished) -> None:
    """Run a Make Safe operation off the GUI thread and report its result."""
    work = _MakeSafeWork(operation)
    work.result.finished.connect(finished, Qt.ConnectionType.QueuedConnection)
    QThreadPool.globalInstance().start(work)


class MakeSafeButton(QPushButton):
    """Share one background request between a shutdown button and menu action."""

    def __init__(self, engine, parent: QWidget | None = None, *, tasks: TemperatureTasks | None = None) -> None:
        super().__init__("Make Safe", parent)
        self._engine = engine
        self._tasks = tasks
        self._busy = False
        self.setObjectName("makeSafeButton")
        background = colour("make_safe_button")
        self.setStyleSheet(
            button_swatch_stylesheet(background, contrasting_text_colour(background))
            + f"QPushButton:disabled {{ background-color: {colour('mid')}; color: {colour('disabled_text')}; }}"
        )
        self.action = QAction(self.text(), self)
        self.action.setStatusTip(_MAKE_SAFE_TOOLTIP)
        self.action.triggered.connect(self._start)
        self.clicked.connect(self._start)
        safe_state_changed = getattr(engine.publisher, "safe_state_changed", None)
        if safe_state_changed is not None:
            safe_state_changed.connect(self._refresh_button, Qt.ConnectionType.QueuedConnection)
        self._refresh_button()

    def operation(self) -> None:
        """Run the attached controller's Make Safe action."""
        self._engine.make_safe()

    @Slot()
    def _refresh_button(self) -> None:
        safe = getattr(self._engine, "is_safe", False)
        self.setEnabled(not self._busy and not safe)
        self.setToolTip("Make Safe complete" if safe else _MAKE_SAFE_TOOLTIP)

    @Slot()
    def _start(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._refresh_button()
        self.action.setEnabled(False)
        self.setText("Making Safe…")
        if self._tasks is not None:
            if not self._tasks.submit(self, "make_safe", None, self.operation, self._done, self._finish):
                self._finish(None)
            return
        start_make_safe(self.operation, self._finish)

    def _done(self, _result) -> None:
        """Handle successful completion from the temperature operation queue."""
        self._finish(None)

    @Slot(object)
    def _finish(self, error: Exception | None) -> None:
        self.setText(self.action.text())
        self._busy = False
        self._refresh_button()
        self.action.setEnabled(True)
        if error is not None:
            QMessageBox.warning(self.window(), "Make Safe failed", str(error))
