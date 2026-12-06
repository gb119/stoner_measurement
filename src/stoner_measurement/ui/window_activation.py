"""Show and activate application windows consistently."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qtpy.QtCore import Qt

if TYPE_CHECKING:
    from qtpy.QtWidgets import QWidget


def show_window_in_front(window: QWidget) -> None:
    """Restore a minimised window, then show, raise and activate it.

    Args:
        window (QWidget):
            Top-level window to bring forward.
    """
    if window.isMinimized():
        window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
    window.show()
    window.raise_()
    window.activateWindow()
