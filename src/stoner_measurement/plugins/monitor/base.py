"""MonitorPlugin — abstract base class for passive experimental-state recorders.

Monitor plugins poll hardware at regular intervals and record auxiliary
experimental quantities such as temperature, ambient pressure, elapsed time,
or lock-in phase.  They run independently from trace acquisition and are
managed by an internal :class:`~PyQt6.QtCore.QTimer`.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable
from functools import wraps
from threading import local

from qtpy.QtCore import QObject
from qtpy.QtWidgets import QWidget

from stoner_measurement.core.controller_polling import ControllerTimer
from stoner_measurement.core.plugin_outputs import (
    PluginOutputs,
    ScalarOutput,
)
from stoner_measurement.plugins.base_plugin import BasePlugin, _ABCQObjectMeta
from stoner_measurement.qt_compat import pyqtSignal


class _CallableReading(float):
    """Numeric reading that also accepts the previous no-argument syntax."""

    def __call__(self) -> float:
        return float(self)


def _reading_property(method: Callable[..., float]) -> property:
    """Expose a scalar getter as an attribute while preserving existing calls."""

    @wraps(method)
    def get_reading(self) -> float:
        return _CallableReading(method(self))

    return property(get_reading)


def _cached_monitor_read(method: Callable) -> Callable:
    """Cache and publish the outermost successful call to a monitor read hook."""

    @wraps(method)
    def read(self, *args, **kwargs):
        context = self._monitor_read_context
        depth = getattr(context, "depth", 0)
        context.depth = depth + 1
        try:
            reading = method(self, *args, **kwargs)
        finally:
            context.depth = depth
        if depth == 0:
            self._last_reading = dict(reading)
            self.data_available.emit(dict(reading))
        return reading

    read._monitor_cached_read = True
    return read


class MonitorPlugin(QObject, BasePlugin, metaclass=_ABCQObjectMeta):
    """Abstract base class for plugins that passively record experimental state.

    A :class:`MonitorPlugin` polls hardware at a configurable interval and
    emits :attr:`data_available` with the latest readings.  Subclasses must
    implement :attr:`name`, :attr:`quantity_names`, :attr:`units`, and
    :meth:`read`.

    The class provides:

    * **Synchronous read** — :meth:`read` returns the latest reading as a
      ``{quantity: value}`` dict.
    * **Autonomous polling** — :meth:`start_monitoring` starts an internal
      :class:`~PyQt6.QtCore.QTimer`; :meth:`stop_monitoring` stops it.
    * **Reading cache** — :attr:`last_reading` returns the most recent
      successful :meth:`read` result without re-querying the hardware.

    Attributes:
        data_available (pyqtSignal[dict]):
            Emitted after each successful :meth:`read` call with the reading
            dictionary as its argument.
        read_error (pyqtSignal[str]):
            Emitted with a descriptive message if :meth:`read` raises an
            exception during polling.
        _last_reading (dict[str, float]):
            Internal cache updated after each successful read; exposed
            read-only via the :attr:`last_reading` property.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        >>> from qtpy.QtWidgets import QApplication
        >>> _ = QApplication.instance() or QApplication([])
        >>> from stoner_measurement.plugins.monitor import MonitorPlugin
        >>> class _DummyMonitor(MonitorPlugin):
        ...     @property
        ...     def name(self): return "DummyMonitor"
        ...     @property
        ...     def quantity_names(self): return ["temperature"]
        ...     @property
        ...     def units(self): return {"temperature": "K"}
        ...     def read(self): return {"temperature": 300.0}
        >>> m = _DummyMonitor()
        >>> m.plugin_type
        'monitor'
        >>> m.monitor_interval
        1000
        >>> m.last_reading
        {}
        >>> m.read()
        {'temperature': 300.0}
    """

    data_available = pyqtSignal(dict)
    read_error = pyqtSignal(str)
    instance_name_changed = pyqtSignal(str, str)
    comment_changed = pyqtSignal(str, str)

    def __init_subclass__(cls, **kwargs) -> None:
        """Wrap existing read implementations with shared caching and publication."""
        super().__init_subclass__(**kwargs)
        method = getattr(cls, "read", None)
        if callable(method) and not getattr(method, "_monitor_cached_read", False):
            cls.read = _cached_monitor_read(method)

    def __init__(self, parent: QObject | None = None) -> None:
        """Initialise the Qt object hierarchy and the internal polling timer."""
        super().__init__(parent)
        self._timer = ControllerTimer(self)
        self._timer.timeout.connect(self._poll)
        self._last_reading: dict[str, float] = {}
        self._monitor_read_context = local()

    def _on_instance_name_changed(self, old_name: str, new_name: str) -> None:
        """Emit :attr:`instance_name_changed` when the instance name changes."""
        self.instance_name_changed.emit(old_name, new_name)

    def _on_comment_changed(self, old_comment: str, new_comment: str) -> None:
        """Emit :attr:`comment_changed` when the comment changes."""
        self.comment_changed.emit(old_comment, new_comment)

    def config_tabs(self, parent: QWidget | None = None) -> list[tuple[str, QWidget]]:
        """Return monitor configuration tabs with *General* first."""

        def _build_tabs() -> list[tuple[str, QWidget]]:
            tabs = [
                ("General", self._general_config_widget(parent=parent)),
                ("Settings", self.config_widget(parent=parent)),
            ]
            about_tab = self._make_about_tab()
            if about_tab is not None:
                tabs.append(about_tab)
            return tabs

        return self._get_cached_config_tabs(_build_tabs)

    @property
    def plugin_type(self) -> str:
        """Short tag identifying this plugin as a monitor.

        Returns:
            (str):
                Always ``"monitor"``.
        """
        return "monitor"

    @property
    @abstractmethod
    def quantity_names(self) -> list[str]:
        """Ordered list of quantity identifiers returned by :meth:`read`.

        Returns:
            (list[str]):
                Names matching the keys in the dict returned by :meth:`read`.
        """

    @property
    @abstractmethod
    def units(self) -> dict[str, str]:
        """Mapping of quantity name to physical unit string.

        Returns:
            (dict[str, str]):
                E.g. ``{"temperature": "K", "pressure": "Pa"}``.
        """

    @abstractmethod
    def read(self) -> dict[str, float]:
        """Perform a single synchronous hardware read and return the results.

        Subclasses implement acquisition only. The base class wraps overrides
        to cache a copy and emit ``data_available`` once after a successful
        outermost read. Direct, timer and generated calls share this behaviour.
        Failed reads propagate without replacing the last successful reading;
        the polling callback additionally emits ``read_error``.

        Returns:
            (dict[str, float]):
                Mapping of quantity name to measured value.

        Raises:
            Exception:
                Any hardware communication error; callers should handle
                exceptions appropriately.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.monitor import MonitorPlugin
            >>> class _ConstMonitor(MonitorPlugin):
            ...     @property
            ...     def name(self): return "Const"
            ...     @property
            ...     def quantity_names(self): return ["x"]
            ...     @property
            ...     def units(self): return {"x": "au"}
            ...     def read(self): return {"x": 42.0}
            >>> m = _ConstMonitor()
            >>> m.read()
            {'x': 42.0}
        """

    @property
    def monitor_interval(self) -> int:
        """Polling period in milliseconds used by :meth:`start_monitoring`.

        Returns:
            (int):
                Interval in milliseconds; default ``1000``.
        """
        return 1000

    def start_monitoring(self, interval_ms: int | None = None) -> None:
        """Start the internal polling timer.

        Calls :meth:`read` every *interval_ms* milliseconds (or every
        :attr:`monitor_interval` milliseconds if *interval_ms* is ``None``).
        Results are cached in :attr:`last_reading` and emitted via
        :attr:`data_available`.  Errors from :meth:`read` are emitted via
        :attr:`read_error` rather than propagated.

        Keyword Parameters:
            interval_ms (int | None):
                Override for the polling interval in milliseconds.  If
                ``None``, :attr:`monitor_interval` is used.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.monitor import MonitorPlugin
            >>> class _TM(MonitorPlugin):
            ...     @property
            ...     def name(self): return "TM"
            ...     @property
            ...     def quantity_names(self): return ["v"]
            ...     @property
            ...     def units(self): return {"v": "au"}
            ...     def read(self): return {"v": 1.0}
            >>> m = _TM()
            >>> m.start_monitoring(500)
            >>> m._timer.isActive()
            True
            >>> m.stop_monitoring()
        """
        ms = interval_ms if interval_ms is not None else self.monitor_interval
        self._timer.start(ms)

    def stop_monitoring(self) -> None:
        """Stop the internal polling timer.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.monitor import MonitorPlugin
            >>> class _TM(MonitorPlugin):
            ...     @property
            ...     def name(self): return "TM"
            ...     @property
            ...     def quantity_names(self): return ["v"]
            ...     @property
            ...     def units(self): return {"v": "au"}
            ...     def read(self): return {"v": 1.0}
            >>> m = _TM()
            >>> m.start_monitoring()
            >>> m.stop_monitoring()
            >>> m._timer.isActive()
            False
        """
        self._timer.stop()

    @property
    def last_reading(self) -> dict[str, float]:
        """Cached result of the most recent successful :meth:`read` call.

        Returns an empty dict if :meth:`read` has not been called yet (either
        directly or via the polling timer).

        Returns:
            (dict[str, float]):
                Copy of the most recently cached reading.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.monitor import MonitorPlugin
            >>> class _TM(MonitorPlugin):
            ...     @property
            ...     def name(self): return "TM"
            ...     @property
            ...     def quantity_names(self): return ["v"]
            ...     @property
            ...     def units(self): return {"v": "au"}
            ...     def read(self): return {"v": 7.0}
            >>> m = _TM()
            >>> m.last_reading
            {}
            >>> _ = m.read()
            >>> m.last_reading
            {'v': 7.0}
        """
        return dict(self._last_reading)

    def _poll(self) -> None:
        """Timer callback: call :meth:`read` and emit the appropriate signal."""
        try:
            self.read()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            self.read_error.emit(str(exc))

    def generate_action_code(
        self,
        indent: int,
        sub_steps: list,
        render_sub_step: Callable,
    ) -> list[str]:
        """Return action code lines that call :meth:`read` and retain the result.

        Args:
            indent (int):
                Number of four-space indentation levels for the emitted lines.
            sub_steps (list):
                Ignored for :class:`MonitorPlugin` (leaf node).
            render_sub_step (Callable):
                Ignored for :class:`MonitorPlugin`.

        Returns:
            (list[str]):
                Lines calling ``read()`` and assigning the reading dict to ``data``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.monitor import MonitorPlugin
            >>> class _M(MonitorPlugin):
            ...     @property
            ...     def name(self): return "M"
            ...     @property
            ...     def quantity_names(self): return ["v"]
            ...     @property
            ...     def units(self): return {"v": "au"}
            ...     def read(self): return {"v": 0.0}
            >>> m = _M()
            >>> lines = m.generate_action_code(1, [], lambda s, i: [])
            >>> "    data = m.read()" in lines
            True
        """
        prefix = "    " * indent
        var_name = self.instance_name
        return [
            f"{prefix}data = {var_name}.read()",
            "",
        ]

    def declared_outputs(self) -> PluginOutputs:
        """Declare monitor readings with their configured physical units."""
        var = self.instance_name
        return PluginOutputs(
            values={
                f"{var}:{quantity}": ScalarOutput(
                    f"{var}.last_reading[{quantity!r}]", self.units.get(quantity, "")
                )
                for quantity in self.quantity_names
            }
        )
