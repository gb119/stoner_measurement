"""Sequence engine — runs Python scripts in an isolated namespace with plugin instances.

The engine maintains a persistent background :class:`QThread` that processes
both REPL commands (from the console widget) and full Python scripts (from the
sequence editor).  Plugin instances registered with the
:class:`~stoner_measurement.core.plugin_manager.PluginManager` are injected
into the namespace automatically, so scripts can reference them directly by a
sanitised variable name derived from each plugin's ``name`` property.

Namespace access
----------------
The shared interpreter namespace is a plain Python ``dict`` that persists for
the lifetime of the engine.  It is the ``globals()`` environment in which all
scripts and REPL commands execute.

* **Scripts** read and write namespace variables in the normal Python way —
  any assignment (``x = 1``) or import creates a new key; subsequent scripts
  or REPL commands see the same variable.
* **Plugin lifecycle methods** (``connect``, ``configure``, ``measure``, etc.)
  can access the same namespace via
  :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.engine_namespace`.
  When a plugin is registered with the engine its
  :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.sequence_engine`
  attribute is set to the owning :class:`SequenceEngine` instance, which gives
  the plugin a direct reference to the live ``_namespace`` dict.  For example::

      class MyPlugin(TracePlugin):
          def connect(self) -> None:
              # Read a parameter set by an earlier script step
              sweep_start = self.engine_namespace.get("sweep_start", 0.0)
              self._instrument.set_start(sweep_start)

  The :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.namespace`
  property on :class:`SequenceEngine` (see below) returns a *snapshot copy*
  and is intended for external inspection (e.g. by the UI); plugin code should
  use ``engine_namespace`` instead so that mutations are immediately visible
  to running scripts.
"""

from __future__ import annotations

import builtins
import linecache
import logging
import queue
import re
import sys
import threading
import time
import traceback
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from io import TextIOBase
from subprocess import SubprocessError, run  # nosec B404
from typing import TYPE_CHECKING, Any, Literal, overload
from weakref import ref

import numpy as np
from qtpy.QtCore import QObject, QThread

from stoner_measurement.core.chart_trace import ChartTrace
from stoner_measurement.core.controller_providers import ControllerRegistry, ControllerUnavailable
from stoner_measurement.core.run_operations import (
    RunOperations,
    activate_run,
    finish_current_operations,
)
from stoner_measurement.core.sequence_view import SequenceView
from stoner_measurement.core.trace_data import TraceData
from stoner_measurement.core.validation import sequence_step_context
from stoner_measurement.qt_compat import pyqtSignal

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from stoner_measurement.core.sequence_metadata import SequenceStep
    from stoner_measurement.plugins.base_plugin import BasePlugin
    from stoner_measurement.plugins.state.base import StatePlugin


#: Root logger name for the entire stoner_measurement package.  The Qt log
#: handler is attached here so that every ``stoner_measurement.*`` child logger
#: (instruments, temperature/magnet engines, plugins, etc.) is visible in the
#: application log window.
ROOT_LOGGER_NAME = "stoner_measurement"

#: Logger name used for sequence-engine and plugin log messages.  Also used as
#: the name of the ``log`` object injected into the sequence namespace.
SEQUENCE_LOGGER_NAME = "stoner_measurement.sequence"

#: Regex that captures a standalone ``# __SM_{n}__`` line-map marker.
_SM_MARKER_LINE_RE = re.compile(r"^\s*#\s*__SM_(\d+)__\s*$")

#: Regex that captures the standalone marker ending generated action ownership.
_SM_MARKER_END_RE = re.compile(r"^\s*#\s*__SM_END__\s*$")
_DEFAULT_PLOT_READY_TIMEOUT_SECONDS = 5.0
_DEFAULT_PLOT_READY_POLL_SECONDS = 0.01
_SCRIPT_TRACEBACK_LOCK = threading.Lock()

#: Python interpreter internals that are always present in a namespace dict and
#: should not be overwritten when merging one namespace into another.
_INTERPRETER_INTERNALS = frozenset(
    {"__builtins__", "__name__", "__doc__", "__package__", "__spec__", "__loader__"}
)


@dataclass(frozen=True)
class ScriptFailure:
    """A script exception and its traceback, detached from live Python frames."""

    message: str
    traceback_text: str
    frames: tuple[traceback.FrameSummary, ...]
    step: str | None = None


def _format_syntax_error_message(
    exc: SyntaxError,
    *,
    customised: bool,
    line_map: dict[int, BasePlugin] | None = None,
) -> str:
    """Format a syntax error for custom or auto-generated sequence scripts."""
    detail = "".join(traceback.format_exception_only(type(exc), exc)).rstrip()
    if customised:
        return f"Syntax error in sequence script:\n{detail}"

    responsible_plugin = None
    if line_map and exc.lineno is not None:
        responsible_plugin = line_map.get(exc.lineno)

    if responsible_plugin is not None:
        return (
            f"Syntax error in sequence step: {responsible_plugin.instance_name}"
            f" ({responsible_plugin.name})\n{detail}"
        )
    return f"Syntax error in generated sequence script:\n{detail}"


class _QtLogEmitter(QObject):
    """Qt signal emitter owned by :class:`_QtLogHandler`."""

    record_emitted = pyqtSignal(logging.LogRecord)


class _QtLogHandler(logging.Handler):
    """A :class:`logging.Handler` that forwards log records via a Qt signal.

    Instances of this handler can be attached to a Python :class:`logging.Logger`
    so that log records are delivered to any Qt slot connected to
    :attr:`record_emitted`.  This is used to route all ``stoner_measurement``
    log messages to the :class:`~stoner_measurement.ui.log_viewer.LogViewerWindow`
    without blocking the originating thread.

    Args:
        parent (QObject | None):
            Optional Qt parent.

    Keyword Parameters:
        level (int):
            Minimum log level to handle.  Defaults to ``logging.DEBUG``.

    Examples:
        >>> from qtpy.QtWidgets import QApplication
        >>> _ = QApplication.instance() or QApplication([])
        >>> handler = _QtLogHandler()
        >>> handler.level == logging.DEBUG
        True
    """

    def __init__(self, parent: QObject | None = None, level: int = logging.DEBUG) -> None:
        logging.Handler.__init__(self, level)
        self._qt_closed = False
        self._parent_ref = None
        self._destroyed_callback = None
        self._emitter = _QtLogEmitter(parent)
        self.record_emitted = self._emitter.record_emitted
        if parent is not None:
            # Qt can emit destroyed while cyclic GC is clearing the engine's
            # Python graph. Do not retain or resurrect a partially cleared
            # handler through a strong-reference signal callback.
            handler_ref = ref(self)

            def detach_handler(*_args):
                handler = handler_ref()
                if handler is not None:
                    handler._detach_from_loggers()

            self._parent_ref = ref(parent)
            self._destroyed_callback = detach_handler
            parent.destroyed.connect(detach_handler)

    def _detach_from_loggers(self) -> None:
        """Remove this handler from any logger that still references it."""
        loggers = [logging.getLogger()]
        loggers.extend(
            logger
            for logger in logging.Logger.manager.loggerDict.values()
            if isinstance(logger, logging.Logger)
        )
        for logger in loggers:
            logger.removeHandler(self)
        self.close()

    def emit(self, record: logging.LogRecord) -> None:
        """Forward *record* to all connected Qt slots.

        Args:
            record (logging.LogRecord):
                The log record to forward.
        """
        try:
            self.record_emitted.emit(record)
        except RuntimeError:
            # The underlying C++ Qt object may have been deleted (e.g. during
            # application shutdown) before the Python logging atexit handler
            # runs.  Silently ignore in that case.
            pass
        except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            self.handleError(record)

    def flush(self) -> None:
        """Flush the handler; guard against RuntimeError if Qt object is already deleted."""
        try:
            super().flush()
        except RuntimeError:
            pass

    def close(self) -> None:
        """Close the handler once, including during late Qt/Python finalization."""
        if getattr(self, "_qt_closed", False):
            return
        # Explicit shutdown must remove the Python callback before Qt destroys
        # the parent during cyclic GC. A weak capture alone does not make a
        # queued/native callback safe once Python has begun clearing its graph.
        callback = getattr(self, "_destroyed_callback", None)
        parent_ref = getattr(self, "_parent_ref", None)
        self._destroyed_callback = None
        self._parent_ref = None
        parent = parent_ref() if parent_ref is not None else None
        if parent is not None and callback is not None:
            try:
                parent.destroyed.disconnect(callback)
            except (RuntimeError, TypeError):
                # The native parent may already be in its destruction path.
                pass
        # A QObject ``destroyed`` callback can run very late in interpreter
        # shutdown, after logging.Handler's instance state has been cleared.
        # There is nothing left for Handler.close() to unregister in that case.
        if not hasattr(self, "_name"):
            return
        self._qt_closed = True
        try:
            super().close()
        except RuntimeError:
            pass


class _SignalStream(TextIOBase):
    """A :class:`io.TextIOBase` that forwards :meth:`write` calls to a Qt signal.

    Used to redirect ``sys.stdout`` and ``sys.stderr`` in the worker thread so
    that output from running scripts and REPL commands appears in the console.

    Args:
        signal (pyqtSignal):
            Signal to emit each time text is written; must accept a single
            ``str`` argument.
    """

    def __init__(self, signal: pyqtSignal) -> None:
        super().__init__()
        self._signal = signal

    def write(self, s: str) -> int:
        """Emit *s* via the signal and return its length.

        Args:
            s (str):
                Text to emit.

        Returns:
            (int):
                Number of characters written (always ``len(s)``).
        """
        if s:
            self._signal.emit(s)
        return len(s)

    def flush(self) -> None:
        """No-op flush (required by :class:`io.IOBase` interface)."""


