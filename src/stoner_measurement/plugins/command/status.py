"""StatusCommand — built-in command plugin for updating the application status bar.

:class:`StatusCommand` is a concrete :class:`CommandPlugin` that evaluates a
Python expression to obtain a status string and emits it to the sequence
engine's ``status_changed`` signal, which is wired to the application status
bar.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qtpy.QtWidgets import QFormLayout, QLineEdit, QWidget

from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.qt_compat import pyqtSignal
from stoner_measurement.ui.widgets import WrappingLabel

if TYPE_CHECKING:
    from stoner_measurement.core.sequence_engine import SequenceEngine


def _safe_disconnect(signal: Any, slot: Any) -> None:
    """Disconnect *signal* from *slot*, silently ignoring errors if not connected.

    Args:
        signal (Any):
            The PyQt signal from which to disconnect.
        slot (Any):
            The callable slot to disconnect.
    """
    try:
        signal.disconnect(slot)
    except (TypeError, RuntimeError):
        pass


class StatusCommand(CommandPlugin):
    """Update the application status bar with a custom message.

    Use this command when you want to show progress or context information to
    the user while a sequence is running. Typical examples include indicating
    the current step, the current scan index, or a short description of the
    stage the sequence is entering.

    In the configuration panel, set the **status expression** to the text you
    want to appear in the status bar. This can be a fixed string or a Python
    expression that uses current sequence variables, for example::

        "f'Step {step_index} of {total_steps} complete'"

    When the step runs, the resolved text is sent to the application's status
    bar.

    The configuration tab contains the standard instance-name field together
    with the **status expression** editor. The Help/About tab uses this
    docstring to explain how the expression is evaluated and how the resulting
    text is routed to the application's status display.

    Attributes:
        status_expr (str):
            Python expression string that evaluates to the status text.
            Defaults to ``"'Ready'"``.
        status_message (pyqtSignal[str]):
            Emitted by :meth:`execute` with the resolved status string.
            Automatically connected to the engine's ``status_changed`` signal
            when the plugin is attached to a
            :class:`~stoner_measurement.core.sequence_engine.SequenceEngine`.
            The :meth:`execute` and :meth:`__call__` methods also accept an
            optional keyword parameter ``status`` that overrides the evaluated
            ``status_expr`` for that call.
        instance_name (str):
            Inherited Python identifier for this instance in the Script tab and
            QtConsole.
        comment (str):
            Inherited optional note displayed beside this step.
        sequence_engine (SequenceEngine | None):
            Inherited owning engine and its live namespace; None while
            detached.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        With an instance named ``status`` in the sequence, use the
        QtConsole to inspect or edit it before running. Substitute your
        instance name if different; result data reflects completed steps::

            status.status_expr = "f'Point {counter.ix} complete'"
    """

    #: Signal emitted by execute() — the resolved status string.
    status_message = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        """Initialise with a default status expression."""
        super().__init__(parent)
        self._sequence_engine_ref: SequenceEngine | None = None
        self.status_expr: str = "'Ready'"

    # ------------------------------------------------------------------
    # sequence_engine property — auto-wires status_message to engine
    # ------------------------------------------------------------------

    @property  # type: ignore[override]
    def sequence_engine(self) -> SequenceEngine | None:
        """Active sequence engine, or ``None`` when the plugin is detached.

        Overrides the class-level attribute from
        :class:`~stoner_measurement.plugins.base_plugin.BasePlugin` with a
        full property so that the setter can automatically connect the
        :attr:`status_message` signal to the engine's ``status_changed``
        signal whenever the engine reference changes.

        Returns:
            (SequenceEngine | None):
                The owning engine, or ``None`` if not attached.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.status import StatusCommand
            >>> from stoner_measurement.core.sequence_engine import SequenceEngine
            >>> engine = SequenceEngine()
            >>> cmd = StatusCommand()
            >>> cmd.sequence_engine is None
            True
            >>> engine.add_plugin("status", cmd)
            >>> cmd.sequence_engine is engine
            True
            >>> engine.shutdown()
        """
        return self._sequence_engine_ref

    @sequence_engine.setter
    def sequence_engine(self, engine: SequenceEngine | None) -> None:
        """Set the owning engine, wiring :attr:`status_message` to its signal.

        Disconnects from the old engine's ``status_changed`` signal (if any),
        then connects to the new engine's ``status_changed`` signal (if any).

        Args:
            engine (SequenceEngine | None):
                New owning engine, or ``None`` to detach.
        """
        if self._sequence_engine_ref is not None:
            _safe_disconnect(self.status_message, self._sequence_engine_ref.status_changed)

        self._sequence_engine_ref = engine

        if engine is not None:
            self.status_message.connect(engine.status_changed)

    @property
    def name(self) -> str:
        """Unique identifier for the status command.

        Returns:
            (str):
                ``"Status"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.status import StatusCommand
            >>> StatusCommand().name
            'Status'
        """
        return "Status"

    def execute(self, *, status: str | None = None) -> None:
        """Evaluate :attr:`status_expr` and emit the result as a status message.

        Emits :attr:`status_message` with the resolved string, which is
        automatically forwarded to the engine's ``status_changed`` signal and
        from there to the application status bar.

        Keyword Parameters:
            status (str | None):
                When provided, this string is used directly as the status
                message, overriding the evaluated :attr:`status_expr` setting.

        Raises:
            RuntimeError:
                If the plugin is not attached to a sequence engine and
                ``status`` is not provided.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.status import StatusCommand
            >>> from stoner_measurement.core.sequence_engine import SequenceEngine
            >>> engine = SequenceEngine()
            >>> cmd = StatusCommand()
            >>> engine.add_plugin("status", cmd)
            >>> received = []
            >>> engine.status_changed.connect(received.append)
            >>> cmd.execute(status="Running step 1")
            >>> received[-1]
            'Running step 1'
            >>> engine.shutdown()
        """
        if status is None:
            status = str(self.eval(self.status_expr))
        self.status_message.emit(status)

    def __call__(self, *, status: str | None = None) -> None:
        """Invoke :meth:`execute`, allowing the plugin to be called as ``plugin()``.

        Keyword Parameters:
            status (str | None):
                Passed through to :meth:`execute`.  When provided, overrides
                the configured :attr:`status_expr` setting.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.status import StatusCommand
            >>> from stoner_measurement.core.sequence_engine import SequenceEngine
            >>> engine = SequenceEngine()
            >>> cmd = StatusCommand()
            >>> engine.add_plugin("status", cmd)
            >>> received = []
            >>> engine.status_changed.connect(received.append)
            >>> cmd(status="Done")
            >>> received[-1]
            'Done'
            >>> engine.shutdown()
        """
        self.execute(status=status)

    def config_widget(self, parent: QWidget | None = None) -> QWidget:
        """Return a settings widget with a status-expression editor.

        Displays a :class:`~PyQt6.QtWidgets.QFormLayout` containing a
        :class:`~PyQt6.QtWidgets.QLineEdit` that accepts a Python expression
        string for the status message, and a brief description label.

        Keyword Parameters:
            parent (QWidget | None):
                Optional Qt parent widget.

        Returns:
            (QWidget):
                The settings widget for the *Settings* tab.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.status import StatusCommand
            >>> from qtpy.QtWidgets import QWidget
            >>> isinstance(StatusCommand().config_widget(), QWidget)
            True
        """
        widget = QWidget(parent)
        layout = QFormLayout(widget)

        status_edit = QLineEdit(self.status_expr, widget)
        status_edit.setToolTip(
            "Python expression evaluated in the sequence engine namespace. "
            "Must produce a string. "
            "Example: f'Step {step_index} complete'"
        )

        def _apply() -> None:
            self.status_expr = status_edit.text().strip()

        status_edit.editingFinished.connect(_apply)
        layout.addRow("Status expression:", status_edit)
        layout.addRow(
            WrappingLabel(
                "<i>Expression is evaluated at runtime in the sequence "
                "engine namespace.  Result is sent to the status bar.</i>",
                widget,
            )
        )
        widget.setLayout(layout)
        return widget

    def to_json(self) -> dict[str, Any]:
        """Serialise the status command configuration to a JSON-compatible dict.

        Returns:
            (dict[str, Any]):
                Base dict from
                :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.to_json`
                extended with ``"status_expr"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.status import StatusCommand
            >>> d = StatusCommand().to_json()
            >>> d["type"]
            'command'
            >>> "status_expr" in d
            True
        """
        d = super().to_json()
        d["status_expr"] = self.status_expr
        return d

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        """Restore :attr:`status_expr` from a serialised dict.

        Args:
            data (dict[str, Any]):
                Serialised dict as produced by :meth:`to_json`.
        """
        if "status_expr" in data:
            self.status_expr = data["status_expr"]
