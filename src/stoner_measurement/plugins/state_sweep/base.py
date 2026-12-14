"""Base class for state-sweep plugins."""

from __future__ import annotations

import logging
import math
import time
from abc import abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, ClassVar, SupportsInt

import numpy as np
from qtpy.QtCore import QObject, Qt
from qtpy.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from stoner_measurement.core.controller_polling import raise_for_controller_failure
from stoner_measurement.core.plugin_outputs import (
    PluginOutputs,
    ScalarOutput,
)
from stoner_measurement.plugins.base_plugin import instance_name_validation_error, lifecycle_noop
from stoner_measurement.plugins.state.base import StatePlugin
from stoner_measurement.plugins.state.output_selection import OutputSelectionTable
from stoner_measurement.qt_compat import pyqtSignal
from stoner_measurement.sweep import (
    BaseSweepGenerator,
    MonitorAndFilterSweepGenerator,
    MultiSegmentRampSweepGenerator,
)
from stoner_measurement.ui.widgets import SISpinBox

_TIMEOUT_FACTOR_DEFAULT = 2.0
_SPINBOX_MAX_ABS = 1e9
_POINT_AVERAGING_AFTER_SECONDS = 1.0

logger = logging.getLogger(__name__)


class _StateSweepTabContainer(QWidget):
    """Container for the active sweep generator widget."""

    def __init__(self, plugin: StateSweepPlugin, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._plugin = plugin
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._content: QWidget | None = None
        self._refresh()
        plugin.sweep_generator_changed.connect(self._refresh)

    def _refresh(self) -> None:
        if self._content is not None:
            self.layout().removeWidget(self._content)
            self._content.hide()
            self._content.deleteLater()
            self._content = None
        self._content = self._plugin.sweep_generator.config_widget(parent=self)
        self.layout().addWidget(self._content)
        self._content.show()


class _StateSweepPage(QWidget):
    """Sweep-generator configuration page for state-sweep plugins."""

    def __init__(self, plugin: StateSweepPlugin, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._build_header_section(plugin, layout)
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(separator)
        sweep_container = _StateSweepTabContainer(plugin, parent=self)
        layout.addWidget(sweep_container)

    def _build_header_section(self, plugin: StateSweepPlugin, layout: QVBoxLayout) -> None:
        """Build name/comment edits, the optional generator combo, and timeout factor."""
        header_form = QFormLayout()

        name_edit = QLineEdit(plugin.instance_name)
        name_edit.setToolTip(
            "Python variable name used to access this plugin in the sequence engine"
        )
        comment_edit = QLineEdit(plugin.comment)
        comment_edit.setToolTip("Optional short note shown alongside this step in the sequence.")

        def _apply_name() -> None:
            new_name = name_edit.text().strip()
            error = instance_name_validation_error(new_name)
            if error is None:
                name_edit.setStyleSheet("")
                plugin.instance_name = new_name
            else:
                name_edit.setStyleSheet("border: 1px solid red;")
                name_edit.setToolTip(error)
                name_edit.setText(plugin.instance_name)

        name_edit.editingFinished.connect(_apply_name)
        comment_edit.editingFinished.connect(
            lambda: (
                setattr(plugin, "comment", comment_edit.text().strip()),
                comment_edit.setText(plugin.comment),
            )
        )
        header_form.addRow("Instance name:", name_edit)
        header_form.addRow("Comment:", comment_edit)

        comment_changed_signal = getattr(plugin, "comment_changed", None)
        if comment_changed_signal is not None:
            comment_changed_signal.connect(lambda _old, _new: comment_edit.setText(plugin.comment))

        if len(type(plugin)._sweep_generator_classes) > 1:
            self._add_generator_combo(plugin, header_form)

        timeout_factor_spin = SISpinBox(allow_expressions=True)
        timeout_factor_spin.setOpts(bounds=(0.1, _SPINBOX_MAX_ABS), decimals=2, step=0.1)
        timeout_factor_spin.setValue(plugin.sweep_timeout_factor)
        timeout_factor_spin.setToolTip(
            "Multiplier applied to the estimated sweep duration to compute the "
            "sweep timeout.  A value of 2.0 means the sweep is allowed twice "
            "its estimated duration before a state_error is emitted.  Has no "
            "effect when the sweep generator cannot estimate its duration."
        )
        timeout_factor_spin.sigValueChanged.connect(
            lambda sb: setattr(plugin, "sweep_timeout_factor", sb.value())
        )
        header_form.addRow("Timeout factor:", timeout_factor_spin)

        polling_rate_spin = SISpinBox(allow_expressions=True)
        polling_rate_spin.setOpts(bounds=(0.0, 10.0), decimals=3, step=0.5, suffix="Hz")
        polling_rate_spin.setValue(plugin.engine_polling_rate_hz)
        polling_rate_spin.setToolTip(plugin._engine_polling_rate_tooltip)  # noqa: SLF001
        polling_rate_spin.sigValueChanged.connect(
            lambda sb: setattr(plugin, "engine_polling_rate_hz", sb.value())
        )
        header_form.addRow("Engine polling rate:", polling_rate_spin)

        start_from_current_check = QCheckBox()
        start_from_current_check.setChecked(plugin.start_from_current_value)
        start_from_current_check.setToolTip(
            "For multi-segment ramps, skip the move to the configured start and "
            "begin the first segment at the current measured state."
        )
        start_from_current_check.stateChanged.connect(
            lambda state: setattr(plugin, "start_from_current_value", bool(state))
        )
        header_form.addRow("Start from current value:", start_from_current_check)

        header_widget = QWidget()
        header_widget.setLayout(header_form)
        layout.addWidget(header_widget)

    def _add_generator_combo(self, plugin: StateSweepPlugin, header_form: QFormLayout) -> None:
        """Add combo box for selecting sweep generator type when multiple classes exist."""
        combo = QComboBox()
        for cls in type(plugin)._sweep_generator_classes:
            combo.addItem(cls.display_name(), cls)
        current_idx = combo.findData(type(plugin.sweep_generator))
        if current_idx >= 0:
            combo.setCurrentIndex(current_idx)

        def _on_type_changed(index: int) -> None:
            cls = combo.itemData(index)
            if cls is not None and not isinstance(plugin.sweep_generator, cls):
                plugin.set_sweep_generator_class(cls)

        def _sync_type_combo() -> None:
            current_cls = type(plugin.sweep_generator)
            idx = combo.findData(current_cls)
            if idx >= 0 and combo.currentIndex() != idx:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)

        combo.currentIndexChanged.connect(_on_type_changed)
        plugin.sweep_generator_changed.connect(_sync_type_combo)
        header_form.addRow("Generator type:", combo)


class _StateSweepDataPage(QWidget):
    """Data-collection configuration page for a state-sweep plugin."""

    def __init__(self, plugin: StateSweepPlugin, parent: QWidget | None = None) -> None:
        """Initialise the data page and bind its controls to *plugin*."""
        super().__init__(parent)
        layout = QVBoxLayout(self)

        data_form = QFormLayout()

        collect_check = QCheckBox()
        collect_check.setChecked(plugin.collect_data)
        clear_check = QCheckBox()
        clear_check.setChecked(plugin.clear_on_start)

        collect_filter_edit = QLineEdit(plugin.collect_filter)
        clear_filter_edit = QLineEdit(plugin.clear_filter)
        sync_in_progress = False
        select_all_outputs_check = QCheckBox("Use all catalogue outputs")
        select_all_outputs_check.setChecked(plugin.collect_outputs is None)
        select_all_outputs_check.setToolTip(
            "Select every catalogue output and use automatic trace roles."
        )
        output_table = OutputSelectionTable(plugin)

        def _sync_select_all(all_selected: bool) -> None:
            nonlocal sync_in_progress
            if sync_in_progress:
                return
            sync_in_progress = True
            select_all_outputs_check.setChecked(all_selected)
            sync_in_progress = False

        def _apply_select_all_outputs(state: int) -> None:
            if sync_in_progress:
                return
            if state:
                output_table.select_all_with_heuristics()

        refresh_outputs_button = QPushButton("Refresh output list")
        refresh_outputs_button.clicked.connect(output_table.refresh)
        select_all_outputs_check.stateChanged.connect(_apply_select_all_outputs)
        output_table.selection_changed.connect(_sync_select_all)

        data_form.addRow("Collect data:", collect_check)
        data_form.addRow("Clear on start:", clear_check)
        data_form.addRow("Collect filter:", collect_filter_edit)
        data_form.addRow("Clear filter:", clear_filter_edit)
        data_form.addRow("Collect all outputs:", select_all_outputs_check)
        data_form.addRow(refresh_outputs_button)

        collect_check.stateChanged.connect(
            lambda state: setattr(plugin, "collect_data", bool(state))
        )
        clear_check.stateChanged.connect(
            lambda state: setattr(plugin, "clear_on_start", bool(state))
        )

        def _apply_collect_filter() -> None:
            plugin.collect_filter = (
                collect_filter_edit.text().strip() or f"{plugin.instance_name}.meas_flag"
            )

        def _apply_clear_filter() -> None:
            plugin.clear_filter = clear_filter_edit.text().strip() or "True"

        collect_filter_edit.editingFinished.connect(_apply_collect_filter)
        clear_filter_edit.editingFinished.connect(_apply_clear_filter)
        _sync_select_all(output_table.all_selected)

        layout.addLayout(data_form)
        output_form = QFormLayout()
        output_form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        output_form.addRow(QLabel("Collected outputs:"))
        output_form.addRow(output_table)
        layout.addLayout(output_form)
        layout.addStretch(1)


class StateSweepPlugin(StatePlugin):
    """Base class for plugins that run a sub-sequence inside a continuous sweep loop.

    A :class:`StateSweepPlugin` drives a hardware sweep (e.g. a continuously
    ramping magnet, a time-based monitor) by iterating a
    :class:`~stoner_measurement.sweep.BaseSweepGenerator` and executing
    nested sub-steps at each sampled point.

    In addition to the shared state and data-collection infrastructure
    inherited from :class:`~stoner_measurement.plugins.state.base.StatePlugin`,
    this class adds:

    * **Sweep generator** — :attr:`sweep_generator` provides an infinite (or
      finite) stream of ``(index, readback, stage, meas_flag)`` tuples.
    * **Sweep timeout** — if the sweep generator can estimate its duration
      (via :meth:`~stoner_measurement.sweep.BaseSweepGenerator.estimated_duration`),
      the allowed wall-clock time is ``estimated_duration × sweep_timeout_factor``.
      When the deadline is exceeded :attr:`state_error` is emitted and the loop
      stops.
    * **Safety limits** — if a sampled value falls outside :attr:`limits`
      :attr:`state_error` is emitted and the loop stops.
    * **Progress signals** — :attr:`state_changed` is emitted at each sampled
      point; :attr:`state_reached` on normal completion.

    Attributes:
        value (float):
            Active target in :attr:`units`, or NaN when no target has been set.
        readback (float):
            Opening sample yielded by the generator, in :attr:`units`.
            Child steps and progress signals use this value. Collection averages
            it with a closing sample when the opening sample is older than one second.
        sweep_generator (BaseSweepGenerator):
            Active sweep generator instance.
        sweep_timeout_factor (float):
            Multiplier applied to the sweep generator's estimated duration to
            compute the sweep deadline. Defaults to
            :attr:`default_sweep_timeout_factor`, which concrete plugins may
            override. Has no effect when the generator returns ``inf`` for its
            estimated duration.
        default_sweep_timeout_factor (float):
            Plugin-type-specific default used to initialise
            :attr:`sweep_timeout_factor`.
        sweep_generator_changed (pyqtSignal):
            Emitted after :attr:`sweep_generator` is replaced.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        >>> from qtpy.QtWidgets import QApplication
        >>> _ = QApplication.instance() or QApplication([])
        >>> from stoner_measurement.plugins.state_sweep import SweepTimePlugin
        >>> p = SweepTimePlugin()
        >>> p.plugin_type
        'state_sweep'
        >>> p.sweep_timeout_factor
        2.0
        >>> import math
        >>> math.isinf(p.sweep_timeout)
        True
    """

    _sweep_generator_class: ClassVar[type[BaseSweepGenerator]] = MonitorAndFilterSweepGenerator
    _sweep_generator_classes: ClassVar[list[type[BaseSweepGenerator]]] = [
        MonitorAndFilterSweepGenerator,
        MultiSegmentRampSweepGenerator,
    ]

    sweep_generator_changed = pyqtSignal()

    _default_sweep_timeout_factor: ClassVar[float] = _TIMEOUT_FACTOR_DEFAULT
    _engine_polling_rate_tooltip: ClassVar[str] = (
        "Temporary controller-engine polling rate used during this sweep. "
        "The previous rate is restored when the sweep loop exits. Set to "
        "0 Hz to leave the engine rate unchanged."
    )
    _sweep_rate_time_scale_seconds: ClassVar[float] = 1.0
    _state_output_attribute: ClassVar[str] = "readback"

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.sweep_generator: BaseSweepGenerator = self._sweep_generator_class(
            state_sweep=self, parent=self
        )
        self.sweep_timeout_factor: float | str = self.default_sweep_timeout_factor
        self.engine_polling_rate_hz: float | str = 0.0
        self._previous_engine_polling_rate_hz: float | None = None
        self._sweep_start_time: float = 0.0
        self._sweep_deadline: float = float("inf")
        self._sweep_limits: tuple[float, float] = (float("-inf"), float("inf"))
        self.ix = -1
        self.value = float("nan")
        self.readback: float = 0.0

    def _reset_iteration_state(self, initial_index: int = 0) -> None:
        """Reset the target and readback for a new sweep."""
        super()._reset_iteration_state(initial_index)
        self.value = float("nan")
        self.readback = 0.0

    def default_measure_condition_step(self):
        """Return an ``If`` command configured for this sweep's measure flag."""
        from stoner_measurement.plugins.command import IfCommand

        command = IfCommand(condition=f"{self.instance_name}.meas_flag")

        def _sync_condition(old_name: str, new_name: str) -> None:
            old_condition = f"{old_name}.meas_flag"
            if command.condition == old_condition:
                command.condition = f"{new_name}.meas_flag"

        if hasattr(self, "instance_name_changed"):
            self.instance_name_changed.connect(_sync_condition)
            command._measure_condition_parent_sync = _sync_condition
        return command

    @property
    def default_sweep_timeout_factor(self) -> float:
        """Return the default timeout factor for this plugin type.

        Returns:
            (float):
                Initial timeout multiplier applied to estimated sweep duration.
        """
        return max(0.1, float(self._default_sweep_timeout_factor))

    @property
    def sweep_rate_time_scale_seconds(self) -> float:
        """Return the time-scale factor used to convert rate-based durations.

        Returns:
            (float):
                Multiplicative factor converting ``distance / rate`` into
                seconds for this plugin's rate units.

        Notes:
            Typical values are ``60.0`` for rate units expressed per minute
            and ``1.0`` for rate units expressed per second.
        """
        return max(0.0, float(self._sweep_rate_time_scale_seconds))

    @property
    def plugin_type(self) -> str:
        """Short tag identifying this plugin as a state-sweep plugin.

        Returns:
            (str):
                Always ``"state_sweep"``.
        """
        return "state_sweep"

    @property
    def sweep_timeout(self) -> float:
        """Maximum allowed wall-clock sweep time in seconds.

        Computed as ``sweep_generator.estimated_duration() * sweep_timeout_factor``.
        Returns ``float("inf")`` when the generator cannot estimate its
        duration, effectively disabling the timeout.

        Returns:
            (float):
                Timeout in seconds, or ``inf`` if not calculable.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.sweep import MultiSegmentRampSweepGenerator
            >>> from stoner_measurement.plugins.state_sweep import SweepTimePlugin
            >>> p = SweepTimePlugin()
            >>> p.sweep_generator = MultiSegmentRampSweepGenerator(
            ...     start=0.0, segments=[(2.0, 1.0, True)], state_sweep=p, parent=p
            ... )
            >>> p.sweep_timeout_factor = 3.0
            >>> p.sweep_timeout
            540.3
        """
        return self.sweep_generator.estimated_duration() * self.eval_float(
            self.sweep_timeout_factor
        )

    # ------------------------------------------------------------------
    # JSON serialisation
    # ------------------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        """Serialise this plugin's configuration, including the sweep generator.

        Extends :meth:`~stoner_measurement.plugins.state.base.StatePlugin.to_json`
        with ``"sweep_generator"`` and ``"sweep_timeout_factor"`` keys.

        Returns:
            (dict[str, Any]):
                JSON-serialisable dictionary with all plugin keys.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_sweep import SweepTimePlugin
            >>> d = SweepTimePlugin().to_json()
            >>> d["type"]
            'state_sweep'
            >>> "sweep_generator" in d
            True
            >>> d["sweep_timeout_factor"]
            2.0
        """
        data = super().to_json()
        data["sweep_generator"] = self.sweep_generator.to_json()
        data["sweep_timeout_factor"] = self.sweep_timeout_factor
        data["engine_polling_rate_hz"] = self.engine_polling_rate_hz
        return data

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        """Restore the sweep generator and related settings from *data*.

        Args:
            data (dict[str, Any]):
                Serialised plugin dict as produced by :meth:`to_json`.
        """
        super()._restore_from_json(data)
        if "sweep_generator" in data:
            self.sweep_generator = BaseSweepGenerator.from_json(
                data["sweep_generator"], state_sweep=self, parent=self
            )
            self.sweep_generator_changed.emit()
        if "sweep_timeout_factor" in data:
            self.sweep_timeout_factor = data["sweep_timeout_factor"]
        if "engine_polling_rate_hz" in data:
            self.engine_polling_rate_hz = data["engine_polling_rate_hz"]

    # ------------------------------------------------------------------
    # Sweep generator management
    # ------------------------------------------------------------------

    def set_sweep_generator_class(self, cls: type[BaseSweepGenerator]) -> None:
        """Replace the active sweep generator with a new instance of *cls*.

        Args:
            cls (type[BaseSweepGenerator]):
                The sweep generator class to instantiate.
        """
        if isinstance(self.sweep_generator, cls):
            return
        self.sweep_generator = cls(state_sweep=self, parent=self)
        self.sweep_generator_changed.emit()

    # ------------------------------------------------------------------
    # Configuration tabs
    # ------------------------------------------------------------------

    def config_tabs(self, parent: QWidget | None = None) -> list[tuple[str, QWidget]]:
        """Return a fixed set of configuration tabs for this plugin.

        Returns:
            (list[tuple[str, QWidget]]):
                List of ``(tab_title, widget)`` pairs.
        """
        if self._cached_config_tabs is not None:
            return self._cached_config_tabs

        tabs: list[tuple[str, QWidget]] = [
            ("Sweep", _StateSweepPage(self)),
            ("Data", _StateSweepDataPage(self)),
        ]

        settings_widget: QWidget = self._plugin_config_tabs() or QWidget()
        tabs.append(("Settings", settings_widget))

        about_tab = self._make_about_tab()
        if about_tab is not None:
            tabs.append(about_tab)

        self._cached_config_tabs = tabs
        return self._cached_config_tabs

    def _plugin_config_tabs(self) -> QWidget | None:
        """Return the settings widget for the *Settings* tab, or ``None``."""
        return None

    @property
    def segment(self) -> int:
        """Return the current zero-based segment index for the active sweep point."""
        return int(self.stage)

    @segment.setter
    def segment(self, value: SupportsInt) -> None:
        """Set the current zero-based segment index."""
        self.stage = int(value)

    def declared_outputs(self) -> PluginOutputs:
        """Declare state outputs with the current sweep segment."""
        outputs = super().declared_outputs()
        outputs.values[f"{self.instance_name}:Segment"] = ScalarOutput(
            f"{self.instance_name}.segment"
        )
        return outputs

    # ------------------------------------------------------------------
    # Sweep iteration
    # ------------------------------------------------------------------

    @lifecycle_noop
    def configure(self) -> None:
        """Check generator settings without configuring hardware."""
        self.sweep_generator.configure()

    def _begin_sweep(self) -> None:
        """Reset the generator and record the sweep start time and deadline."""
        self._apply_sweep_engine_polling_rate()
        try:
            timeout = self.sweep_timeout
            self._sweep_limits = self.limits
            self._sweep_start_time = time.monotonic()
            self._sweep_deadline = self._sweep_start_time + timeout
            self.sweep_generator.reset()
            logger.debug(f"Begin sweep for {self.__class__} with {timeout=}")
        except Exception:
            self._end_sweep()
            raise

    def _apply_sweep_engine_polling_rate(self) -> None:
        """Save and temporarily replace an attached controller engine's polling rate."""
        engine_factory = getattr(self, "_engine", None)
        if not callable(engine_factory) or self._previous_engine_polling_rate_hz is not None:
            return
        engine = engine_factory()  # pylint: disable=not-callable
        setter = getattr(engine, "set_polling_rate", None)
        if not callable(setter):
            return
        requested_rate = self.eval_float(self.engine_polling_rate_hz)
        if requested_rate <= 0.0:
            return
        self._previous_engine_polling_rate_hz = float(engine.polling_rate_hz)
        setter(requested_rate)

    def _end_sweep(self) -> None:
        """Restore the controller engine polling rate saved at sweep entry."""
        previous = self._previous_engine_polling_rate_hz
        if previous is None:
            return
        self._previous_engine_polling_rate_hz = None
        engine_factory = getattr(self, "_engine", None)
        if callable(engine_factory):
            setter = getattr(
                engine_factory(),  # pylint: disable=not-callable
                "set_polling_rate",
                None,
            )
            if callable(setter):
                setter(previous)

    def __iter__(self) -> StateSweepPlugin:
        self._reset_iteration_state(-1)
        self._begin_sweep()
        return self

    def __next__(self) -> bool:
        """Advance by one point, checking timeout and limits.

        Returns:
            (bool):
                ``True`` if a new point was obtained; ``False`` when the
                generator is exhausted, a timeout is exceeded, or a value
                falls outside :attr:`limits`.  When ``False`` the loop should
                stop.  :attr:`state_error` is emitted on timeout or
                out-of-limits; :attr:`state_reached` is emitted on normal
                exhaustion.
        """
        engine_factory = getattr(self, "_engine", None)
        if callable(engine_factory):
            controller = engine_factory()  # pylint: disable=not-callable
            if hasattr(controller, "get_engine_state"):
                raise_for_controller_failure(
                    controller.get_engine_state(),
                    self.state_name,
                    getattr(self, "controller_id", None),
                )
        now = time.monotonic()
        if now > self._sweep_deadline:
            elapsed = now - self._sweep_start_time
            self.state_error.emit(
                f"Sweep timeout exceeded after {elapsed:.1f}s "
                f"(expected ≤{self._sweep_deadline - self._sweep_start_time:.1f}s)"
            )
            logger.error(
                f"Sweep timeout exceeded after {elapsed:.1f}s "
                f"(expected ≤{self._sweep_deadline - self._sweep_start_time:.1f}s)"
            )
            self.meas_flag = False
            return False

        try:
            self.ix, self.readback, self.stage, self.meas_flag = next(self.sweep_generator)
            logger.debug(f"Iterated sweep: {self.ix}:{self.readback}@{self.stage}")
        except StopIteration:
            self.state_reached.emit(float(self.readback))
            self.meas_flag = False
            logger.debug(f"Finished sweep at {self.readback}")
            return False

        lo, hi = self._sweep_limits
        if (not np.isinf(lo) and self.readback < lo) or (not np.isinf(hi) and self.readback > hi):
            self.state_error.emit(
                f"{self.state_name} value {self.readback:.4g} {self.units} "
                f"is outside limits [{lo}, {hi}]"
            )
            logger.error(
                f"{self.state_name} value {self.readback:.4g} {self.units} "
                f"is outside limits [{lo}, {hi}]"
            )
            self.meas_flag = False
            return False

        self.state_changed.emit(float(self.readback))
        return True

    def effective_poll_period_seconds(self, configured_seconds: float) -> float:
        """Return the minimum complete-loop period for the configured and engine rates."""
        period = max(0.0, float(configured_seconds))
        engine_factory = getattr(self, "_engine", None)
        if not callable(engine_factory):
            return period
        engine = engine_factory()  # pylint: disable=not-callable
        base_rate = getattr(engine, "polling_rate_hz", 0.0)
        rate = max(0.0, float(getattr(engine, "effective_polling_rate_hz", base_rate)))
        return max(period, 1.0 / rate) if rate > 0.0 else period

    # ------------------------------------------------------------------
    # Sub-sequence execution
    # ------------------------------------------------------------------

    def execute_sequence(self, sub_steps: list) -> None:
        """Connect, configure, and run *sub_steps* once per sweep point.

        The sweep generator supplies ``(ix, readback, stage, meas_flag)`` tuples.
        ``sub_steps`` are executed for every yielded point. ``meas_flag`` is
        retained on the plugin as point metadata for sub-steps and collection
        logic; it does not gate whether sub-steps run.

        Args:
            sub_steps (list):
                Ordered list of zero-argument callables to run at each sweep point.
        """
        self._reset_iteration_state(-1)
        self.connect()
        try:
            self.configure()
            logger.debug("Sweep starting")
            if self.clear_on_start:
                self.clear_data()
            self._begin_sweep()
            try:
                with self.sequence_hook_scope():
                    while next(self):
                        with self.point_hook_scope():
                            logger.debug("Iterated: running sub-sequence")
                            for sub_step in sub_steps:
                                sub_step()
            finally:
                self._end_sweep()
        finally:
            logger.debug("Disconnecting")
            self.disconnect()

    # ------------------------------------------------------------------
    # Abstract interface
    # ------------------------------------------------------------------

    @property
    @abstractmethod
    def state_name(self) -> str:
        """Human-readable name for the swept state."""

    @property
    @abstractmethod
    def units(self) -> str:
        """Physical units for the swept state."""

    # ------------------------------------------------------------------
    # Instrument hooks (NOP defaults)
    # ------------------------------------------------------------------

    def set_state(self, value: float) -> None:
        """Set the current state value (NOP default)."""

    def get_state(self) -> float:
        """Read the current state value.

        Returns:
            (float):
                Defaults to the most recent :attr:`readback`.
        """
        return float(self.readback)

    def read_sweep_sample(self, *, refresh: bool = False) -> tuple[float, datetime]:
        """Read a sweep value together with its UTC sample time.

        Keyword Parameters:
            refresh (bool): Request a new reading from a cache-backed controller.

        Returns:
            (tuple[float, datetime]): The measured value and its sample time.

        Controller-backed sweeps override this hook to enforce cache freshness
        and supply the timestamp from the same snapshot as the value.
        """
        del refresh
        return float(self.get_state()), datetime.now(tz=UTC)

    def _read_controller_sweep_sample(
        self,
        engine,
        extract: Callable[[Any], tuple[float, datetime] | None],
        *,
        refresh: bool,
    ) -> tuple[float, datetime]:
        """Reuse a recent controller sample or request and validate a new snapshot."""
        controller_id = getattr(self, "controller_id", None)
        if not refresh:
            state = engine.get_engine_state()
            raise_for_controller_failure(state, self.state_name, controller_id)
            sample = extract(state)
            if sample is not None and math.isfinite(sample[0]):
                age = (datetime.now(tz=UTC) - sample[1]).total_seconds()
                if age <= self._controller_readback_max_age:
                    return sample

        state = engine.read_controller_state()
        raise_for_controller_failure(
            state if state is not None else engine.get_engine_state(), self.state_name, controller_id
        )
        sample = None if state is None else extract(state)
        if sample is None or not math.isfinite(sample[0]):
            raise RuntimeError(f"No fresh reading is available for the {self.name} sweep.")
        return sample

    def _collected_state_value(self) -> float:
        """Use the mean of the opening and closing samples for a long point."""
        opened_at = self.sweep_generator.sampled_at
        opening = self.readback
        if opened_at is None:
            return opening
        age = (datetime.now(tz=UTC) - opened_at).total_seconds()
        if age <= _POINT_AVERAGING_AFTER_SECONDS:
            return opening

        closing, closed_at = self.read_sweep_sample(refresh=True)
        if closed_at <= opened_at or not math.isfinite(closing):
            raise RuntimeError(f"No newer reading is available for the {self.name} sweep point.")
        return opening * 0.5 + closing * 0.5

    def set_sweep_target(self, value: float) -> None:
        """Command a sweep target and publish it after the setter succeeds.

        Args:
            value (float): Evaluated target in :attr:`units`.
        """
        target = float(value)
        self.set_target(target)
        self.value = target

    def set_target(self, value: float) -> None:
        """Apply a target to the controller (NOP default)."""

    def set_rate(self, value: float) -> None:
        """Set the active sweep rate (NOP default)."""

    def set_sweep_rate(self, value: float) -> None:
        """Apply a generator-specified rate through the controller's rate hook."""
        self.set_rate(value)

    def is_at_target(self) -> bool:
        """Return whether the target is reached (always ``True`` by default)."""
        return True

    # ------------------------------------------------------------------
    # Code generation
    # ------------------------------------------------------------------

    def generate_action_code(
        self,
        indent: int,
        sub_steps: list,
        render_sub_step: Callable,
    ) -> list[str]:
        """Return action code lines for a ``while next(...)`` sweep loop.

        Args:
            indent (int):
                Number of four-space indentation levels.
            sub_steps (list):
                Raw sub-step descriptors from the sequence tree.
            render_sub_step (Callable):
                Callback ``(step, indent) -> list[str]`` provided by the engine.

        Returns:
            (list[str]):
                Lines implementing the sweep loop with nested sub-step bodies.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_sweep import SweepTimePlugin
            >>> p = SweepTimePlugin()
            >>> lines = p.generate_action_code(1, [], lambda s, i: [])
            >>> any("while next(" in line for line in lines)
            True
            >>> p.clear_on_start = True
            >>> lines2 = p.generate_action_code(1, [], lambda s, i: [])
            >>> any(".clear_data()" in line for line in lines2)
            True
            >>> any(".point_hook_scope()" in line for line in lines)
            True
        """
        prefix = "    " * indent
        loop_prefix = "    " * (indent + 1)
        body_prefix = "    " * (indent + 2)
        iteration_prefix = "    " * (indent + 3)
        point_prefix = "    " * (indent + 4)
        var_name = self.instance_name
        lines: list[str] = [f"{prefix}{var_name}._reset_iteration_state(-1)"]
        if self.clear_on_start:
            lines.append(f"{prefix}{var_name}.clear_data()")
        lines += [
            f"{prefix}{var_name}._begin_sweep()",
            f"{prefix}try:",
            f"{loop_prefix}with {var_name}.sequence_hook_scope():",
            f"{body_prefix}while next({var_name}):",
            f"{iteration_prefix}with {var_name}.point_hook_scope():",
            f"{point_prefix}wait_for_plot_ready()",
        ]
        for sub_step in sub_steps:
            lines.extend(render_sub_step(sub_step, indent + 4))
        lines.extend(
            [
                f"{prefix}finally:",
                f"{loop_prefix}{var_name}._end_sweep()",
            ]
        )
        lines.append("")
        return lines
