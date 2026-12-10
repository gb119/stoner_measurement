"""WaitCommand — built-in command plugin for pausing sequence execution.

:class:`WaitCommand` is a concrete :class:`CommandPlugin` that evaluates a
Python expression to obtain a delay in seconds and then sleeps the sequence
execution for that duration.
"""

from __future__ import annotations

import time
from math import isfinite
from typing import Any

from qtpy.QtWidgets import QFormLayout, QWidget

from stoner_measurement.plugins.command.base import CommandPlugin
from stoner_measurement.ui.widgets import TimeIntervalSpinBox, WrappingLabel


class WaitCommand(CommandPlugin):
    """Pause the sequence for a specified time.

    Use this command when the sequence needs to wait before continuing. Common
    uses include allowing a system to settle after a change, adding a fixed
    delay between steps, or making the delay depend on values already present
    in the sequence namespace.

    In the configuration panel, enter an interval such as ``500 ms`` or
    ``2 min``. You can also enter a Python expression that returns seconds,
    for example::

        "settling_time * 1.5"

    When the step runs, the sequence sleeps for the resulting number of
    seconds.

    The configuration tab contains the standard instance-name field and a
    single **delay expression** editor. The Help/About tab uses this docstring
    to explain that the expression is evaluated in the sequence namespace and
    converted to a delay in seconds.

    Attributes:
        delay_expr (str):
            Python expression string that evaluates to a delay in seconds.  Defaults to ``"1.0"``.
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
        With an instance named ``wait`` in the sequence, use the
        QtConsole to inspect or edit it before running. Substitute your
        instance name if different; result data reflects completed steps::

            wait.delay_expr = "settling_time * 1.5"
    """

    def __init__(self, parent=None) -> None:
        """Initialise with a default delay expression."""
        super().__init__(parent)
        self.delay_expr: str = "1.0"

    @property
    def name(self) -> str:
        """Unique identifier for the wait command.

        Returns:
            (str):
                ``"Wait"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.wait import WaitCommand
            >>> WaitCommand().name
            'Wait'
        """
        return "Wait"

    def execute(self, *, delay: float | None = None) -> None:
        """Evaluate :attr:`delay_expr` and sleep for the resulting duration.

        Keyword Parameters:
            delay (float | None):
                When provided, this value is used directly as the sleep
                duration in seconds, overriding the evaluated
                :attr:`delay_expr` setting.

        Raises:
            RuntimeError:
                If the plugin is not attached to a sequence engine and
                ``delay`` is not provided.
            TypeError:
                If :attr:`delay_expr` does not evaluate to a numeric value
                and ``delay`` is not provided.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.wait import WaitCommand
            >>> cmd = WaitCommand()
            >>> import time
            >>> t0 = time.monotonic()
            >>> cmd.execute(delay=0.01)
            >>> time.monotonic() - t0 >= 0.01
            True
        """
        if delay is None:
            delay = self.eval_float(self.delay_expr)
        time.sleep(delay)

    def __call__(self, *, delay: float | None = None) -> None:
        """Invoke :meth:`execute`, allowing the plugin to be called as ``plugin()``.

        Keyword Parameters:
            delay (float | None):
                Passed through to :meth:`execute`.  When provided, overrides
                the configured :attr:`delay_expr` setting.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.wait import WaitCommand
            >>> cmd = WaitCommand()
            >>> import time
            >>> t0 = time.monotonic()
            >>> cmd(delay=0.01)
            >>> time.monotonic() - t0 >= 0.01
            True
        """
        self.execute(delay=delay)

    def config_widget(self, parent: QWidget | None = None) -> QWidget:
        """Return a settings widget with a delay-expression editor.

        The form contains a :class:`~stoner_measurement.ui.widgets.TimeIntervalSpinBox`
        that accepts a duration or an expression, and a brief description label.

        Keyword Parameters:
            parent (QWidget | None):
                Optional Qt parent widget.

        Returns:
            (QWidget):
                The settings widget for the *Settings* tab.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.wait import WaitCommand
            >>> from qtpy.QtWidgets import QWidget
            >>> isinstance(WaitCommand().config_widget(), QWidget)
            True
        """
        widget = QWidget(parent)
        layout = QFormLayout(widget)

        # Saved waits store fixed durations as strings as well as expressions.
        initial_delay: float | str = self.delay_expr
        try:
            seconds = float(self.delay_expr)
        except ValueError:
            pass
        else:
            if isfinite(seconds):
                initial_delay = seconds
        delay_edit = TimeIntervalSpinBox(
            widget,
            value=initial_delay,
            allow_expressions=True,
        )
        delay_edit.setToolTip(
            "Enter an interval such as 1.5 s or 2 min, or an expression "
            "that returns seconds, such as settling_time * 2."
        )

        def _apply(value: float | str) -> None:
            self.delay_expr = value if isinstance(value, str) else str(delay_edit.seconds)

        delay_edit.valueChanged.connect(_apply)
        layout.addRow("Delay expression:", delay_edit)
        hint = WrappingLabel(
            "<i>Expression is evaluated at runtime in the sequence "
            "engine namespace.  Result is the sleep duration in seconds.</i>",
            widget,
        )
        layout.addRow(hint)
        widget.setLayout(layout)
        return widget

    def to_json(self) -> dict[str, Any]:
        """Serialise the wait command configuration to a JSON-compatible dict.

        Returns:
            (dict[str, Any]):
                Base dict from
                :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.to_json`
                extended with ``"delay_expr"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.command.wait import WaitCommand
            >>> d = WaitCommand().to_json()
            >>> d["type"]
            'command'
            >>> "delay_expr" in d
            True
        """
        d = super().to_json()
        d["delay_expr"] = self.delay_expr
        return d

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        """Restore :attr:`delay_expr` from a serialised dict.

        Args:
            data (dict[str, Any]):
                Serialised dict as produced by :meth:`to_json`.
        """
        if "delay_expr" in data:
            self.delay_expr = data["delay_expr"]