class _EngineThread(QThread):
    """Persistent worker thread that processes queued commands and scripts.

    The thread runs a blocking loop, reading items from an internal
    :class:`queue.Queue`.  Each item is a ``(kind, content)`` tuple where
    *kind* is one of ``"command"``, ``"script"``, or ``"quit"``.

    Signals
    -------
    output(str):
        Emitted for every chunk of text written to ``sys.stdout`` during
        execution.
    error_output(str):
        Emitted for every chunk of text written to ``sys.stderr`` or when
        an unhandled exception occurs.
    status_changed(str):
        Emitted when execution status changes, e.g. ``"Running"``,
        ``"Paused"``, ``"Stopped"``, ``"Idle"``, ``"Error"``.
    script_finished():
        Emitted when a script runs to completion without error.
    script_failed(ScriptFailure):
        Emitted after an uncaught exception ends a script.

    Args:
        namespace (dict):
            The shared Python namespace (``globals`` dict) used for all
            ``exec`` / ``eval`` calls.
        parent (QObject | None):
            Optional Qt parent.
    """

    output = pyqtSignal(str)
    error_output = pyqtSignal(str)
    status_changed = pyqtSignal(str)
    execution_progress = pyqtSignal(str)
    script_finished = pyqtSignal()
    script_failed = pyqtSignal(object)
    pause_available_changed = pyqtSignal(bool)

    def __init__(
        self,
        namespace: dict,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._namespace = namespace
        self._queue: queue.Queue = queue.Queue()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()  # starts un-paused (event set = running)
        self._running_script = False
        self._run_lock = threading.Lock()
        self._active_run: RunOperations | None = None
        self._closing = False
        self._completed: int = 0  # incremented after each command or script finishes

    def replace_namespace(self, ns: dict) -> None:
        """Replace the execution namespace with *ns*.

        The caller is responsible for ensuring that *ns* is pre-populated with
        any names that the engine requires (builtins, numpy helpers, plugins)
        and that no script is currently running.  The public
        :meth:`SequenceEngine.adopt_namespace` method enforces these
        preconditions; call that instead of this method directly.
        """
        self._namespace = ns

    # ------------------------------------------------------------------
    # Queue submission
    # ------------------------------------------------------------------

    def submit_command(self, source: str) -> None:
        """Queue a single REPL *source* line for execution.

        Args:
            source (str):
                A Python expression or statement to evaluate.
        """
        self._submit(("command", source))

    def submit_script(
        self,
        code_str: str,
        customised: bool = True,
        line_map: dict[int, BasePlugin] | None = None,
    ) -> None:
        """Queue a complete Python *code_str* script for execution.

        Args:
            code_str (str):
                A full Python script to compile and execute.

        Keyword Parameters:
            customised (bool):
                ``True`` when the user has manually edited the generated script,
                or when the script was loaded from a file rather than generated
                from the sequence tree.  Controls the exception-reporting
                strategy: customised scripts show a filtered traceback; auto-
                generated scripts report the responsible sequence-step plugin.
            line_map (dict[int, BasePlugin] | None):
                Mapping of 1-based line numbers in the script to the plugin
                instance whose generated code occupies that line.  Only
                meaningful (and used) when *customised* is ``False``.  Pass
                ``None`` to skip plugin attribution.
        """
        self._submit(("script", code_str, customised, line_map))

    def _submit(self, item: tuple) -> None:
        with self._run_lock:
            if self._closing:
                raise RuntimeError("The sequence engine is shutting down.")
            self._queue.put(item)

    # ------------------------------------------------------------------
    # Control
    # ------------------------------------------------------------------

    def request_stop(self) -> None:
        """Signal the currently executing script to stop."""
        with self._run_lock:
            self._stop_event.set()
            self._pause_event.set()
            run = self._active_run
        if run is not None:
            run.request_cancel()

    def request_shutdown(self) -> None:
        """Seal the queue before cancelling active work."""
        with self._run_lock:
            if self._closing:
                return
            self._closing = True
            self._queue.put(("quit", None))
        self.request_stop()

    @property
    def can_pause(self) -> bool:
        run = self._active_run
        return run is None or run.can_pause

    def _pause_availability_changed(self, allowed: bool) -> None:
        if not allowed and not self._pause_event.is_set():
            self.resume()
        self.pause_available_changed.emit(allowed)

    def pause(self) -> None:
        """Pause script execution at the next Python line boundary."""
        if self._running_script and self.can_pause:
            self._pause_event.clear()
            if self.can_pause:
                self.status_changed.emit("Paused")
            else:
                self._pause_event.set()

    def resume(self) -> None:
        """Resume a paused script."""
        self._pause_event.set()
        if self._running_script:
            self.status_changed.emit("Running")

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    def run(self) -> None:
        """Process items from the command queue until a *quit* sentinel arrives."""
        out_stream = _SignalStream(self.output)
        err_stream = _SignalStream(self.error_output)

        while True:
            try:
                item = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue

            kind = item[0]
            if kind == "quit":
                self._queue.task_done()
                break
            try:
                self._run_item(item, out_stream, err_stream)
            finally:
                self._completed += 1
                self._queue.task_done()

    def _run_item(self, item: tuple, out_stream: _SignalStream, err_stream: _SignalStream) -> None:
        with self._run_lock:
            if self._closing:
                return
            run = self._active_run = RunOperations(self._pause_availability_changed)
            self._stop_event.clear()
            self._pause_event.set()
        try:
            with activate_run(run):
                if item[0] == "command":
                    self._exec_command(item[1], out_stream, err_stream)
                else:
                    self._exec_script(
                        item[1], out_stream, err_stream, customised=item[2], line_map=item[3]
                    )
        finally:
            try:
                run.finish()
            except Exception:
                logger.exception("Controller cleanup failed in run %s", run.run_id)
                self.status_changed.emit("Error")
            with self._run_lock:
                self._active_run = None
            self.pause_available_changed.emit(True)

    # ------------------------------------------------------------------
    # Execution helpers
    # ------------------------------------------------------------------

    def _make_tracer(
        self,
        code_str: str,
        line_map: dict[int, BasePlugin] | None = None,
    ):
        """Return a ``sys.settrace``-compatible function for pause/stop support.

        The tracer is called by the Python interpreter at every line of code
        executed in the worker thread.  It checks the stop and pause events
        and raises :class:`KeyboardInterrupt` when a stop is requested or
        blocks via :meth:`threading.Event.wait` when paused.

        Returns:
            (callable):
                A trace function suitable for :func:`sys.settrace`.
        """
        stop_event = self._stop_event
        pause_event = self._pause_event
        source_lines = code_str.splitlines()

        def _tracer(frame, event, arg):  # noqa: ANN001, ANN202  # pylint: disable=unused-argument
            """Trace function called by CPython at every line/call/return boundary.

            Called by the Python interpreter for each ``"call"``, ``"line"``,
            ``"return"`` and ``"exception"`` event.  The ``frame`` argument is
            the current stack frame, ``event`` is the event type string, and
            ``arg`` is event-dependent (e.g. the return value for ``"return"``
            events).  Returning the tracer itself re-installs it for subsequent
            events; returning ``None`` would stop tracing.
            """
            if not pause_event.is_set():
                if stop_event.is_set():
                    raise KeyboardInterrupt("Sequence stopped by user")
                pause_event.wait()
            if stop_event.is_set():
                raise KeyboardInterrupt("Sequence stopped by user")
            if event == "line" and frame.f_code.co_filename == "<sequence>" and frame.f_lineno >= 1:
                line_number = frame.f_lineno
                source = (
                    source_lines[line_number - 1].strip()
                    if line_number <= len(source_lines)
                    else ""
                )
                owner = None if line_map is None else line_map.get(line_number)
                if owner is None:
                    detail = f"Running — line {line_number}"
                else:
                    label = owner.name
                    if owner.instance_name and owner.instance_name != label:
                        label = f"{label} ({owner.instance_name})"
                    detail = f"Running — {label} — line {line_number}"
                if source:
                    detail = f"{detail}: {source}"
                self.execution_progress.emit(detail)
            return _tracer

        return _tracer

    def _exec_script(  # pylint: disable=too-many-arguments
        self,
        code_str: str,
        out_stream: _SignalStream,
        err_stream: _SignalStream,
        *,
        customised: bool = True,
        line_map: dict[int, BasePlugin] | None = None,
    ) -> None:
        """Compile and execute *code_str* in the shared namespace.

        Args:
            code_str (str):
                Python source code to execute.
            out_stream (_SignalStream):
                Stream forwarding stdout to the output signal.
            err_stream (_SignalStream):
                Stream forwarding stderr to the error_output signal.

        Keyword Parameters:
            customised (bool):
                When ``True`` the script has been edited by the user (or loaded
                from a file), so exception tracebacks are filtered to frames
                within the script itself.  When ``False`` the script is auto-
                generated and *line_map* is used to identify the responsible
                sequence-step plugin.
            line_map (dict[int, BasePlugin] | None):
                Mapping of 1-based line numbers to the plugin instance whose
                code occupies that line.  Only consulted when *customised* is
                ``False``.
        """
        self._running_script = True
        self.status_changed.emit("Running")

        failure = None
        try:
            compiled = compile(code_str, "<sequence>", "exec")
            old_tracer = sys.gettrace()
            sys.settrace(self._make_tracer(code_str, line_map))
            try:
                with redirect_stdout(out_stream), redirect_stderr(err_stream):
                    exec(compiled, self._namespace)  # noqa: S102  # nosec B102  # pylint: disable=exec-used
            finally:
                sys.settrace(old_tracer)
                finish_current_operations()
            if self._stop_event.is_set():
                raise KeyboardInterrupt("Sequence stopped by user")
            self.parent().notify_namespace_updated()  # type: ignore[union-attr]
            self.status_changed.emit("Idle")
            self.script_finished.emit()
        except KeyboardInterrupt:
            self.parent().notify_namespace_updated()  # type: ignore[union-attr]
            self.status_changed.emit("Stopped")
        except BaseException as exc:  # pylint: disable=broad-exception-caught
            # A script can raise SystemExit. Keep the worker available for the next run.
            failure = self._report_script_failure(
                exc, code_str, customised=customised, line_map=line_map
            )
        finally:
            self.parent().notify_namespace_updated()  # type: ignore[union-attr]
            self._running_script = False

        if failure is not None:
            self.status_changed.emit("Error")
            self.script_failed.emit(failure)

    def _report_script_failure(
        self,
        exc: BaseException,
        code_str: str,
        *,
        customised: bool,
        line_map: dict[int, BasePlugin] | None = None,
    ) -> ScriptFailure:
        """Keep the console's error format and return the full diagnostic for the UI."""
        with _SCRIPT_TRACEBACK_LOCK:
            # All sequence scripts use the same virtual filename in the source cache.
            previous = linecache.cache.get("<sequence>")
            linecache.cache["<sequence>"] = (
                len(code_str), None, code_str.splitlines(keepends=True), "<sequence>"
            )
            try:
                diagnostic = traceback.TracebackException.from_exception(
                    exc, max_group_width=sys.maxsize, max_group_depth=sys.maxsize
                )
                full_traceback = "".join(diagnostic.format()).rstrip()
            finally:
                if previous is None:
                    linecache.cache.pop("<sequence>", None)
                else:
                    linecache.cache["<sequence>"] = previous

        message = "".join(diagnostic.format_exception_only()).rstrip()
        script_frames = [frame for frame in diagnostic.stack if frame.filename == "<sequence>"]
        plugin = line_map.get(script_frames[-1].lineno) if not customised and line_map and script_frames else None
        step = f"{plugin.instance_name} ({plugin.name})" if plugin is not None else None
        if isinstance(exc, SyntaxError):
            console_text = _format_syntax_error_message(exc, customised=customised, line_map=line_map)
            message = f"{type(exc).__name__}: {exc.msg}"
        elif step:
            console_text = f"Error in sequence step: {step}\n{message}"
        elif customised and script_frames:
            script_traceback = "".join(traceback.format_list(script_frames))
            console_text = f"Traceback (in sequence script):\n{script_traceback}{message}"
        else:
            console_text = full_traceback
        self.error_output.emit(console_text)
        return ScriptFailure(message, full_traceback, tuple(diagnostic.stack), step)

    def _exec_command(
        self,
        source: str,
        out_stream: _SignalStream,
        err_stream: _SignalStream,
    ) -> None:
        """Execute a single REPL *source* command.

        Tries ``eval`` first (for expressions whose value should be displayed),
        falls back to ``exec`` for statements.

        Args:
            source (str):
                Python expression or statement.
            out_stream (_SignalStream):
                Stream forwarding stdout to the output signal.
            err_stream (_SignalStream):
                Stream forwarding stderr to the error_output signal.
        """
        try:
            with redirect_stdout(out_stream), redirect_stderr(err_stream):
                try:
                    result = eval(source, self._namespace)  # noqa: S307  # nosec B307  # pylint: disable=eval-used
                    if result is not None:
                        out_stream.write(repr(result) + "\n")
                    self.parent().notify_namespace_updated()  # type: ignore[union-attr]
                except SyntaxError:
                    exec(source, self._namespace)  # noqa: S102  # nosec B102  # pylint: disable=exec-used
                    self.parent().notify_namespace_updated()  # type: ignore[union-attr]
        except KeyboardInterrupt:
            self.status_changed.emit("Stopped")
        except Exception:  # pylint: disable=broad-exception-caught
            self.error_output.emit(traceback.format_exc().rstrip())


def _to_var_name(name: str) -> str:
    """Convert a plugin *name* to a valid Python identifier.

    Converts to lowercase and replaces spaces and hyphens with underscores.

    Args:
        name (str):
            Plugin name (e.g. ``"My Plugin"``).

    Returns:
        (str):
            Sanitised identifier (e.g. ``"my_plugin"``).

    Examples:
        >>> _to_var_name("My Plugin")
        'my_plugin'
        >>> _to_var_name("Hall-Effect Sensor")
        'hall_effect_sensor'
    """
    return name.lower().replace(" ", "_").replace("-", "_")


class SequenceEngine(QObject):
    """Python interpreter for sequence execution and interactive REPL.

    The engine maintains a persistent :class:`~PyQt6.QtCore.QThread` that
    processes commands from an internal queue.  Plugin instances are injected
    into the interpreter namespace so that sequence scripts can reference them
    directly by a sanitised variable name.

    Two execution modes are supported:

    * **REPL mode** — single Python expressions or statements submitted via
      :meth:`execute_command`.  Results and errors are emitted as signals.
    * **Script mode** — a complete Python script submitted via
      :meth:`run_script`.  The script is compiled and executed with
      ``sys.settrace`` installed so that :meth:`pause` and :meth:`stop` work
      at Python line boundaries.

    All scripts and REPL commands share the same persistent namespace (a plain
    Python ``dict`` used as ``globals()``).  Variables assigned in one script
    are visible in all subsequent scripts and REPL commands.

    Plugin code can read and write the same namespace via
    :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.engine_namespace`
    — see the module-level documentation for details and an example.

    Signals
    -------
    output(str):
        Text written to ``sys.stdout`` during execution.
    error_output(str):
        Text written to ``sys.stderr`` or unhandled exception tracebacks.
    status_changed(str):
        Execution status: ``"Idle"``, ``"Running"``, ``"Paused"``,
        ``"Stopped"``, or ``"Error"``.
    traces_catalog_changed(dict):
        Snapshot of the rebuilt trace catalogue after sequence steps change.
    values_catalog_changed(dict):
        Snapshot of the rebuilt scalar-value catalogue after sequence steps
        change.
    namespace_updated():
        Emitted after a general mutation of the shared execution namespace.
    measurement_details_changed(str, str, str):
        Validated user, project and sample from an executed Details command.
    script_finished():
        Emitted when a script runs to completion without raising an exception.
    script_failed(ScriptFailure):
        Exception summary, full traceback and any step attribution for a failed
        script. Interactive console errors are reported through ``error_output``.

    Args:
        parent (QObject | None):
            Optional Qt parent.

    Examples:
        >>> from qtpy.QtWidgets import QApplication
        >>> _ = QApplication.instance() or QApplication([])
        >>> engine = SequenceEngine()
        >>> engine.is_running
        False
        >>> engine.shutdown()
    """

    output = pyqtSignal(str)
    error_output = pyqtSignal(str)
    status_changed = pyqtSignal(str)
    execution_progress = pyqtSignal(str)
    traces_catalog_changed = pyqtSignal(dict)
    values_catalog_changed = pyqtSignal(dict)
    namespace_updated = pyqtSignal()
    measurement_details_changed = pyqtSignal(str, str, str)
    script_finished = pyqtSignal()
    script_failed = pyqtSignal(object)
    pause_available_changed = pyqtSignal(bool)

    def __init__(
        self, parent: QObject | None = None, *, controller_registry: ControllerRegistry | None = None
    ) -> None:
        super().__init__(parent)
        self.controller_registry = controller_registry
        self._log_handler = _QtLogHandler(parent=self)
        root_logger = logging.getLogger(ROOT_LOGGER_NAME)
        self._prev_root_log_level = root_logger.level
        if root_logger.level == logging.NOTSET or root_logger.level > logging.DEBUG:
            root_logger.setLevel(logging.DEBUG)
        root_logger.addHandler(self._log_handler)

        self._namespace = self._make_namespace()
        self._sequence_view = SequenceView()
        self._chart_traces: dict[str, ChartTrace] = {}
        self._chart_trace_keys: dict[str, ChartTrace] = {}
        self._namespace["_chart_traces"] = self._chart_traces
        self._step_trace_catalog: dict[str, str] = {}
        self._step_trace_schemas: dict[str, TraceData] = {}
        self._namespace["wait_for_plot_ready"] = self.wait_for_plot_ready
        self._namespace["select_display_plugin"] = self.select_display_plugin
        self.preferred_display_plugin = "cartesian"
        self.plot_display_host: Any = None
        self._plugin_var_names: dict[str, str] = {}  # ep_name → var_name in namespace
        # Step-plugin instances provided by the application layer (e.g. from the
        # sequence editor). Base plugins registered via add_plugin are omitted.
        self._extra_catalog_plugins: list[BasePlugin] = []
        # Plugins collected from the most recently generated sequence (set by
        # generate_sequence_code; replaced on each call, not appended).  These are
        # the step plugins that were actually part of the last sequence build;
        # disabled or uncatalogued plugins are excluded.
        self._sequence_plugins: list[BasePlugin] = []

        # Reference to the main plot widget; set by the application after startup.
        # Used by PlotTraceCommand to deliver data directly without manual signal wiring.
        self._plot_widget: Any = None
        self._plot_client: Any = None

        self._thread = _EngineThread(namespace=self._namespace, parent=self)
        self._thread.output.connect(self.output)
        self._thread.error_output.connect(self.error_output)
        self._thread.status_changed.connect(self.status_changed)
        self._thread.execution_progress.connect(self.execution_progress)
        self._thread.script_finished.connect(self.script_finished)
        self._thread.pause_available_changed.connect(self.pause_available_changed)
        self._thread.script_failed.connect(self.script_failed)
        self._thread.start()

    # ------------------------------------------------------------------
    # Plot widget reference
    # ------------------------------------------------------------------

    @property
    def plot_client(self) -> Any:
        """Stable plotting endpoint, with legacy signal connections suspended."""
        return self._plot_client

    @plot_client.setter
    def plot_client(self, client: Any) -> None:
        """Rebind existing producers once when service routing changes."""
        if client is self._plot_client:
            return
        plugins = [plugin for plugin in self.all_plugins() if plugin.sequence_engine is self]
        for plugin in plugins:
            plugin.sequence_engine = None
        self._plot_client = client
        for plugin in plugins:
            plugin.sequence_engine = self

    def select_display_plugin(self, factory_id: str) -> None:
        """Select a sequence's required display before configuring its plugins.

        Available in the script namespace as ``select_display_plugin``. An
        already selected factory is a no-op. Otherwise the host dispatches
        replacement to the GUI thread and clears plotted state. Missing or
        broken displays raise rather than falling back.
        """
        if self.plot_display_host is None:
            raise RuntimeError("No plot display host is attached to the sequence engine.")
        if self.plot_display_host.factory_id == factory_id:
            self.preferred_display_plugin = factory_id
            return
        if not self.wait_for_plot_ready(timeout=None):
            raise RuntimeError("Sequence stopped before selecting its display.")
        stop_event = None if QThread.currentThread() == self.thread() else self._thread._stop_event
        self.plot_display_host.select_display(factory_id, stop_event=stop_event)
        self.preferred_display_plugin = factory_id

    @property
    def plot_widget(self) -> Any:
        """Reference to the main plot widget for displaying trace data.

        The application sets this attribute after startup so that
        :class:`~stoner_measurement.plugins.command.PlotTraceCommand` instances
        can wire their ``plot_trace`` signal to the widget without requiring
        the application to manually manage signal connections for every step
        plugin.

        Returns:
            (Any):
                The plot widget, or ``None`` if not yet set.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> engine.plot_widget is None
            True
            >>> engine.shutdown()
        """
        return self._plot_widget

    @plot_widget.setter
    def plot_widget(self, widget: Any) -> None:
        """Set the plot widget reference.

        Args:
            widget (Any):
                The plot widget to attach, or ``None`` to detach.
        """
        self._plot_widget = widget

    def wait_for_plot_ready(
        self,
        timeout: float | None = _DEFAULT_PLOT_READY_TIMEOUT_SECONDS,
        poll_interval: float = _DEFAULT_PLOT_READY_POLL_SECONDS,
    ) -> bool:
        """Block until the plot widget reports that it can accept more data.

        This helper is injected into the sequence namespace as
        ``wait_for_plot_ready`` and is intended for use inside generated
        state-control loops.

        Keyword Parameters:
            timeout (float | None):
                Maximum time to wait in seconds.  Values ``<= 0`` perform a
                single non-blocking readiness check.  ``None`` waits
                indefinitely until ready or interrupted by stop.
            poll_interval (float):
                Delay between readiness checks while waiting.

        Returns:
            (bool):
                ``True`` when the plot is ready (or no plot widget is attached);
                ``False`` if the timeout expires first.
        """
        plot_widget = self.plot_client or self._plot_widget
        if plot_widget is None:
            return True

        if not hasattr(plot_widget, "is_busy_for_data"):
            return True

        if self.plot_client is not None and self.plot_client.is_gui_thread():
            return not bool(plot_widget.is_busy_for_data())

        if timeout is not None and timeout <= 0:
            return not bool(plot_widget.is_busy_for_data())

        stop_event = getattr(self._thread, "_stop_event", None)
        pause_event = getattr(self._thread, "_pause_event", None)
        deadline = None if timeout is None else time.monotonic() + timeout
        sleep_for = max(float(poll_interval), 0.001)
        while bool(plot_widget.is_busy_for_data()):
            if stop_event is not None and stop_event.is_set():
                return False
            if pause_event is not None and not pause_event.is_set():
                pause_event.wait(timeout=sleep_for)
                continue
            if deadline is not None and time.monotonic() >= deadline:
                return False
            client = getattr(self, "plot_client", None)
            wait_until_idle = getattr(client, "wait_until_idle", time.sleep)
            remaining = (
                sleep_for
                if deadline is None
                else min(sleep_for, max(0.0, deadline - time.monotonic()))
            )
            if callable(wait_until_idle):
                wait_until_idle(remaining)
            else:
                time.sleep(remaining)
        return True

    def wait_for_plot_ticket(self, ticket, timeout: float = 10.0):
        """Await one request in a worker, honouring pause, stop and timeout.

        GUI producers use apply_now and only inspect an already completed ticket.
        A wait timeout leaves the request pending; stop cancels queued requests.
        """
        if self.plot_client is not None and self.plot_client.is_gui_thread():
            result = ticket.wait(0)
            if result is None:
                raise RuntimeError("GUI callers cannot wait for queued plot work.")
            return result
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self._thread._stop_event.is_set():
                if self.plot_client is not None:
                    self.plot_client.cancel(ticket, "Sequence stopped.")
                return None
            if not self._thread._pause_event.is_set():
                self._thread._pause_event.wait(timeout=0.01)
                continue
            result = ticket.wait(0)
            if result is not None:
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for plot request completion.")
            ticket.wait(min(0.01, remaining))

    # ------------------------------------------------------------------
    # Namespace management
    # ------------------------------------------------------------------

    def _make_namespace(self) -> dict[str, Any]:
        """Create a fresh Python namespace seeded with standard builtins and numpy.

        The namespace is pre-populated with all public numpy functions and
        constants so that sequence scripts and plugin :meth:`eval` calls can
        use numpy mathematical operations (e.g. ``sin``, ``sqrt``, ``linspace``)
        without an explicit ``import numpy`` statement.  ``numpy`` itself is
        also available under the name ``np``.

        A :class:`logging.Logger` instance is also seeded under the name
        ``log`` so that user scripts and plugins can emit log messages via
        ``log.debug(...)``, ``log.info(...)``, etc.

        Returns:
            (dict[str, Any]):
                Initial ``globals`` dict for the interpreter.
        """
        ns: dict[str, Any] = {
            "__builtins__": builtins,
            "__name__": "__sequence__",
            "np": np,
            "numpy": np,
        }
        # Inject all public numpy names so expressions like sin(x) work directly.
        for func_name in np.__all__:
            ns[func_name] = getattr(np, func_name)
        # Seed the logger *after* numpy names so it is not shadowed by numpy.log.
        ns["log"] = logging.getLogger(SEQUENCE_LOGGER_NAME)
        # Master catalogs — populated by _rebuild_data_catalogs() as plugins are registered.
        ns["_traces"] = {}
        ns["_trace_schemas"] = {}
        ns["_values"] = {}
        return ns

    def add_plugin(self, ep_name: str, plugin: BasePlugin) -> None:
        """Add *plugin* to the interpreter namespace.

        The variable name is taken from ``plugin.instance_name`` (a valid
        Python identifier, defaulting to a sanitised form of ``plugin.name``).
        If the entry-point name *ep_name* produces a different identifier it
        is also added as an alias.

        The plugin's
        :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.sequence_engine`
        attribute is set to this engine so that lifecycle methods
        (``connect``, ``configure``, ``measure``, etc.) can access the shared
        namespace via
        :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.engine_namespace`.

        Args:
            ep_name (str):
                Entry-point name used to register the plugin.
            plugin (BasePlugin):
                Plugin instance to expose in the namespace.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> engine = SequenceEngine()
            >>> plugin = DummyPlugin()
            >>> engine.add_plugin("dummy", plugin)
            >>> "dummy" in engine.namespace
            True
            >>> plugin.sequence_engine is engine
            True
            >>> engine.shutdown()
        """
        var_name = plugin.instance_name
        self._namespace[var_name] = plugin
        self._plugin_var_names[ep_name] = var_name
        ep_var = _to_var_name(ep_name)
        if ep_var != var_name:
            self._namespace[ep_var] = plugin
        plugin.sequence_engine = self
        self._rebuild_data_catalogs()

    def remove_plugin(self, ep_name: str) -> None:
        """Remove the plugin registered under *ep_name* from the namespace.

        The plugin's :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.sequence_engine`
        reference is also cleared so that the plugin no longer holds a reference
        to this engine.

        Args:
            ep_name (str):
                Entry-point name passed to :meth:`add_plugin`.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> engine = SequenceEngine()
            >>> engine.add_plugin("dummy", DummyPlugin())
            >>> engine.remove_plugin("dummy")
            >>> "dummy" in engine.namespace
            False
            >>> engine.shutdown()
        """
        var_name = self._plugin_var_names.pop(ep_name, None)
        plugin = self._namespace.pop(var_name, None) if var_name is not None else None
        ep_var = _to_var_name(ep_name)
        if plugin is None:
            plugin = self._namespace.pop(ep_var, None)
        else:
            self._namespace.pop(ep_var, None)
        if plugin is not None:
            plugin.sequence_engine = None
        self._rebuild_data_catalogs()

    def rename_plugin(self, ep_name: str, new_var_name: str) -> None:
        """Rename the namespace variable for the plugin registered under *ep_name*.

        Removes the old variable name and inserts the plugin under *new_var_name*.
        Does nothing if *ep_name* is not currently registered.

        Args:
            ep_name (str):
                Entry-point name passed to :meth:`add_plugin`.
            new_var_name (str):
                New Python identifier to use in the namespace.

        Raises:
            ValueError:
                If *new_var_name* is already used by a different plugin
                in the namespace.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> engine = SequenceEngine()
            >>> plugin = DummyPlugin()
            >>> engine.add_plugin("dummy", plugin)
            >>> engine.rename_plugin("dummy", "my_dummy")
            >>> "my_dummy" in engine.namespace
            True
            >>> "dummy" in engine.namespace
            False
            >>> engine.shutdown()
        """
        old_var = self._plugin_var_names.get(ep_name)
        if old_var is None:
            return
        # Guard against overwriting a variable belonging to a different plugin.
        if new_var_name != old_var and new_var_name in self._namespace:
            existing = self._namespace[new_var_name]
            current_plugin = self._namespace.get(old_var)
            if existing is not current_plugin:
                raise ValueError(
                    f"Cannot rename plugin {ep_name!r}: "
                    f"{new_var_name!r} is already in use in the namespace."
                )
        plugin = self._namespace.pop(old_var, None)
        if plugin is not None:
            self._namespace[new_var_name] = plugin
            self._plugin_var_names[ep_name] = new_var_name
        self._rebuild_data_catalogs()

    def _rebuild_data_catalogs(
        self,
        script=False,
        *,
        collect_plugins: Sequence[StatePlugin] = (),
        fallback_plugins: Sequence[BasePlugin] = (),
    ) -> None:
        """Rebuild the ``_traces`` and ``_values`` namespace entries from sequence-step plugins.

        Iterates over the sequence-step plugins registered via
        :meth:`update_step_plugin_catalog` and resolves their unified output
        declarations, adapting legacy publication hooks where necessary.
        Access expressions populate ``_traces`` and ``_values``. Configured
        schemas are materialised into ``_trace_schemas`` after scalar outputs
        are available, before catalogue-change signals are emitted.

        The trace catalogue also includes recorded controller charts. Base plugins
        registered via :meth:`add_plugin` (the plugin-manager singletons) are excluded.

        This method is called automatically by :meth:`add_plugin`,
        :meth:`remove_plugin`, :meth:`rename_plugin`, and
        :meth:`update_step_plugin_catalog` so that the catalogs always reflect
        the current sequence.

        Keyword Parameters:
            script (bool): Use an empty sequence-step catalogue in script mode.
            collect_plugins (Sequence[StatePlugin]): Reconcile these selections
                before materialising their configured trace schemas.
            fallback_plugins (Sequence[BasePlugin]): Steps supplied for code
                generation when there is no registered editor catalogue.
        """
        from stoner_measurement.core.plugin_outputs import resolve_outputs
        from stoner_measurement.core.value_catalog import ValueCatalogEntry
        from stoner_measurement.plugins.base_plugin import BasePlugin
        from stoner_measurement.plugins.state.base import StatePlugin

        traces: dict[str, str] = {}
        values: dict[str, ValueCatalogEntry] = {}
        declarations = []
        if not script:
            for plugin in self._extra_catalog_plugins or fallback_plugins:
                if isinstance(plugin, BasePlugin):
                    outputs = resolve_outputs(plugin)
                    declarations.append((plugin, outputs))
                    traces.update((key, item.expression) for key, item in outputs.traces.items())
                    values.update(
                        {
                            key: ValueCatalogEntry(item.expression, item.units)
                            for key, item in outputs.values.items()
                        }
                    )
        self._step_trace_catalog = traces
        trace_catalog, chart_schemas = self._combined_trace_catalog()
        self._namespace["_traces"] = trace_catalog
        self._namespace["_values"] = values
        for plugin in collect_plugins:
            plugin.refresh_collect_outputs(values)
        # State collection schemas depend on the completed scalar catalogue.
        schemas = {}
        if not script:
            for plugin, outputs in declarations:
                if isinstance(plugin, StatePlugin):
                    plugin.remember_collect_outputs(values)
                try:
                    schemas.update(
                        (key, schema)
                        for key, schema in outputs.configured_traces().items()
                        if key in traces
                    )
                except Exception:  # noqa: BLE001  # incomplete configuration must remain editable
                    logging.getLogger(__name__).warning(
                        "Cannot describe configured traces for %s",
                        plugin.instance_name,
                        exc_info=True,
                    )
        self._step_trace_schemas = schemas
        self._namespace["_trace_schemas"] = {**schemas, **chart_schemas}
        self.traces_catalog_changed.emit(dict(trace_catalog))
        self.values_catalog_changed.emit(dict(values))
        self.namespace_updated.emit()

    def register_chart_trace(self, name: str, owner: object) -> ChartTrace:
        """Reserve a chart trace name or resume a trace owned by the same chart."""
        name = name.strip()
        if not name:
            raise ValueError("Enter a trace name to start recording.")
        existing = self._chart_traces.get(name)
        if existing is not None and existing.owner is owner:
            return existing
        occupied = set(self.traces_catalog) | self._chart_traces.keys()
        if name.casefold() in {key.casefold() for key in occupied}:
            raise ValueError(f"A trace named {name!r} already exists. Choose another name.")
        trace = ChartTrace(owner)
        self._chart_traces[name] = trace
        self._publish_chart_traces()
        return trace

    def append_chart_sample(
        self, trace: ChartTrace, timestamp: float, samples: dict[tuple[str, str], float]
    ) -> None:
        """Append one chart row and notify trace and namespace consumers."""
        if not samples:
            return
        if trace.append(timestamp, samples):
            self._publish_chart_traces()
        else:
            self.notify_namespace_updated()

    def chart_trace(self, key: str) -> ChartTrace | None:
        """Return the recorded chart behind a published catalogue key."""
        return self._chart_trace_keys.get(key)

    def _publish_chart_traces(self) -> None:
        traces, chart_schemas = self._combined_trace_catalog()
        self._namespace["_traces"] = traces
        self._namespace["_trace_schemas"] = {**self._step_trace_schemas, **chart_schemas}
        self.traces_catalog_changed.emit(dict(traces))
        self.notify_namespace_updated()

    def _combined_trace_catalog(self) -> tuple[dict[str, str], dict[str, TraceData]]:
        traces = dict(self._step_trace_catalog)
        schemas = {}
        charts = {}
        step_names = {name.casefold() for name in traces}
        reserved = step_names | {name.casefold() for name in self._chart_traces}
        for name, chart in self._chart_traces.items():
            key = name
            if name.casefold() in step_names:
                # A sequence opened after recording began keeps its configured output keys.
                key = f"{name} (chart)"
                suffix = 1
                while key.casefold() in reserved:
                    suffix += 1
                    key = f"{name} (chart {suffix})"
                reserved.add(key.casefold())
            traces[key] = f"_chart_traces[{name!r}]"
            schemas[key] = chart.schema()
            charts[key] = chart
        self._chart_trace_keys = charts
        return traces, schemas

    def update_sequence_tree(self, steps: list[SequenceStep]) -> None:
        """Publish the editor's step structure and refresh the plugin catalogues.

        The application supplies the tree from the GUI thread. The script
        namespace receives a copy of its structure with the same plugin
        instances, so edits to their parameters remain visible during a run.
        """
        from stoner_measurement.plugins.base_plugin import BasePlugin

        plugins: list[BasePlugin] = []

        def collect(items: list[SequenceStep]) -> None:
            for step in items:
                if isinstance(step, tuple):
                    plugin, children = step
                    collect(children)
                else:
                    plugin = step
                if isinstance(plugin, BasePlugin):
                    if plugin.sequence_engine is None:
                        plugin.sequence_engine = self
                    plugins.append(plugin)

        collect(steps)
        self._sequence_view.set_steps(steps)
        self._namespace["sequence"] = self._sequence_view
        self.update_step_plugin_catalog(plugins)

    def update_step_plugin_catalog(self, plugins: list[BasePlugin]) -> None:
        """Update the engine's step-plugin catalog and rebuild ``_traces``/``_values``.

        Called by the application layer whenever the sequence-step list changes.
        Stores *plugins* as the sole source for the trace and value catalogs,
        then triggers :meth:`_rebuild_data_catalogs` so that the live namespace
        reflects the current sequence immediately.

        Args:
            plugins (list[BasePlugin]):
                Flat list of
                :class:`~stoner_measurement.plugins.base_plugin.BasePlugin` instances
                collected from the current sequence tree.  Any element that is not
                a ``BasePlugin`` instance is silently ignored, so mixed lists are
                safe to pass.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> engine = SequenceEngine()
            >>> step = DummyPlugin()
            >>> engine.update_step_plugin_catalog([step])
            >>> "dummy:Dummy" in engine.traces_catalog
            True
            >>> engine.shutdown()
        """
        from stoner_measurement.plugins.base_plugin import BasePlugin

        previous = self._extra_catalog_plugins
        self._extra_catalog_plugins = [p for p in plugins if isinstance(p, BasePlugin)]
        self.rebuild_delayed_configuration(previous)
        self._rebuild_data_catalogs()

    def rebuild_delayed_configuration(self, previous_plugins=()) -> None:
        """Refresh derived setup flags and Reconfigure bindings for this sequence."""
        from stoner_measurement.plugins.command.reconfigure import rebuild_delayed_configuration

        sequence = self._namespace.get("sequence")
        steps = (
            sequence.steps
            if sequence is not None and hasattr(sequence, "steps")
            else self.step_plugins()
        )
        rebuild_delayed_configuration(steps, previous_plugins, self.rebuild_delayed_configuration)

    def refresh_data_catalogs(self) -> None:
        """Rebuild trace/value catalogues after a plugin changes reported outputs.

        Sequence-tree changes call :meth:`update_step_plugin_catalog`. Plugins
        whose configuration changes the result of ``reported_traces()`` or
        ``reported_values()``, or their ``configured_trace_data()`` schemas,
        can call this lighter public boundary instead.
        """
        self._rebuild_data_catalogs()

    def refresh_collection_outputs(self, plugin: StatePlugin) -> None:
        """Refresh one state's collection settings and configured trace schema."""
        if self._extra_catalog_plugins:
            self._rebuild_data_catalogs(collect_plugins=(plugin,))
        else:
            plugin.refresh_collect_outputs(self._namespace["_values"])

    def rename_trace_output(
        self,
        old_key: str,
        new_key: str,
        old_expression: str,
        new_expression: str,
    ) -> None:
        """Remap downstream references and rebuild catalogues after an output rename."""
        for plugin in self.all_plugins():
            plugin.remap_trace_reference(old_key, new_key, old_expression, new_expression)
        self._rebuild_data_catalogs()

    def all_plugins(self) -> list[BasePlugin]:
        """Return all plugin instances known to this engine.

        Combines the base plugins registered via :meth:`add_plugin` with the
        step plugins registered via :meth:`update_step_plugin_catalog`.
        Each plugin instance appears at most once (identity-based deduplication).

        This is intended for use by consumers that need the full set of plugin
        instances regardless of their role (e.g. for capturing configuration
        snapshots in file metadata).  The ``_traces`` / ``_values`` catalogs are
        built from step plugins only; see :meth:`update_step_plugin_catalog`.

        Returns:
            (list[BasePlugin]):
                Ordered list of
                :class:`~stoner_measurement.plugins.base_plugin.BasePlugin`
                instances — base plugins first, then step plugins.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> engine = SequenceEngine()
            >>> base = DummyPlugin()
            >>> step = DummyPlugin()
            >>> engine.add_plugin("dummy", base)
            >>> engine.update_step_plugin_catalog([step])
            >>> plugins = engine.all_plugins()
            >>> base in plugins
            True
            >>> step in plugins
            True
            >>> engine.shutdown()
        """
        from stoner_measurement.plugins.base_plugin import BasePlugin

        result: list[BasePlugin] = []
        seen: set[int] = set()
        for var_name in self._plugin_var_names.values():
            plugin = self._namespace.get(var_name)
            if isinstance(plugin, BasePlugin) and id(plugin) not in seen:
                result.append(plugin)
                seen.add(id(plugin))
        for plugin in self._extra_catalog_plugins:
            if id(plugin) not in seen:
                result.append(plugin)
                seen.add(id(plugin))
        return result

    def step_plugins(self) -> list[BasePlugin]:
        """Return the plugin instances currently present in the sequence tree.

        Unlike :meth:`all_plugins`, this excludes plugin-manager/base instances
        registered via :meth:`add_plugin`. The returned list follows sequence
        order and is a shallow copy, so callers cannot mutate the engine's
        catalogue directly.
        """
        return list(self._extra_catalog_plugins)

    def sequence_plugins(self) -> list[BasePlugin]:
        """Return the plugin instances that are actually part of the current sequence.

        Unlike :meth:`all_plugins`, which returns every plugin registered with
        the engine (including step-catalog plugins that are not in the current
        sequence), this method returns only:

        * The **base plugins** registered via :meth:`add_plugin` (always present
          in the measurement environment).
        * The **step plugins** that were collected when
          :meth:`generate_sequence_code` was last called — i.e. the enabled
          plugins actually instantiated in the most recently built sequence.

        For each plugin in the above sets, any plugins returned by
        :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.member_plugins`
        are also included recursively.  This handles plugins that own other
        plugin instances internally (e.g. a combined plugin wrapping a trace
        plugin and a monitor plugin).

        Each plugin instance appears at most once (identity-based
        deduplication).

        If :meth:`generate_sequence_code` has not yet been called (e.g. before
        the first sequence run), only the base plugins are returned.

        Returns:
            (list[BasePlugin]):
                Ordered list of plugin instances that are part of the current
                sequence: each base plugin is expanded recursively in depth-first
                order (member plugins immediately follow their parent), then each
                in-sequence step plugin is expanded the same way.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> engine = SequenceEngine()
            >>> base = DummyPlugin()
            >>> step = DummyPlugin()
            >>> other = DummyPlugin()
            >>> engine.add_plugin("base", base)
            >>> engine.update_step_plugin_catalog([step, other])
            >>> # Before generate_sequence_code: only base plugins returned
            >>> plugins = engine.sequence_plugins()
            >>> base in plugins
            True
            >>> step in plugins
            False
            >>> # After generate_sequence_code with only 'step' in the tree:
            >>> _ = engine.generate_sequence_code([step], {"step": step})
            >>> plugins = engine.sequence_plugins()
            >>> base in plugins
            True
            >>> step in plugins
            True
            >>> other in plugins
            False
            >>> engine.shutdown()
        """

        from stoner_measurement.plugins.base_plugin import BasePlugin  # noqa: PLC0415

        def _expand(plugin: BasePlugin, result: list[BasePlugin], seen: set[int]) -> None:
            if id(plugin) in seen:
                return
            result.append(plugin)
            seen.add(id(plugin))
            for child in plugin.member_plugins():
                _expand(child, result, seen)

        result: list[BasePlugin] = []
        seen: set[int] = set()
        for var_name in self._plugin_var_names.values():
            plugin = self._namespace.get(var_name)
            if isinstance(plugin, BasePlugin):
                _expand(plugin, result, seen)
        for plugin in self._sequence_plugins:
            _expand(plugin, result, seen)
        return result

    @property
    def traces_catalog(self) -> dict[str, str]:
        """Return the catalogue of sequence outputs and recorded chart traces.

        Each name maps to a Python expression that resolves a ``TraceData``
        object. The live catalogue is accessible in sequence scripts as
        ``_traces``.

        Returns:
            (dict[str, str]):
                Snapshot copy of the traces catalog.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> chart = engine.register_chart_trace("Temperature chart", object())
            >>> engine.evaluate_expression(engine.traces_catalog["Temperature chart"]) is chart
            True
            >>> engine.shutdown()
        """
        return dict(self._namespace.get("_traces", {}))

    @property
    def values_catalog(self) -> dict[str, str]:
        """Master catalog of all scalar data values produced by registered plugins.

        Returns a snapshot of the ``_values`` dict in the engine namespace.
        Each entry maps a human-readable name (``"{instance_name}:{value_name}"``)
        to a string-compatible Python expression carrying optional physical-unit
        metadata.  The expression retrieves the corresponding scalar value from
        the namespace.

        The catalog is rebuilt automatically whenever a plugin is added,
        removed, or renamed.  It is also available directly inside sequence
        scripts and plugin :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.eval`
        calls as the variable ``_values``.

        Returns:
            (dict[str, str]):
                Snapshot copy of the values catalog.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_control import StateControlPlugin
            >>> from stoner_measurement.plugins.state_control import CounterPlugin
            >>> engine = SequenceEngine()
            >>> engine.add_plugin("counter", CounterPlugin())
            >>> cat = engine.values_catalog
            >>> any("counter" in k for k in cat)
            True
            >>> engine.shutdown()
        """
        return dict(self._namespace.get("_values", {}))

    def evaluate_expression(self, expression: str) -> Any:
        """Evaluate *expression* against the live engine namespace.

        Args:
            expression (str):
                Python expression to evaluate.

        Returns:
            (Any):
                Result of evaluating *expression* in the shared namespace.

        Raises:
            Exception:
                Propagates any exception raised while evaluating the
                expression.
        """
        return eval(expression, self._namespace)  # noqa: S307  # nosec B307  # pylint: disable=eval-used

    def notify_namespace_updated(self) -> None:
        """Emit a notification that values in the live namespace may have changed."""
        self.namespace_updated.emit()

    def refresh_value_catalog(self) -> None:
        """Rebuild and emit the current trace and value catalogues.

        This public helper allows UI components to request a catalogue refresh
        after sequence-editor or plugin-instance changes without depending on
        a private engine implementation detail.
        """
        self._rebuild_data_catalogs()

    def namespace_snapshot(self) -> dict[str, Any]:
        """Return a shallow snapshot of the live engine namespace.

        Returns:
            (dict[str, Any]):
                Copy of the current namespace dictionary.
        """
        return dict(self._namespace)

    @property
    def namespace(self) -> dict:
        """Read-only snapshot of the current interpreter namespace.

        Returns a *copy* of the interpreter ``globals`` dict so that callers
        cannot accidentally mutate the live namespace.  This property is
        intended for external inspection (e.g. the UI displaying available
        variables) and for testing.

        .. note::
            Plugin lifecycle methods should **not** use this property to read
            back values from the namespace, because the copy they receive would
            immediately become stale.  Use
            :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.engine_namespace`
            instead, which returns the *live* dict directly.

        Returns:
            (dict):
                A shallow copy of the interpreter globals.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> isinstance(engine.namespace, dict)
            True
            >>> engine.shutdown()
        """
        return dict(self._namespace)

    def adopt_namespace(self, ns: dict) -> None:
        """Merge the current interpreter namespace into *ns* and use *ns* as the live namespace.

        The engine's existing namespace contents (numpy helpers, plugins,
        catalogues, and any previously script-defined names) are merged into
        *ns* so that all of them remain accessible.  Python interpreter
        internals (``__builtins__``, ``__name__``, ``__doc__``, etc.) already
        present in *ns* are preserved so that *ns* retains the identity of its
        original environment.

        After this call the engine and its worker thread execute scripts and
        commands directly against *ns*, so any variable created or mutated
        during execution — regardless of whether the script completes
        successfully, raises an exception, or is stopped — is immediately
        visible through *ns* without a separate synchronisation step.

        This is intended for use when the console widget shares an in-process
        IPython kernel with the engine.  Passing ``kernel.shell.user_ns`` makes
        the kernel's namespace the single live dictionary for both the engine
        and the IPython REPL, eliminating the need for post-execution syncing.

        Args:
            ns (dict):
                External namespace dict to adopt.  Typically
                ``kernel_manager.kernel.shell.user_ns`` from an in-process
                IPython kernel.

        Raises:
            TypeError:
                If *ns* is not a :class:`dict`.
            RuntimeError:
                If a script is currently running.  Callers must ensure the
                engine is idle before adopting a new namespace.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> shared = {}
            >>> engine.adopt_namespace(shared)
            >>> "np" in shared
            True
            >>> engine.shutdown()
        """
        if not isinstance(ns, dict):
            raise TypeError(f"ns must be a dict, got {type(ns).__name__!r}")
        if self.is_running:
            raise RuntimeError("Cannot adopt a new namespace while a script is running")
        for key, value in self._namespace.items():
            if key not in _INTERPRETER_INTERNALS:
                ns[key] = value
        self._namespace = ns
        self._thread.replace_namespace(ns)

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    def require_controller[T](self, instance_id: str, service_type: type[T]) -> T:
        """Borrow a configured controller from the application's registry."""
        if self.controller_registry is None:
            raise ControllerUnavailable("This sequence engine has no controller registry.")
        return self.controller_registry.require(instance_id, service_type)

    def run_script(
        self,
        code_str: str,
        customised: bool = True,
        line_map: dict[int, BasePlugin] | None = None,
    ) -> None:
        """Submit *code_str* for execution in the background thread.

        If a script is already running it is allowed to complete (or be stopped
        via :meth:`stop`) before the new script is executed.  To cancel the
        current script call :meth:`stop` before submitting a new one.

        Args:
            code_str (str):
                Python source code to execute.

        Keyword Parameters:
            customised (bool):
                When ``True`` (the default) the script has been user-edited or
                loaded from a file, and exceptions will be reported as a
                traceback filtered to the script's own frames.  When ``False``
                the script is the auto-generated version and exceptions are
                attributed to the responsible sequence-step plugin via
                *line_map*.
            line_map (dict[int, BasePlugin] | None):
                Mapping of 1-based line numbers to the plugin instance
                responsible for that line.  Obtained from
                :meth:`generate_sequence_code` with ``return_line_map=True``.
                Only consulted when *customised* is ``False``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> engine.run_script("x = 1 + 1")
            >>> engine.shutdown()
        """
        self._thread.submit_script(code_str, customised=customised, line_map=line_map)

    def validate_script_syntax(
        self,
        code_str: str,
        *,
        customised: bool = True,
        line_map: dict[int, BasePlugin] | None = None,
    ) -> str | None:
        """Compile *code_str* synchronously and emit a formatted syntax error on failure.

        Args:
            code_str (str):
                Python source code to validate.

        Keyword Parameters:
            customised (bool):
                Whether the script has been user-edited. Auto-generated scripts
                use *line_map* to attribute syntax errors to sequence steps.
            line_map (dict[int, BasePlugin] | None):
                Optional generated-code line map from
                :meth:`generate_sequence_code`.

        Returns:
            (str | None):
                ``None`` when the script is syntactically valid, otherwise the
                user-facing error message that was emitted via
                :attr:`error_output`.
        """
        try:
            compile(code_str, "<sequence>", "exec")
        except SyntaxError as exc:
            message = _format_syntax_error_message(exc, customised=customised, line_map=line_map)
            self.error_output.emit(message)
            return message
        return None

    def execute_command(self, source: str) -> None:
        """Submit a single REPL *source* line for execution.

        The command is placed on the internal queue and processed in order
        after any currently pending scripts or commands.

        Args:
            source (str):
                Python expression or statement.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> engine.execute_command("1 + 1")
            >>> engine.shutdown()
        """
        self._thread.submit_command(source)

    # ------------------------------------------------------------------
    # Control
    # ------------------------------------------------------------------

    def pause(self) -> None:
        """Pause script execution at the next line boundary.

        Has no effect if no script is currently running.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> engine.pause()  # no-op when idle
            >>> engine.shutdown()
        """
        self._thread.pause()

    def resume(self) -> None:
        """Resume a paused script.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> engine.resume()  # no-op when not paused
            >>> engine.shutdown()
        """
        self._thread.resume()

    def stop(self) -> None:
        """Request the currently running script to stop.

        The stop is honoured at the next Python line boundary (via
        ``sys.settrace``).  Has no effect if no script is running.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> engine.stop()  # no-op when idle
            >>> engine.shutdown()
        """
        self._thread.request_stop()
        if self.plot_client is not None:
            self.plot_client.cancel_pending("Sequence stopped.")

    def shutdown(self) -> None:
        """Cleanly stop the background thread and wait for it to finish.

        Should be called when the application closes.  Sends a quit sentinel
        to the queue, then waits up to 2 seconds for the thread to exit.
        If it does not exit within the timeout, the thread is forcibly
        terminated.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> engine.shutdown()
        """
        self._thread.request_shutdown()
        if self.plot_client is not None:
            self.plot_client.cancel_pending("Sequence engine shut down.")
        self._thread.wait(5500)
        if self._thread.isRunning():
            logger.error("Sequence worker did not exit after controller cancellation and queue shutdown.")
            self._thread.terminate()
            self._thread.wait(500)
        root_logger = logging.getLogger(ROOT_LOGGER_NAME)
        root_logger.removeHandler(self._log_handler)
        root_logger.setLevel(self._prev_root_log_level)
        self._log_handler.close()

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    @property
    def log_handler(self) -> _QtLogHandler:
        """Qt log handler that forwards all ``stoner_measurement`` log records as a signal.

        The handler is attached to the ``stoner_measurement`` root logger so
        that every child logger in the package — including temperature/magnet
        controller engines, instrument drivers and sequence plugins — is
        captured.

        Connect :attr:`_QtLogHandler.record_emitted` to a slot that accepts a
        :class:`logging.LogRecord` in order to receive these messages.

        Returns:
            (_QtLogHandler):
                The handler attached to the ``stoner_measurement`` root logger.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> engine = SequenceEngine()
            >>> engine.log_handler is not None
            True
            >>> engine.shutdown()
        """
        return self._log_handler

    @property
    def is_plot_idle(self) -> bool:
        """True only when no queued or executing script/console command exists."""
        with self._thread._queue.mutex:
            return self._thread._queue.unfinished_tasks == 0

    @property
    def is_running(self) -> bool:
        """``True`` while a script is executing.

        Returns:
            (bool):
                ``True`` if the worker thread is currently executing a script.
        """
        return self._thread._running_script

    @property
    def is_paused(self) -> bool:
        """``True`` while execution is paused.

        Returns:
            (bool):
                ``True`` if the pause event is cleared (i.e., execution is
                suspended).
        """
        return not self._thread._pause_event.is_set()

    @property
    def can_pause(self) -> bool:
        """Return whether the active hardware operations permit Pause."""
        return self._thread.can_pause

    # ------------------------------------------------------------------
    # Code generation
    # ------------------------------------------------------------------

    # Keep overload bodies on separate lines for pycodestyle E704.
    # fmt: off
    @overload
    def generate_sequence_code(
        self,
        steps: list,
        plugins: dict[str, BasePlugin],
        *,
        return_line_map: Literal[False] = ...,
    ) -> str:
        ...

    @overload
    def generate_sequence_code(
        self,
        steps: list,
        plugins: dict[str, BasePlugin],
        *,
        return_line_map: Literal[True],
    ) -> tuple[str, dict[int, BasePlugin]]:
        ...

    # fmt: on
    def generate_sequence_code(
        self,
        steps: list,
        plugins: dict[str, BasePlugin],
        *,
        return_line_map: bool = False,
    ) -> str | tuple[str, dict[int, BasePlugin]]:
        """Generate executable Python code from the sequence tree.

        Produces a four-phase script from *steps*:

        0. **Instantiate** — for each unique plugin a conditional block is
           emitted that recreates the plugin from its current configuration
           (using :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.generate_instantiation_code`)
           **only** when the variable is not already present in ``globals()``.
           This makes the generated script self-contained: when it is saved to
           a file and later executed outside the app the plugins will be
           reconstructed from the configuration that was in force at generation
           time, while running the script directly in the app (where the plugins
           are already in the namespace) leaves the live engine instances
           untouched.
        1. **Connect/initialise** — ``connect()`` is called for every unique
           plugin instance found in the tree, in depth-first order.
        2. **Configure** — ``configure()`` is called for every unique plugin
           instance in the same order.
        3. **Action** — the measurement body, wrapped in a single
           ``try/finally`` block.  Each plugin's action is generated by
           calling :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.generate_action_code`
           on the plugin instance, allowing each plugin type to define its own
           code-generation behaviour.

           The ``finally`` block calls ``disconnect()`` on every plugin in
           reverse order so that resources are always released.

        Args:
            steps (list):
                Nested sequence step list from
                :attr:`~stoner_measurement.ui.dock_panel.DockPanel.sequence_steps`.
                Each element is either a plugin instance, a plain entry-point
                name string (legacy), or a ``(plugin_or_ep_name, [sub-steps…])``
                tuple.
            plugins (dict[str, BasePlugin]):
                Mapping of entry-point name → plugin instance used to resolve
                legacy string step entries.

        Keyword Parameters:
            return_line_map (bool):
                When ``True`` the method returns a ``(code, line_map)`` tuple
                instead of just the code string.  *line_map* maps 1-based line
                numbers in the returned script to the plugin instance whose
                generated action code occupies that line.  Only action lines
                (inside the ``try:`` block) are mapped; infrastructure lines
                (instantiate/connect/configure/disconnect) are not included.

        Returns:
            (str):
                Executable Python script representing the sequence tree
                (when *return_line_map* is ``False``).
            (tuple[str, dict[int, BasePlugin]]):
                ``(code, line_map)`` pair when *return_line_map* is ``True``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> engine = SequenceEngine()
            >>> plugin = DummyPlugin()
            >>> engine.add_plugin("dummy", plugin)
            >>> code = engine.generate_sequence_code(["dummy"], {"dummy": plugin})
            >>> "connect" in code and "configure" in code
            True
            >>> "measure" in code
            True
            >>> "disconnect" in code
            True
            >>> "_BasePlugin.from_json" in code
            True
            >>> code2, lmap = engine.generate_sequence_code(
            ...     ["dummy"], {"dummy": plugin}, return_line_map=True
            ... )
            >>> code2 == code
            True
            >>> any(v is plugin for v in lmap.values())
            True
            >>> engine.shutdown()
        """
        header = [
            "# Sequence script — auto-generated from sequence tree.",
            "# Edit as needed, then click Run.",
            "",
            f"select_display_plugin({self.preferred_display_plugin!r})",
            "",
        ]

        if not steps:
            from stoner_measurement.plugins.command.reconfigure import rebuild_delayed_configuration

            rebuild_delayed_configuration([], self._sequence_plugins)
            self._sequence_plugins = []
            code = "\n".join(header) + "# No sequence steps defined yet.\n"
            return (code, {}) if return_line_map else code

        ordered_plugins = self._collect_plugins_from_steps(steps, plugins)
        all_step_plugins = self._prepare_generation_steps(steps, plugins, ordered_plugins)

        if not ordered_plugins:
            code = "\n".join(header) + "# No sequence steps defined yet.\n"
            return (code, {}) if return_line_map else code

        from stoner_measurement.plugins.state.base import StatePlugin

        collect_plugins = [plugin for plugin in ordered_plugins if isinstance(plugin, StatePlugin)]
        if collect_plugins:
            self._rebuild_data_catalogs(collect_plugins=collect_plugins, fallback_plugins=all_step_plugins)

        lines: list[str] = list(header)
        lines.extend(self._generate_instantiation_phase(ordered_plugins, all_step_plugins))
        lines.extend([
            "# Validate configuration before connecting instruments.",
            "from stoner_measurement.core.validation import validate_sequence as _validate_sequence",
            "_validate_sequence([" + ", ".join(p.instance_name for p in ordered_plugins) + "], globals())",
            "",
        ])
        action_lines, action_line_owner = self._build_action_lines(steps, plugins)

        lines.extend([
            "from stoner_measurement.core.sequence_hooks import sequence_hook_scope as _sequence_hook_scope",
            "from stoner_measurement.core.run_operations import finish_current_operations as _finish_current_operations",
            "from contextlib import ExitStack as _DisconnectStack",
            "try:",
        ])
        for phase in (self._generate_connect_phase, self._generate_configure_phase):
            lines.extend(f"    {line}" if line else "" for line in phase(ordered_plugins))
        lines.append('    with _sequence_hook_scope(None, "root"):')
        if not action_lines:
            action_lines.append("        pass")

        if return_line_map:
            # Add standalone ownership markers before each contiguous run of
            # action lines owned by the same plugin.  These survive Black, but
            # unlike inline markers they cannot invalidate valid continuation
            # syntax such as backslash-continued expressions.
            lines.extend(self._add_line_map_markers(action_lines, action_line_owner))
            lines.append("    # __SM_END__")
        else:
            lines.extend(action_lines)
        lines.extend(["finally:", "    try:", "        _finish_current_operations()"])
        for plugin in ordered_plugins:
            with sequence_step_context(plugin, "generating cleanup code"):
                lines.extend(plugin.generate_finally_code(2))
        disconnect_lines = []
        for plugin in reversed(ordered_plugins):
            with sequence_step_context(plugin, "generating disconnect code"):
                if plugin.has_lifecycle:
                    disconnect_lines.append(
                        f"            _disconnects.callback(lambda: {plugin.instance_name}.disconnect())"
                    )
        lines.append("    finally:")
        if disconnect_lines:
            lines.append("        with _DisconnectStack() as _disconnects:")
            lines.extend(reversed(disconnect_lines))
        else:
            lines.append("        pass")
        lines.append("")

        code = "\n".join(lines)
        code = self._format_with_black(code)

        if not return_line_map:
            return code

        code, line_map = self._rebuild_line_map(code, action_line_owner)
        return code, line_map

    def _prepare_generation_steps(
        self,
        steps: list,
        plugins: dict[str, BasePlugin],
        ordered_plugins: list[BasePlugin],
    ) -> list[BasePlugin]:
        """Rebuild sequence bindings and validate positions for script generation."""
        previous_plugins = self._sequence_plugins
        self._sequence_plugins = list(ordered_plugins)

        from stoner_measurement.plugins.base_plugin import BasePlugin

        def resolve_step(step: object) -> object:
            """Resolve legacy entry-point names while preserving the nested tree."""
            if isinstance(step, tuple):
                plugin_or_name, sub_steps = step
                plugin = (
                    plugin_or_name
                    if isinstance(plugin_or_name, BasePlugin)
                    else plugins.get(str(plugin_or_name), plugin_or_name)
                )
                return (plugin, [resolve_step(child) for child in sub_steps])
            if isinstance(step, BasePlugin):
                return step
            return plugins.get(str(step), step)

        validation_steps = [resolve_step(step) for step in steps]
        from stoner_measurement.plugins.command.reconfigure import rebuild_delayed_configuration

        all_step_plugins = rebuild_delayed_configuration(validation_steps, previous_plugins)
        from stoner_measurement.plugins.command.run_again import RunAgainCommand

        for plugin in all_step_plugins:
            if isinstance(plugin, RunAgainCommand):
                with sequence_step_context(plugin, "binding the sequence steps"):
                    plugin.bind_sequence_steps(validation_steps)
        for plugin in ordered_plugins:
            with sequence_step_context(plugin, "checking its position in the sequence"):
                plugin.validate_sequence_position(validation_steps)
        return all_step_plugins

    def validate_generated_sequence(self) -> bool:
        """Check enabled steps from the last generation without running its script.

        Returns:
            (bool): True when configuration passes preflight checks.

        Raises:
            ValidationError: If an enabled step has invalid configuration.
        """
        from stoner_measurement.core.validation import validate_sequence

        return validate_sequence(self._sequence_plugins, self._namespace)

    def _add_line_map_markers(
        self,
        action_lines: list[str],
        action_line_owner: dict[int, BasePlugin],
    ) -> list[str]:
        """Insert standalone line-map markers before contiguous owner runs.

        Args:
            action_lines (list[str]):
                Generated action-phase source lines.
            action_line_owner (dict[int, BasePlugin]):
                Maps original action-line index to the responsible plugin.

        Returns:
            (list[str]):
                Action lines with standalone ``__SM_`` marker comments added.
        """
        marked_lines: list[str] = []
        current_owner: BasePlugin | None = None
        for idx, line in enumerate(action_lines):
            owner = action_line_owner.get(idx)
            if owner is None:
                current_owner = None
            elif owner is not current_owner:
                indent = line[: len(line) - len(line.lstrip())]
                marked_lines.append(f"{indent}# __SM_{idx}__")
                current_owner = owner
            marked_lines.append(line)
        return marked_lines

    def _collect_plugins_from_steps(
        self,
        steps: list,
        plugins: dict[str, BasePlugin],
    ) -> list[BasePlugin]:
        """Collect all unique plugin instances from *steps* in depth-first order.

        Disabled plugins are skipped entirely (including their sub-steps) so
        that no code is generated for them.

        Args:
            steps (list):
                Nested sequence step list.
            plugins (dict[str, BasePlugin]):
                Mapping of entry-point name → plugin instance.

        Returns:
            (list[BasePlugin]):
                Ordered list of unique, enabled plugin instances.
        """
        from stoner_measurement.plugins.base_plugin import BasePlugin

        ordered: list[BasePlugin] = []
        seen_ids: set[int] = set()

        def _collect(step: object) -> None:
            if isinstance(step, tuple):
                plugin_or_name, sub_steps = step
            else:
                plugin_or_name = step
                sub_steps = []

            if isinstance(plugin_or_name, BasePlugin):
                plugin: BasePlugin | None = plugin_or_name
            else:
                plugin = plugins.get(plugin_or_name)  # type: ignore[arg-type]

            if plugin is not None:
                with sequence_step_context(plugin, "checking whether it is enabled"):
                    if getattr(plugin, "disabled", False):
                        return
                if id(plugin) not in seen_ids:
                    ordered.append(plugin)
                    seen_ids.add(id(plugin))

            for sub in sub_steps:
                _collect(sub)

        for step in steps:
            _collect(step)

        return ordered

    def _generate_instantiation_phase(
        self, ordered_plugins: list[BasePlugin], all_step_plugins: list[BasePlugin] | None = None
    ) -> list[str]:
        """Generate Phase 0 lines — plugin instantiation from saved configuration.

        Args:
            ordered_plugins (list[BasePlugin]):
                Ordered list of unique plugin instances.

        Returns:
            (list[str]):
                Lines for Phase 0 of the generated script.
        """
        lines: list[str] = [
            "# Instantiate plugins from saved configuration (if not already present).",
            "from stoner_measurement.plugins.base_plugin import BasePlugin as _BasePlugin",
            "",
        ]
        for plugin in ordered_plugins:
            with sequence_step_context(plugin, "generating instantiation code"):
                lines.extend(plugin.generate_instantiation_code())
        for plugin in ordered_plugins:
            with sequence_step_context(plugin, "generating startup code"):
                lines.append(f"{plugin.instance_name}.start()")
                if plugin.delay_configuration:
                    lines.append(f"{plugin.instance_name}.delay_configuration = True")
        from stoner_measurement.plugins.command.reconfigure import ReconfigureCommand

        variables = ", ".join(plugin.instance_name for plugin in ordered_plugins)
        known_names = [plugin.instance_name for plugin in (all_step_plugins or ordered_plugins)]
        for plugin in ordered_plugins:
            if isinstance(plugin, ReconfigureCommand):
                lines.append(
                    f"{plugin.instance_name}.bind_sequence_plugins([{variables}], known_names={known_names!r})"
                )
        lines.append("")
        return lines

    def _generate_connect_phase(self, ordered_plugins: list[BasePlugin]) -> list[str]:
        """Generate Phase 1 lines — connect/initialise all plugins.

        Args:
            ordered_plugins (list[BasePlugin]):
                Ordered list of unique plugin instances.

        Returns:
            (list[str]):
                Lines for Phase 1 of the generated script.
        """
        lines: list[str] = ["# Connect and initialise all plugins."]
        for plugin in ordered_plugins:
            with sequence_step_context(plugin, "generating connection code"):
                if plugin.has_lifecycle and not plugin.delay_configuration:
                    lines.append(f"{plugin.instance_name}.connect()")
        lines.append("")
        return lines

    def _generate_configure_phase(self, ordered_plugins: list[BasePlugin]) -> list[str]:
        """Generate Phase 2 lines — configure all plugins.

        Args:
            ordered_plugins (list[BasePlugin]):
                Ordered list of unique plugin instances.

        Returns:
            (list[str]):
                Lines for Phase 2 of the generated script.
        """
        lines: list[str] = ["# Configure all plugins."]
        for plugin in ordered_plugins:
            with sequence_step_context(plugin, "generating configuration code"):
                if plugin.has_lifecycle and not plugin.delay_configuration:
                    lines.append(f"{plugin.instance_name}.configure()")
        lines.append("")
        return lines

    def _build_action_lines(
        self,
        steps: list,
        plugins: dict[str, BasePlugin],
    ) -> tuple[list[str], dict[int, BasePlugin]]:
        """Build Phase 3 action lines and the index-to-plugin attribution map.

        Each top-level step's rendered lines are attributed to that step's
        plugin so that errors can be traced back to the responsible plugin.

        Args:
            steps (list):
                Nested sequence step list.
            plugins (dict[str, BasePlugin]):
                Mapping of entry-point name → plugin instance.

        Returns:
            (tuple[list[str], dict[int, BasePlugin]]):
                A pair of action lines (indented inside the root scope, trimmed of trailing
                blanks) and a mapping of action-lines index → plugin instance.
        """
        from stoner_measurement.plugins.base_plugin import BasePlugin

        action_lines: list[str] = []
        action_line_owner: dict[int, BasePlugin] = {}

        def _render_action(step: object, indent: int) -> list[str]:
            """Resolve *step* to a plugin and delegate to its generate_action_code."""
            prefix = "    " * indent

            if isinstance(step, tuple):
                plugin_or_name, sub_steps = step
            else:
                plugin_or_name = step
                sub_steps = []

            if isinstance(plugin_or_name, BasePlugin):
                plugin: BasePlugin | None = plugin_or_name
            else:
                plugin = plugins.get(plugin_or_name)  # type: ignore[arg-type]

            if plugin is None:
                return [f"{prefix}# {plugin_or_name}: plugin not found"]

            with sequence_step_context(plugin, "generating action code"):
                if getattr(plugin, "disabled", False):
                    return []

                lines = plugin.generate_action_code(indent, sub_steps, _render_action)
                if plugin.has_lifecycle:
                    lines.insert(0, f"{prefix}{plugin.instance_name}.require_ready()")
                return lines

        for step in steps:
            start_idx = len(action_lines)
            action_lines.extend(_render_action(step, 2))
            end_idx = len(action_lines)

            step_plugin_or_name = step[0] if isinstance(step, tuple) else step
            if isinstance(step_plugin_or_name, BasePlugin):
                step_plugin: BasePlugin | None = step_plugin_or_name
            else:
                step_plugin = plugins.get(str(step_plugin_or_name))
            if step_plugin is not None:
                for i in range(start_idx, end_idx):
                    action_line_owner[i] = step_plugin

        while action_lines and action_lines[-1] == "":
            action_lines.pop()

        return action_lines, action_line_owner

    def _format_with_black(self, code: str) -> str:
        """Format *code* with Black, falling back to Ruff if Black fails.

        Args:
            code (str):
                Python source code to format.

        Returns:
            (str):
                Formatted source, or the original *code* if formatters are not
                installed or formatting fails.
        """
        code_to_format = self._normalise_backslash_continuations(code)
        try:
            import black

            return black.format_str(code_to_format, mode=black.Mode(line_length=199))
        except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            logging.getLogger(SEQUENCE_LOGGER_NAME).warning(
                "black formatting failed; trying ruff format fallback", exc_info=True
            )
        ruff_formatted = self._format_with_ruff(code_to_format)
        if ruff_formatted is not None:
            return ruff_formatted
        logging.getLogger(SEQUENCE_LOGGER_NAME).warning(
            "generated code formatting failed; using unformatted code"
        )
        return code

    def _format_with_ruff(self, code: str) -> str | None:
        """Format *code* with ``ruff format`` via the current Python environment.

        Args:
            code (str):
                Python source code to format.

        Returns:
            (str | None):
                Ruff-formatted source, or ``None`` if Ruff is unavailable or
                reports a formatting error.
        """
        try:
            # Invoke the current interpreter with fixed Ruff arguments only.
            result = run(  # nosec B603
                [
                    sys.executable,
                    "-m",
                    "ruff",
                    "format",
                    "--stdin-filename",
                    "generated_sequence.py",
                    "-",
                ],
                input=code,
                capture_output=True,
                check=False,
                encoding="utf-8",
                timeout=5,
            )
        except (OSError, SubprocessError):
            logging.getLogger(SEQUENCE_LOGGER_NAME).warning(
                "ruff format fallback failed", exc_info=True
            )
            return None
        if result.returncode != 0:
            logging.getLogger(SEQUENCE_LOGGER_NAME).warning(
                "ruff format fallback failed: %s", result.stderr.strip()
            )
            return None
        return result.stdout

    def _normalise_backslash_continuations(self, code: str) -> str:
        """Convert simple explicit line continuations to parentheses for Black.

        Black refuses some syntactically valid explicit-backslash continuations.
        Generated plugin snippets occasionally contain them, so this fallback
        wraps the continued expression in parentheses and lets Black handle the
        final layout.

        Args:
            code (str):
                Python source code to normalise.

        Returns:
            (str):
                Source code with simple explicit continuations parenthesised.
        """
        lines = code.splitlines()
        normalised: list[str] = []
        continuation_indent: str | None = None

        for line in lines:
            stripped_right = line.rstrip()
            if stripped_right.endswith("\\"):
                base = stripped_right[:-1].rstrip()
                if continuation_indent is None:
                    continuation_indent = base[: len(base) - len(base.lstrip())]
                    normalised.append(f"{base} (")
                else:
                    normalised.append(base)
                continue

            normalised.append(line)
            if continuation_indent is not None:
                normalised.append(f"{continuation_indent})")
                continuation_indent = None

        if continuation_indent is not None:
            normalised.append(f"{continuation_indent})")

        return "\n".join(normalised) + ("\n" if code.endswith("\n") else "")

    def _rebuild_line_map(
        self,
        code: str,
        action_line_owner: dict[int, BasePlugin],
    ) -> tuple[str, dict[int, BasePlugin]]:
        """Rebuild a line-number → plugin map from embedded ``__SM_`` markers.

        Black preserves standalone comments, so markers survive formatting even
        if line numbers shift.  After the map is built the markers are stripped
        from the returned code string.

        Args:
            code (str):
                Formatted source code containing ``# __SM_{idx}__`` markers.
            action_line_owner (dict[int, BasePlugin]):
                Maps original action-line index to the responsible plugin.

        Returns:
            (str):
                Source code with all ``__SM_`` markers removed.
            (dict[int, BasePlugin]):
                Mapping of 1-based line numbers to plugin instances.
        """
        line_map: dict[int, BasePlugin] = {}
        output_lines: list[str] = []
        current_owner: BasePlugin | None = None
        for line_content in code.splitlines():
            marker = _SM_MARKER_LINE_RE.match(line_content)
            if marker:
                current_owner = action_line_owner.get(int(marker.group(1)))
                continue
            if _SM_MARKER_END_RE.match(line_content):
                current_owner = None
                continue

            output_lines.append(line_content)
            if current_owner is not None and line_content.strip():
                line_map[len(output_lines)] = current_owner
        return "\n".join(output_lines) + ("\n" if code.endswith("\n") else ""), line_map
