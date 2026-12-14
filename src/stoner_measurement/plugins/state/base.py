"""StatePlugin — abstract common ancestor for state-scan and state-sweep plugins.

Both :class:`~stoner_measurement.plugins.state_scan.base.StateScanPlugin` and
:class:`~stoner_measurement.plugins.state_sweep.base.StateSweepPlugin` share a
common set of fields and methods that are defined here once and inherited by
both families:

* iteration state (``ix``, ``value``, ``stage``, ``meas_flag``)
* data-collection settings and the collected :class:`~stoner_measurement.core.TraceData`
* ``collect()`` / ``clear_data()`` lifecycle helpers
* ``instance_name_changed`` signal with auto-update of ``collect_filter``
* ``state_changed``, ``state_reached``, ``state_error`` progress signals
* ``limits`` property (default: no limits)
* abstract ``state_name`` and ``units`` properties
* NOP instrument-lifecycle hooks (``connect``, ``configure``, ``disconnect``)
* ``reported_values()`` helper
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, ClassVar, SupportsInt

import pandas as pd
from qtpy.QtCore import QObject

from stoner_measurement.core.plugin_outputs import (
    PluginOutputs,
    ScalarOutput,
    TraceOutput,
)
from stoner_measurement.core.sequence_hooks import HookScope, sequence_hook_scope
from stoner_measurement.core.trace_data import (
    COLUMN_ROLE_D,
    COLUMN_ROLE_E,
    COLUMN_ROLE_F,
    COLUMN_ROLE_P,
    COLUMN_ROLE_Q,
    COLUMN_ROLE_R,
    COLUMN_ROLE_X,
    COLUMN_ROLE_Y,
    COLUMN_ROLE_Z,
    TraceData,
)
from stoner_measurement.plugins.base_plugin import BasePlugin, _ABCQObjectMeta, lifecycle_noop
from stoner_measurement.plugins.sequence.base import SequencePlugin
from stoner_measurement.qt_compat import pyqtSignal

DEFAULT_OUTPUT_ROLE = "-"
_DATA_OUTPUT_ROLES = (
    COLUMN_ROLE_D,
    COLUMN_ROLE_Y,
    COLUMN_ROLE_E,
    COLUMN_ROLE_Z,
    COLUMN_ROLE_F,
    COLUMN_ROLE_P,
    COLUMN_ROLE_Q,
    COLUMN_ROLE_R,
)
COLLECT_OUTPUT_ROLES = (COLUMN_ROLE_X, *_DATA_OUTPUT_ROLES)


class StatePlugin(QObject, SequencePlugin, metaclass=_ABCQObjectMeta):
    """Abstract base class shared by :class:`~stoner_measurement.plugins.state_scan.base.StateScanPlugin`
    and :class:`~stoner_measurement.plugins.state_sweep.base.StateSweepPlugin`.

    This class owns all state, data-collection infrastructure, and abstract
    interface that is common to both plugin families.  It should not be
    subclassed directly — use :class:`~stoner_measurement.plugins.state_scan.base.StateScanPlugin`
    for discrete-step, ramp-to-target scanning, or
    :class:`~stoner_measurement.plugins.state_sweep.base.StateSweepPlugin` for
    generator-driven continuous-sweep loops.

    Attributes:
        ix (int):
            Zero-based index of the current iteration step.
        value (float):
            Requested target for the current scan point or sweep segment.
        stage (int):
            Stage index within the current iteration step.
        meas_flag (bool):
            Whether the current step should be recorded as a measurement.
        collect_data (bool):
            When ``True``, :meth:`collect` is called at each iteration step.
            Defaults to ``True``.
        clear_on_start (bool):
            When ``True``, :meth:`clear_data` is called before the loop begins.
            Defaults to ``True``.
        collect_filter (str):
            Python expression evaluated by :meth:`collect` to decide whether
            a data point should be stored.  Defaults to
            ``"{instance_name}.meas_flag"``.
        clear_filter (str):
            Python expression evaluated by :meth:`clear_data` to decide
            whether the collected data should be cleared.  Defaults to
            ``"True"``.
        collect_output_roles (dict[str, str]):
            Per-output role choices from the configuration table. ``"x"``
            promotes a measured readback to the trace x axis. Other choices
            describe Y or Z data, x/y/z uncertainty, or phi, theta and radius.
            The default ``"-"`` keeps the output as an auxiliary column and
            is omitted from JSON.
        collect_output_labels (dict[str, str]):
            Optional dataframe headers keyed by catalogue output name. Edit
            these in the Data tab's Label column; blank labels use the output
            name. Labels also apply to trace names, roles and units.
        data (TraceData):
            Accumulated measurement data.  The controlled state is the shared
            x axis; ``iteration`` and ``stage`` are auxiliary columns and the
            remaining columns are evaluated sequence outputs.
        instance_name_changed (pyqtSignal[str, str]):
            Emitted when :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.instance_name`
            changes.  Arguments are the old name and the new name.
        state_changed (pyqtSignal[float]):
            Emitted with the current measured value each time the hardware
            state is sampled during a ramp or sweep.
        state_reached (pyqtSignal[float]):
            Emitted once when the target set-point has been reached.
        state_error (pyqtSignal[str]):
            Emitted if the hardware faults, a timeout is exceeded, or a
            measured value falls outside :attr:`limits`.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        >>> from qtpy.QtWidgets import QApplication
        >>> _ = QApplication.instance() or QApplication([])
        >>> from stoner_measurement.plugins.state_scan import StateScanPlugin
        >>> class _S(StateScanPlugin):
        ...     @property
        ...     def name(self): return "S"
        ...     @property
        ...     def state_name(self): return "X"
        ...     @property
        ...     def units(self): return "au"
        ...     def set_state(self, v): self._v = float(v)
        ...     def get_state(self): return getattr(self, "_v", 0.0)
        ...     def is_at_target(self): return True
        >>> p = _S()
        >>> isinstance(p.data, TraceData)
        True
        >>> p.data.df.empty
        True
        >>> p.limits
        (-inf, inf)
    """

    @property
    def is_loop_container(self) -> bool:
        """Return ``True`` because scan and sweep children run in a loop."""
        return True

    instance_name_changed = pyqtSignal(str, str)
    comment_changed = pyqtSignal(str, str)
    state_changed = pyqtSignal(float)
    state_reached = pyqtSignal(float)
    state_error = pyqtSignal(str)
    collect_outputs_refreshed = pyqtSignal(object)
    engine_cache_max_age_seconds: float = 5.0
    _state_output_attribute: ClassVar[str] = "value"

    @property
    def _state_output_value(self) -> float:
        """Return the value used for the state output and collected coordinates."""
        return getattr(self, self._state_output_attribute)

    @property
    def _controller_readback_max_age(self) -> float:
        """Return the freshness limit used for controller target and sweep checks."""
        return min(self.engine_cache_max_age_seconds, 0.5)

    def _collected_state_value(self) -> float:
        """Return the state coordinate for the row being collected."""
        return self._state_output_value

    def __init__(self, parent: QObject | None = None) -> None:
        """Initialise shared iteration state and data-collection fields."""
        super().__init__(parent)
        self.ix: int = 0
        self.value: float = 0.0
        self.meas_flag: bool = False
        self.stage: int = 0
        self._collect_data: bool = True
        self.clear_on_start: bool = True
        self.start_from_current_value: bool = False
        self.collect_filter: str = f"{self.instance_name}.meas_flag"
        self.clear_filter: str = "True"
        self.collect_outputs: list[str] | None = None
        self._known_collect_outputs: set[str] | None = None
        self._save_known_collect_outputs = False
        self.collect_output_roles: dict[str, str] = {}
        self.collect_output_labels: dict[str, str] = {}
        # Subclass state metadata may depend on fields initialised after
        # ``super().__init__`` (for example a source-mode selector).
        self._data = TraceData()
        self._cached_config_tabs: list | None = None

    @property
    def index(self) -> int:
        """Current zero-based iteration index.

        Returns:
            (int):
                The current iteration index.
        """
        return int(self.ix)

    @index.setter
    def index(self, value: SupportsInt) -> None:
        """Set the current zero-based iteration index from an int-coercible value.

        Args:
            value (typing.SupportsInt):
                The value to coerce and store as the current iteration index.
        """
        self.ix = int(value)

    @property
    def collect_data(self) -> bool:
        """Whether this state plugin collects and publishes a trace table."""
        return self._collect_data

    @collect_data.setter
    def collect_data(self, enabled: bool) -> None:
        """Enable collection and refresh the engine catalogues when attached."""
        new_value = bool(enabled)
        changed = new_value != getattr(self, "_collect_data", True)
        self._collect_data = new_value
        engine = self.sequence_engine
        if changed and engine is not None:
            engine.refresh_data_catalogs()

    def _on_instance_name_changed(self, old_name: str, new_name: str) -> None:
        """Emit :attr:`instance_name_changed` and auto-update :attr:`collect_filter`."""
        default_filter = f"{old_name}.meas_flag"
        if self.collect_filter == default_filter:
            self.collect_filter = f"{new_name}.meas_flag"
        self.instance_name_changed.emit(old_name, new_name)

    def _on_comment_changed(self, old_comment: str, new_comment: str) -> None:
        """Emit :attr:`comment_changed` when the comment changes."""
        self.comment_changed.emit(old_comment, new_comment)

    # ------------------------------------------------------------------
    # Abstract interface
    # ------------------------------------------------------------------

    @property
    @abstractmethod
    def state_name(self) -> str:
        """Human-readable name of the controlled or swept physical quantity.

        Returns:
            (str):
                E.g. ``"Magnetic Field"``, ``"Temperature"``, ``"Time"``.
        """

    @property
    @abstractmethod
    def units(self) -> str:
        """Physical unit of the controlled or swept quantity.

        Returns:
            (str):
                E.g. ``"T"``, ``"K"``, ``"s"``.
        """

    # ------------------------------------------------------------------
    # Limits
    # ------------------------------------------------------------------

    @property
    def limits(self) -> tuple[float, float]:
        """Allowed set-point or measured-value range ``(minimum, maximum)``.

        Subclasses may override this to enforce hardware safety limits.
        The default is ``(-inf, inf)`` (no limits).

        :class:`~stoner_measurement.plugins.state_scan.base.StateScanPlugin`
        uses this in :meth:`~stoner_measurement.plugins.state_scan.base.StateScanPlugin.ramp_to`
        to reject out-of-range targets.
        :class:`~stoner_measurement.plugins.state_sweep.base.StateSweepPlugin`
        uses this in its iteration loop to stop the sweep if a sampled value
        goes out of range.

        Returns:
            (tuple[float, float]):
                ``(min_value, max_value)`` in the units of :attr:`units`.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> CounterPlugin().limits
            (-inf, inf)
        """
        return (float("-inf"), float("inf"))

    # ------------------------------------------------------------------
    # Instrument lifecycle NOPs
    # ------------------------------------------------------------------

    @lifecycle_noop
    def connect(self) -> None:
        """Open instrument connections (NOP default)."""

    @lifecycle_noop
    def configure(self) -> None:
        """Configure the instrument (NOP default)."""

    def disconnect(self) -> None:
        """Release instrument resources (NOP default)."""

    # ------------------------------------------------------------------
    # Data collection
    # ------------------------------------------------------------------

    def _reset_iteration_state(self, initial_index: int = 0) -> None:
        """Reset point metadata consistently for direct and generated loops.

        Args:
            initial_index (int): Index before the first point; sweeps use -1.
        """
        self.ix = initial_index
        self.value = 0.0
        self.stage = 0
        self.meas_flag = False

    @property
    def data(self) -> TraceData:
        """Accumulated measurement data collected during the iteration loop.

        The :class:`TraceData` x axis is the controlled or swept physical
        state.  The ``iteration`` and ``stage`` columns retain loop bookkeeping;
        subsequent columns contain evaluated outputs from the sequence engine's
        values catalogue.  Populated by :meth:`collect` and reset by
        :meth:`clear_data`.

        Returns:
            (TraceData):
                The accumulated data, or an empty TraceData if no data has
                been collected or the data has been cleared.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> import numpy as np
            >>> p = CounterPlugin()
            >>> from stoner_measurement.core import TraceData
            >>> isinstance(p.data, TraceData)
            True
            >>> p.data.df.empty
            True
        """
        if self._data.row_count == 0 and self.sequence_engine is not None:
            self._data.set_expected_schema(self._configured_collected_trace())
        return self._data

    def _empty_trace_data(self) -> TraceData:
        """Return an empty collected-data table with state-axis metadata."""
        frame = pd.DataFrame({"x": pd.Series(dtype=float)})
        return TraceData(
            frame,
            column_roles={"x": COLUMN_ROLE_X},
            names={"x": self.state_name},
            units={"x": self.units},
        )

    def clear_data(self) -> None:
        """Clear the collected data if :attr:`clear_filter` evaluates to ``True``.

        Evaluates :attr:`clear_filter` in the sequence engine namespace.  If
        the result is truthy, :attr:`data` is reset to an empty
        :class:`TraceData`.  If the plugin is not attached to an engine
        the data is always cleared unconditionally.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> import numpy as np
            >>> p = CounterPlugin()
            >>> p._data = TraceData.from_xy(np.array([0.0]), np.array([1.0]))
            >>> p.clear_data()
            >>> p.data.df.empty
            True
        """
        try:
            should_clear = bool(self.eval(self.clear_filter))
        except RuntimeError:
            should_clear = True
        if should_clear:
            self._data = self._empty_trace_data()

    @contextmanager
    def point_hook_scope(self) -> Iterator[HookScope]:
        """Collect first on normal exit, then run the current point's hooks."""
        with sequence_hook_scope(self, "iteration") as scope:
            def collect_point() -> None:
                if self.collect_data:
                    previous = self._data.row_count
                    self.collect()
                    if self._data.row_count > previous:
                        scope.committed_row = self._data.row_count - 1

            scope.enqueue(collect_point)
            yield scope

    def collect(self, outputs: list[str] | None = None) -> None:
        """Append a row of current output values to :attr:`data`.

        Only collects when :attr:`meas_flag` is ``True`` **and** the plugin is
        attached to a sequence engine (i.e. :attr:`sequence_engine` is not
        ``None``).  Both conditions must be met.  Evaluates
        :attr:`collect_filter`; if truthy, appends a row to :attr:`data` at the
        scan set-point or sweep readback. The row contains ``iteration`` and
        ``stage``, followed by evaluated outputs from the engine's values
        catalogue. If a selected output has an explicit ``"x"`` role, its
        evaluated readback becomes the x axis and the default coordinate is
        retained in an auxiliary ``state`` column.

        Keyword Parameters:
            outputs (list[str] | None):
                Optional list of output names to include.  Resolution order is:
                explicit ``outputs`` argument first; then
                :attr:`collect_outputs` when set; otherwise all values-catalogue
                entries.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> from stoner_measurement.core.sequence_engine import SequenceEngine
            >>> engine = SequenceEngine()
            >>> p = CounterPlugin()
            >>> engine.add_plugin("counter", p)
            >>> p.collect_filter = "True"
            >>> p.meas_flag = True
            >>> p.ix = 0
            >>> p.value = 1.5
            >>> p.collect()
            >>> p.data.x.tolist()
            [1.5]
            >>> int(p.data.df["iteration"].iloc[0])
            0
            >>> engine.shutdown()
        """
        if not self.meas_flag or self.sequence_engine is None:
            return
        try:
            should_collect = bool(self.eval(self.collect_filter))
        except (RuntimeError, SyntaxError, ValueError):
            should_collect = False
        if not should_collect:
            return

        ns = self.engine_namespace
        values_cat: dict[str, str] = ns.get("_values", {})
        keys = self._resolve_collect_keys(values_cat, outputs)
        state_value = self._collected_state_value()
        output_values = self._evaluate_collect_outputs(values_cat, keys, state_value)
        explicit_x = next((key for key in keys if self.collect_output_roles.get(key) == "x"), None)
        row: dict[str, Any] = {"iteration": self.ix, "stage": self.stage}
        if explicit_x is None:
            x_value = state_value
        else:
            x_value = output_values.pop(explicit_x)
            row["state"] = state_value
        row.update(output_values)

        row = {"x": x_value, **row}
        column_labels = self._collected_column_labels(keys, explicit_x)
        if self._data.row_count == 0:
            self._data = self._build_collected_trace(pd.DataFrame([row]), explicit_x)
            self._data.reserve_rows(256)
        else:
            self._data.append_row(
                {column_labels.get(key, key): value for key, value in row.items()}
            )

    def _collected_column_labels(self, keys: list[str], explicit_x: str | None) -> dict[str, str]:
        """Resolve unique dataframe headers, preserving catalogue identities for lookup."""
        labels = {}
        used = {"iteration", "stage", "state"}
        if explicit_x is None or not self.collect_output_labels.get(explicit_x, "").strip():
            used.add("x")
        for key in keys:
            label = self.collect_output_labels.get(key, "").strip()
            column = "x" if key == explicit_x else key
            header = label or column
            if header in used and not (key == explicit_x and header == "x"):
                raise ValueError(
                    f"Collected output {key!r} has a duplicate or reserved label: {header!r}"
                )
            used.add(header)
            labels[column] = header
        return labels

    def _resolve_collect_keys(
        self, values_cat: dict[str, str], outputs: list[str] | None
    ) -> list[str]:
        """Resolve requested output keys against the current values catalogue."""
        if outputs is not None:
            requested = outputs
        elif self.collect_outputs is None:
            return list(values_cat)
        else:
            requested = self.collect_outputs
        return [key for key in requested if key in values_cat]

    def remember_collect_outputs(self, available_outputs: Iterable[str], *, persist: bool = False) -> None:
        """Remember the initial catalogue, or record the keys behind an output selection."""
        if persist or self._known_collect_outputs is None:
            self._known_collect_outputs = set(available_outputs)
            self._save_known_collect_outputs = persist

    def refresh_collect_outputs(self, available_outputs: Iterable[str]) -> None:
        """Keep existing choices, include new outputs and drop unavailable ones."""
        available = set(available_outputs)
        previous = available if self._known_collect_outputs is None else self._known_collect_outputs
        if self.collect_outputs is not None:
            selected = [key for key in self.collect_outputs if key in available]
            selected.extend(sorted(available.difference(previous, selected)))
            self.collect_outputs = None if available and set(selected) == available else selected
        self.collect_output_roles = {
            key: role for key, role in self.collect_output_roles.items() if key in available
        }
        self.collect_output_labels = {
            key: label for key, label in self.collect_output_labels.items() if key in available
        }
        self.remember_collect_outputs(available, persist=True)
        self.collect_outputs_refreshed.emit(sorted(available))

    def _evaluate_collect_outputs(
        self, values_cat: dict[str, str], keys: list[str], state_value: float
    ) -> dict[str, Any]:
        """Evaluate selected catalogue expressions, retaining failed values as ``None``."""
        output_values: dict[str, Any] = {}
        state_expr = f"{self.instance_name}.{self._state_output_attribute}"
        for key in keys:
            expr = values_cat[key]
            try:
                output_values[key] = state_value if expr == state_expr else self.eval(expr)
            except (RuntimeError, SyntaxError, ValueError, NameError, AttributeError) as exc:
                self.log.warning("collect(): failed to evaluate %r: %s", expr, exc)
                output_values[key] = None
        return output_values

    def _build_collected_trace(self, frame: pd.DataFrame, explicit_x: str | None) -> TraceData:
        """Build collected trace metadata around the accumulated data frame."""
        output_columns = [
            column for column in frame.columns if column not in {"x", "iteration", "stage", "state"}
        ]
        roles = {"x": COLUMN_ROLE_X, "iteration": COLUMN_ROLE_Z, "stage": COLUMN_ROLE_Z}
        if "state" in frame.columns:
            roles["state"] = COLUMN_ROLE_Z
        for column in output_columns:
            configured_role = self.collect_output_roles.get(column, DEFAULT_OUTPUT_ROLE)
            roles[column] = (
                configured_role if configured_role in _DATA_OUTPUT_ROLES else COLUMN_ROLE_Z
            )
        names = {
            "x": explicit_x or self.state_name,
            "iteration": "Iteration",
            "stage": "Stage",
        }
        if "state" in frame.columns:
            names["state"] = self.state_name
        names.update({column: str(column) for column in output_columns})
        units = {key: "" for key in names}
        units["state" if explicit_x is not None else "x"] = self.units
        values_cat: dict[str, str] = self.engine_namespace.get("_values", {})
        units.update(
            {
                column: str(getattr(values_cat.get(column), "units", "") or "")
                for column in output_columns
            }
        )
        labels = self._collected_column_labels(
            output_columns + ([explicit_x] if explicit_x else []), explicit_x
        )
        if explicit_x is not None:
            units["x"] = str(getattr(values_cat.get(explicit_x), "units", "") or "")
        return TraceData(
            frame.rename(columns=labels),
            column_roles={labels.get(key, key): value for key, value in roles.items()},
            names={
                labels.get(key, key): labels[key] if labels.get(key, key) != key else value
                for key, value in names.items()
            },
            units={labels.get(key, key): value for key, value in units.items()},
        )

    def _configured_collected_trace(self) -> TraceData:
        """Return the configured collected-data schema before acquisition.

        State scan and sweep traces are initially empty, so their live
        :class:`TraceData` cannot yet advertise the selected catalogue outputs.
        Configuration UIs use this schema-only trace to offer those channels
        before the first row has been collected.
        """
        values_cat: dict[str, str] = self.engine_namespace.get("_values", {})
        keys = self._resolve_collect_keys(values_cat, self.collect_outputs)
        explicit_x = next((key for key in keys if self.collect_output_roles.get(key) == "x"), None)
        columns = ["x", "iteration", "stage"]
        if explicit_x is not None:
            columns.append("state")
        columns.extend(key for key in keys if key != explicit_x)
        frame = pd.DataFrame({column: pd.Series(dtype=float) for column in columns})
        return self._build_collected_trace(frame, explicit_x)

    def inferred_output_roles(self, outputs: list[str]) -> dict[str, str]:
        """Return the automatic roles used when all catalogue outputs are selected.

        The commanded scan or sweep parameter supplies the implicit x axis, so
        catalogue values retain the existing behaviour of being primary y data.
        """
        return dict.fromkeys(outputs, COLUMN_ROLE_Y)

    # ------------------------------------------------------------------
    # JSON serialisation (shared fields)
    # ------------------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        """Serialise shared data-collection settings into the plugin dict.

        Extends the base :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.to_json`
        dict with ``collect_data``, ``clear_on_start``, ``collect_filter``, and
        ``clear_filter``. Only output roles that differ from the default
        ``"-"`` are written. Subclasses call ``super().to_json()`` and add
        their own generator-specific keys.

        Returns:
            (dict[str, Any]):
                JSON-serialisable dict with the shared data-collection keys.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> d = CounterPlugin().to_json()
            >>> d["collect_data"]
            True
            >>> d["clear_on_start"]
            True
        """
        data = super().to_json()
        data["collect_data"] = self.collect_data
        data["clear_on_start"] = self.clear_on_start
        data["start_from_current_value"] = self.start_from_current_value
        data["collect_filter"] = self.collect_filter
        data["clear_filter"] = self.clear_filter
        data["collect_outputs"] = (
            None if self.collect_outputs is None else list(self.collect_outputs)
        )
        if self.collect_outputs is not None and self._save_known_collect_outputs:
            data["known_collect_outputs"] = sorted(self._known_collect_outputs or ())
        roles = {
            key: role
            for key, role in self.collect_output_roles.items()
            if role != DEFAULT_OUTPUT_ROLE
        }
        if roles:
            data["collect_output_roles"] = roles
        data["collect_output_labels"] = dict(self.collect_output_labels)
        return data

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        """Restore shared data-collection settings from *data*.

        Called by :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.from_json`.
        Subclasses should call ``super()._restore_from_json(data)`` and then
        restore their own generator-specific fields.

        Args:
            data (dict[str, Any]):
                Serialised plugin dict as produced by :meth:`to_json`.
        """
        super()._restore_from_json(data)
        raw_labels = data.get("collect_output_labels", {})
        self.collect_output_labels = (
            {str(key): str(label) for key, label in raw_labels.items() if isinstance(label, str)}
            if isinstance(raw_labels, dict)
            else {}
        )
        if "collect_data" in data:
            self.collect_data = bool(data["collect_data"])
        if "clear_on_start" in data:
            self.clear_on_start = bool(data["clear_on_start"])
        if "start_from_current_value" in data:
            self.start_from_current_value = bool(data["start_from_current_value"])
        if "collect_filter" in data:
            self.collect_filter = str(data["collect_filter"])
        if "clear_filter" in data:
            self.clear_filter = str(data["clear_filter"])
        if "collect_outputs" in data:
            raw = data["collect_outputs"]
            if raw is None:
                self.collect_outputs = None
            elif isinstance(raw, list):
                self.collect_outputs = [str(item) for item in raw]
            else:
                self.collect_outputs = None
        known_outputs = data.get("known_collect_outputs")
        self._known_collect_outputs = (
            {str(key) for key in known_outputs} if isinstance(known_outputs, list) else None
        )
        self._save_known_collect_outputs = self._known_collect_outputs is not None
        raw_roles = data.get("collect_output_roles", {})
        if isinstance(raw_roles, dict):
            roles = {
                str(key): str(role)
                for key, role in raw_roles.items()
                if str(role) in COLLECT_OUTPUT_ROLES
            }
            x_keys = [key for key, role in roles.items() if role == "x"]
            for key in x_keys[1:]:
                del roles[key]
            self.collect_output_roles = roles
        else:
            self.collect_output_roles = {}

    # ------------------------------------------------------------------
    # Member plugins
    # ------------------------------------------------------------------

    def member_plugins(self) -> list[BasePlugin]:
        """Return child :class:`~stoner_measurement.plugins.base_plugin.BasePlugin` instances from sub-steps.

        Both :class:`~stoner_measurement.plugins.state_scan.base.StateScanPlugin`
        and :class:`~stoner_measurement.plugins.state_sweep.base.StateSweepPlugin`
        are sequence containers that may own nested child plugins as sub-steps.
        This override exposes those child plugin instances so that
        :meth:`~stoner_measurement.core.sequence_engine.SequenceEngine.sequence_plugins`
        can discover them recursively.

        Only the **direct** children stored in :attr:`sub_steps` are returned;
        recursion into their own sub-steps is handled by the engine calling
        :meth:`member_plugins` on each returned child in turn.

        Returns:
            (list[BasePlugin]):
                Ordered list of directly owned child plugin instances.  Returns
                an empty list when :attr:`sub_steps` is empty or contains only
                string entry-point descriptors.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> p = CounterPlugin()
            >>> p.member_plugins()
            []
        """
        result: list[BasePlugin] = []
        for step in self.sub_steps:
            plugin_or_name = step[0] if isinstance(step, tuple) else step
            if isinstance(plugin_or_name, BasePlugin):
                result.append(plugin_or_name)
        return result

    # ------------------------------------------------------------------
    # Reported values
    # ------------------------------------------------------------------

    def declared_outputs(self) -> PluginOutputs:
        """Declare the state value, index and optional collected-data table."""
        var = self.instance_name
        outputs = PluginOutputs(
            values={
                f"{var}:{self.state_name}": ScalarOutput(
                    f"{var}.{self._state_output_attribute}", self.units
                ),
                f"{var}:Index": ScalarOutput(f"{var}.index"),
            }
        )
        if self.collect_data:
            outputs.traces[f"{var}.data"] = TraceOutput(
                f"{var}.data", schema_factory=self._configured_collected_trace
            )
        return outputs
