"""StateScanPlugin — abstract base class for discrete-step, ramp-to-target state control.

State-scan plugins command hardware to move to a target value and report when
the hardware has settled.  Examples include magnet power-supplies, temperature
controllers, motorised stages, and programmable voltage sources.

A :class:`StateScanPlugin` is the natural "axis" driven by a
:class:`~stoner_measurement.scan.base.BaseScanGenerator`: the generator yields
successive set-point values that are forwarded to :meth:`ramp_to`.
"""

from __future__ import annotations

import math
import time
from abc import abstractmethod
from collections.abc import Callable, Iterator
from typing import Any, ClassVar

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
from stoner_measurement.plugins.base_plugin import instance_name_validation_error
from stoner_measurement.plugins.state.base import StatePlugin
from stoner_measurement.plugins.state.output_selection import OutputSelectionTable
from stoner_measurement.qt_compat import pyqtSignal
from stoner_measurement.scan import (
    ArbitraryFunctionScanGenerator,
    BaseScanGenerator,
    FunctionScanGenerator,
    ListScanGenerator,
    RampScanGenerator,
    SteppedScanGenerator,
)
from stoner_measurement.ui.widgets import TimeIntervalSpinBox


class _StateScanTabContainer(QWidget):
    """Container that hosts the active scan generator's config widget for a state-scan plugin.

    The content is replaced automatically whenever the owning
    :class:`StateScanPlugin` emits :attr:`~StateScanPlugin.scan_generator_changed`.
    """

    def __init__(self, plugin: StateScanPlugin, parent: QWidget | None = None) -> None:
        """Initialise the container and bind it to *plugin*."""
        super().__init__(parent)
        self._plugin = plugin
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._content: QWidget | None = None
        self._refresh()
        plugin.scan_generator_changed.connect(self._refresh)

    def _refresh(self) -> None:
        """Replace the content widget with the current generator's config widget."""
        if self._content is not None:
            self.layout().removeWidget(self._content)
            self._content.hide()
            self._content.deleteLater()
            self._content = None
        self._content = self._plugin.scan_generator.config_widget(parent=self)
        self.layout().addWidget(self._content)
        self._content.show()


class _StateScanPage(QWidget):
    """Scan-generator configuration page for a state-scan plugin.

    Displays the instance-name editor, a scan-generator type selector, a
    horizontal rule, and the active generator's configuration widget.
    """

    def __init__(self, plugin: StateScanPlugin, parent: QWidget | None = None) -> None:
        """Initialise the scan page and bind it to *plugin*."""
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._build_header_section(plugin, layout)
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(separator)
        scan_container = _StateScanTabContainer(plugin, parent=self)
        layout.addWidget(scan_container)

    def _build_header_section(self, plugin: StateScanPlugin, layout: QVBoxLayout) -> None:
        """Build name and comment edits plus the optional generator combo."""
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

        if len(type(plugin)._scan_generator_classes) > 1:
            self._add_generator_combo(plugin, header_form)

        start_from_current_check = QCheckBox()
        start_from_current_check.setChecked(plugin.start_from_current_value)
        start_from_current_check.setToolTip(
            "For stepped scans, retain the first stage target and step size but "
            "begin at the current measured state instead of the configured start."
        )
        start_from_current_check.stateChanged.connect(
            lambda state: setattr(plugin, "start_from_current_value", bool(state))
        )
        header_form.addRow("Start from current value:", start_from_current_check)

        header_widget = QWidget()
        header_widget.setLayout(header_form)
        layout.addWidget(header_widget)

    def _add_generator_combo(self, plugin: StateScanPlugin, header_form: QFormLayout) -> None:
        """Add combo box for selecting generator type when multiple classes exist."""
        combo = QComboBox()
        for cls in type(plugin)._scan_generator_classes:
            combo.addItem(cls.display_name(), cls)
        current_idx = combo.findData(type(plugin.scan_generator))
        if current_idx >= 0:
            combo.setCurrentIndex(current_idx)

        def _on_type_changed(index: int) -> None:
            cls = combo.itemData(index)
            if cls is not None and not isinstance(plugin.scan_generator, cls):
                plugin.set_scan_generator_class(cls)

        def _sync_type_combo() -> None:
            current_cls = type(plugin.scan_generator)
            idx = combo.findData(current_cls)
            if idx >= 0 and combo.currentIndex() != idx:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)

        combo.currentIndexChanged.connect(_on_type_changed)
        plugin.scan_generator_changed.connect(_sync_type_combo)
        header_form.addRow("Generator type:", combo)


class _StateScanDataPage(QWidget):
    """Data-collection configuration page for a state-scan plugin."""

    def __init__(self, plugin: StateScanPlugin, parent: QWidget | None = None) -> None:
        """Initialise the data page and bind its controls to *plugin*."""
        super().__init__(parent)
        layout = QVBoxLayout(self)

        data_form = QFormLayout()

        collect_check = QCheckBox()
        collect_check.setChecked(plugin.collect_data)
        collect_check.setToolTip("Enable data collection at each iteration step.")

        clear_check = QCheckBox()
        clear_check.setChecked(plugin.clear_on_start)
        clear_check.setToolTip("Clear the collected data when the scan loop starts.")

        collect_filter_edit = QLineEdit(plugin.collect_filter)
        collect_filter_edit.setToolTip(
            "Python expression evaluated to decide whether to collect a data point. "
            f"Default: {plugin.instance_name}.meas_flag"
        )

        clear_filter_edit = QLineEdit(plugin.clear_filter)
        clear_filter_edit.setToolTip(
            "Python expression evaluated to decide whether to clear the data. Default: True"
        )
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

        def _apply_collect(state: int) -> None:
            plugin.collect_data = bool(state)

        def _apply_clear(state: int) -> None:
            plugin.clear_on_start = bool(state)

        def _apply_collect_filter() -> None:
            plugin.collect_filter = (
                collect_filter_edit.text().strip() or f"{plugin.instance_name}.meas_flag"
            )

        def _apply_clear_filter() -> None:
            plugin.clear_filter = clear_filter_edit.text().strip() or "True"

        collect_check.stateChanged.connect(_apply_collect)
        clear_check.stateChanged.connect(_apply_clear)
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


class StateScanPlugin(StatePlugin):
    """Abstract base class for plugins that control experimental state via discrete-step scanning.

    A :class:`StateScanPlugin` commands an instrument to move to a target
    value and monitors progress until the state has stabilised.  Subclasses
    must implement :attr:`name`, :attr:`state_name`, :attr:`units`,
    :meth:`set_state`, :meth:`get_state`, and :meth:`is_at_target`.

    Inheriting from :class:`~stoner_measurement.plugins.sequence.base.SequencePlugin`
    (via :class:`~stoner_measurement.plugins.state.base.StatePlugin`) means
    that a :class:`StateScanPlugin` item in the sequence tree may act as a
    branch node: other steps can be nested beneath it and executed at each
    set-point.

    The class provides:

    * **Instrument lifecycle** — :meth:`connect`, :meth:`configure`, and
      :meth:`disconnect` form the standard sequence-engine interface.  Default
      implementations are no-ops; override them in concrete plugins.
    * **Direct control** — :meth:`set_state` and :meth:`get_state` offer
      a low-level read/write interface to the underlying hardware.
    * **Blocking ramp helper** — :meth:`ramp_to` calls :meth:`set_state`,
      then polls :meth:`is_at_target` until settled or a timeout is reached,
      emitting :attr:`state_changed` at each poll and :attr:`state_reached`
      on success.
    * **Safety limits** — :attr:`limits` defines the allowed set-point range;
      :meth:`ramp_to` will emit :attr:`state_error` rather than commanding an
      out-of-range value.
    * **Scan generator** — :attr:`scan_generator` holds the active
      :class:`~stoner_measurement.scan.BaseScanGenerator` instance.
    * **Data collection** — inherited from
      :class:`~stoner_measurement.plugins.state.base.StatePlugin`.

    Attributes:
        value (float):
            Requested set-point yielded by the scan generator.
        readback (float):
            State captured at the end of the point's ramp, in :attr:`units`.
            Available to child steps. Defaults to :attr:`value` when the scan
            has no separate readback.
        settle_timeout_minutes (float | str):
            Stability allowance in minutes, or an expression evaluated at
            each point. Added to the estimated transition time when available.
            The default is one minute.
            Magnet and temperature scans default to 20 minutes.
            The Stability timeout editor on the Settings tab also accepts
            explicit units such as ``90 s`` or ``1.5 min``.
        timed_out (bool):
            Whether the latest target wait expired before settling.
        _scan_generator_class (type[BaseScanGenerator]):
            Default scan generator class instantiated in :meth:`__init__`.
        _scan_generator_classes (list[type[BaseScanGenerator]]):
            Ordered list of scan generator classes offered in the config tab.
        scan_generator (BaseScanGenerator):
            Active scan generator instance.
        scan_generator_changed (pyqtSignal):
            Emitted after :attr:`scan_generator` is replaced.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        >>> from qtpy.QtWidgets import QApplication
        >>> _ = QApplication.instance() or QApplication([])
        >>> from stoner_measurement.plugins.state_scan import StateScanPlugin
        >>> class _DummyState(StateScanPlugin):
        ...     @property
        ...     def name(self): return "DummyState"
        ...     @property
        ...     def state_name(self): return "Voltage"
        ...     @property
        ...     def units(self): return "V"
        ...     def set_state(self, value): self._v = value
        ...     def get_state(self): return getattr(self, "_v", 0.0)
        ...     def is_at_target(self): return True
        >>> p = _DummyState()
        >>> p.plugin_type
        'state_scan'
        >>> p.limits
        (-inf, inf)
        >>> p.settle_timeout
        60.0
        >>> from stoner_measurement.scan import FunctionScanGenerator
        >>> isinstance(p.scan_generator, FunctionScanGenerator)
        True
    """

    _scan_generator_class: ClassVar[type[BaseScanGenerator]] = FunctionScanGenerator
    _scan_generator_classes: ClassVar[list[type[BaseScanGenerator]]] = [
        FunctionScanGenerator,
        SteppedScanGenerator,
        ListScanGenerator,
        RampScanGenerator,
        ArbitraryFunctionScanGenerator,
    ]

    scan_generator_changed = pyqtSignal()
    _default_settle_timeout_minutes: ClassVar[float] = 1.0

    def __init__(self, parent: QObject | None = None) -> None:
        """Initialise the Qt object hierarchy and create the built-in scan generator."""
        super().__init__(parent)
        self.timed_out: bool = False
        self._readback: float | None = None
        self.settle_timeout_minutes: float | str = self._default_settle_timeout_minutes
        self.scan_generator: BaseScanGenerator = self._scan_generator_class(parent=self)

    @property
    def readback(self) -> float:
        """Return the latest scan-point snapshot, or the set-point if unavailable."""
        return float(self.value if self._readback is None else self._readback)

    def _reset_iteration_state(self, initial_index: int = 0) -> None:
        """Reset the readback together with the other scan-point metadata."""
        super()._reset_iteration_state(initial_index)
        self._readback = None

    def default_measure_condition_step(self):
        """Return an ``If`` command configured for this scan's measure flag."""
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
    def plugin_type(self) -> str:
        """Short tag identifying this plugin as a state-scan controller.

        Returns:
            (str):
                Always ``"state_scan"``.
        """
        return "state_scan"

    # ------------------------------------------------------------------
    # JSON serialisation
    # ------------------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        """Serialise this plugin's configuration, including the scan generator.

        Extends :meth:`~stoner_measurement.plugins.state.base.StatePlugin.to_json`
        with a ``"scan_generator"`` key.

        Returns:
            (dict[str, Any]):
                JSON-serialisable dictionary with all plugin keys.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> plugin = CounterPlugin()
            >>> d = plugin.to_json()
            >>> d["type"]
            'state_scan'
            >>> "scan_generator" in d
            True
            >>> d["collect_data"]
            True
            >>> d["clear_on_start"]
            True
        """
        data = super().to_json()
        data["scan_generator"] = self.scan_generator.to_json()
        data["settle_timeout_minutes"] = self.settle_timeout_minutes
        return data

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        """Restore the scan generator and data-collection settings from *data*.

        Args:
            data (dict[str, Any]):
                Serialised plugin dict as produced by :meth:`to_json`.
        """
        super()._restore_from_json(data)
        value = data.get("settle_timeout_minutes", self.settle_timeout_minutes)
        if isinstance(value, (int, float, str)):
            self.settle_timeout_minutes = value
        if "scan_generator" in data:
            gen = BaseScanGenerator.from_json(data["scan_generator"], parent=self)
            self.scan_generator = gen
            self.scan_generator_changed.emit()

    # ------------------------------------------------------------------
    # Scan generator management
    # ------------------------------------------------------------------

    def set_scan_generator_class(self, cls: type[BaseScanGenerator]) -> None:
        """Replace the active scan generator with a new instance of *cls*.

        If the current generator is already an instance of *cls* this method
        does nothing.  Otherwise a new instance is created, assigned to
        :attr:`scan_generator`, and :attr:`scan_generator_changed` is emitted.

        Args:
            cls (type[BaseScanGenerator]):
                The scan generator class to instantiate.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> plugin = CounterPlugin()
            >>> from stoner_measurement.scan import SteppedScanGenerator
            >>> plugin.set_scan_generator_class(SteppedScanGenerator)
            >>> isinstance(plugin.scan_generator, SteppedScanGenerator)
            True
        """
        if isinstance(self.scan_generator, cls):
            return
        self.scan_generator = cls(parent=self)
        self.scan_generator_changed.emit()

    def scan_points(self) -> Iterator[tuple[int, float, bool, int]]:
        """Return scan points, optionally rebasing a stepped scan on the live state."""
        generator = self.scan_generator
        if not self.start_from_current_value or not isinstance(generator, SteppedScanGenerator):
            return iter(generator)

        configured_stages = generator.stages
        runtime_generator = SteppedScanGenerator(
            start=float(self.get_state()),
            parent=self,
        )
        runtime_generator.units = generator.units
        if configured_stages:
            first_target, first_step, _first_count, first_measure = configured_stages[0]
            runtime_stages = [(first_target, first_step, first_measure)]
            runtime_stages.extend(configured_stages[1:])
            runtime_generator.stages = runtime_stages
        return iter(runtime_generator)

    # ------------------------------------------------------------------
    # Configuration tabs
    # ------------------------------------------------------------------

    def config_tabs(self, parent: QWidget | None = None) -> list[tuple[str, QWidget]]:
        """Return a fixed set of configuration tabs for this plugin.

        Returns *Scan*, *Data*, and *Settings* tabs, plus an optional *About* tab.
        Widgets are created once and cached.

        Keyword Parameters:
            parent (QWidget | None):
                Ignored after the first call; widgets are cached.

        Returns:
            (list[tuple[str, QWidget]]):
                List of ``(tab_title, widget)`` pairs.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> plugin = CounterPlugin()
            >>> tabs = plugin.config_tabs()
            >>> tabs[0][0]
            'Scan'
            >>> tabs[1][0]
            'Data'
            >>> tabs[2][0]
            'Settings'
        """
        if self._cached_config_tabs is not None:
            return self._cached_config_tabs

        tabs: list[tuple[str, QWidget]] = [
            ("Scan", _StateScanPage(self)),
            ("Data", _StateScanDataPage(self)),
        ]

        settings_widget = self._settings_page(self._plugin_config_tabs())
        tabs.append(("Settings", settings_widget))

        about_tab = self._make_about_tab()
        if about_tab is not None:
            tabs.append(about_tab)

        self._cached_config_tabs = tabs
        return self._cached_config_tabs

    def _settings_page(self, plugin_settings: QWidget | None) -> QWidget:
        """Wrap plugin-specific controls with the shared per-point timeout."""
        settings_widget = QWidget()
        settings_layout = QVBoxLayout(settings_widget)
        timeout_form = QFormLayout()
        timeout_spin = TimeIntervalSpinBox(settings_widget, suffix="min", allow_expressions=True)
        timeout_spin.setObjectName("scan_settle_timeout_minutes")
        timeout_spin.setOpts(bounds=(0.1, 1.0e6), decimals=3, step=1.0)
        timeout_spin.setValue(self.settle_timeout_minutes)
        timeout_spin.setToolTip(
            "Time allowed to settle, added to the estimated transition time when available. "
            "Enter an interval such as 90 s or 1.5 min. "
            "Bare numbers and per-point expression results are in minutes."
        )

        def apply_timeout(value: float | str) -> None:
            self.settle_timeout_minutes = value if isinstance(value, str) else timeout_spin.minutes

        timeout_spin.valueChanged.connect(apply_timeout)
        timeout_form.addRow("Stability timeout:", timeout_spin)
        self._add_scan_settings_rows(timeout_form)
        settings_layout.addLayout(timeout_form)
        if plugin_settings is not None:
            settings_layout.addWidget(plugin_settings, 0, Qt.AlignmentFlag.AlignTop)
        settings_layout.addStretch()
        return settings_widget

    def _add_scan_settings_rows(self, _form: QFormLayout) -> None:
        """Allow subclasses to add controls beside the stability timeout."""

    def _plugin_config_tabs(self) -> QWidget | None:
        """Return the settings widget for the *Settings* tab, or ``None``.

        Override in a subclass to provide plugin-specific settings.

        Returns:
            (QWidget | None):
                The settings widget, or ``None`` for a blank tab.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import CounterPlugin
            >>> CounterPlugin()._plugin_config_tabs() is None
            True
        """
        return None

    # ------------------------------------------------------------------
    # Sub-sequence execution
    # ------------------------------------------------------------------

    def execute_sequence(self, sub_steps: list) -> None:
        """Connect, configure, iterate over the scan, run *sub_steps*, then disconnect.

        Args:
            sub_steps (list):
                Ordered list of zero-argument callables.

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
            >>> from stoner_measurement.scan import SteppedScanGenerator
            >>> p = _S()
            >>> p.scan_generator = SteppedScanGenerator(start=0.0, stages=[(2.0, 1.0, True)])
            >>> visited = []
            >>> p.execute_sequence([lambda: visited.append(p.get_state())])
            >>> visited
            [0.0, 1.0, 2.0]
        """
        self._reset_iteration_state()
        self.connect()
        self.configure()
        try:
            with self.sequence_hook_scope():
                if self.clear_on_start:
                    self.clear_data()
                for self.ix, self.value, self.meas_flag, self.stage in self.scan_points():
                    with self.point_hook_scope():
                        if self._ramp_to_scan_point() is False:
                            continue
                        for sub_step in sub_steps:
                            sub_step()
        finally:
            self.disconnect()

    # ------------------------------------------------------------------
    # Instrument API
    # ------------------------------------------------------------------

    @abstractmethod
    def set_state(self, value: float) -> None:
        """Command the hardware to move towards *value*.

        Args:
            value (float):
                Target set-point in the units of :attr:`units`.
        """

    @abstractmethod
    def get_state(self) -> float:
        """Return the current measured value of the controlled quantity.

        Scans without a separate measurement return the current set-point.

        Returns:
            (float):
                Present value in the units of :attr:`units`.
        """

    @abstractmethod
    def is_at_target(self) -> bool:
        """Return ``True`` when the hardware has settled at the commanded target.

        Returns:
            (bool):
                ``True`` if settled; ``False`` while ramping or settling.
        """

    @property
    def settle_timeout(self) -> float:
        """Resolve the per-point stability allowance from the setting in minutes.

        Returns:
            (float):
                Allowance in seconds, with a minimum of six seconds. Defaults to
                60 seconds, or 20 minutes for magnet and temperature scans.
        """
        minutes = self.eval_float(self.settle_timeout_minutes)
        if not math.isfinite(minutes):
            raise ValueError("Stability timeout must be finite.")
        return 60.0 * max(0.1, minutes)

    def _estimate_transition_seconds(self, controller, value: float, **options: Any) -> float | None:
        """Use the controller's optional transition estimate for the requested target."""
        estimate = getattr(controller, "estimate_transition_seconds", None)
        return estimate(value, **options) if callable(estimate) else None

    def ramp_to(self, value: float, poll_interval: float = 0.5) -> None:
        """Command hardware to *value* and block until settled or timed out.

        Validates *value* against :attr:`limits`, calls :meth:`set_state`, then
        polls :meth:`is_at_target`. The wait allows the estimated transition
        time when available, plus :attr:`settle_timeout`. The scan emits
        :attr:`state_changed` at each poll and :attr:`state_reached` on success.
        Out-of-range targets and timeouts emit :attr:`state_error`. With timeout
        skipping enabled, a timeout is logged as a warning.

        Args:
            value (float):
                Target set-point in the units of :attr:`units`.

        Keyword Parameters:
            poll_interval (float):
                Seconds between successive :meth:`is_at_target` polls;
                default ``0.5``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.state_scan import StateScanPlugin
            >>> class _InstantState(StateScanPlugin):
            ...     @property
            ...     def name(self): return "Instant"
            ...     @property
            ...     def state_name(self): return "X"
            ...     @property
            ...     def units(self): return "au"
            ...     def set_state(self, v): self._v = v
            ...     def get_state(self): return getattr(self, "_v", 0.0)
            ...     def is_at_target(self): return True
            >>> reached = []
            >>> p = _InstantState()
            >>> _ = p.state_reached.connect(lambda v: reached.append(v))
            >>> p.ramp_to(1.0, poll_interval=0.0)
            >>> reached
            [1.0]
        """
        self.timed_out = False
        self._readback = float(self.value)
        lo, hi = self.limits
        if (math.isfinite(lo) and value < lo) or (math.isfinite(hi) and value > hi):
            self.state_error.emit(f"Target {value} is outside limits [{lo}, {hi}]")
            return

        self.set_state(value)
        timeout = self.settle_timeout
        deadline = time.monotonic() + timeout
        engine_factory = getattr(self, "_engine", None)
        # The runtime guard handles absent/non-callable providers; Astroid cannot narrow this attribute.
        controller = engine_factory() if callable(engine_factory) else None  # pylint: disable=not-callable
        owner = getattr(controller, "_service", None) or controller
        updates = getattr(owner, "_state_updates", None)
        if updates is not None:
            controller.read_controller_state()
        transition = self._estimate_transition_seconds(controller, value)
        if transition is not None and math.isfinite(transition) and transition > 0.0:
            timeout += transition
            deadline = time.monotonic() + timeout
        revision = updates.revision if updates is not None else None
        while True:
            if controller is not None and hasattr(controller, "get_engine_state"):
                raise_for_controller_failure(
                    controller.get_engine_state(),
                    self.state_name,
                    getattr(self, "controller_id", None),
                )
            if self.is_at_target():
                break
            reading = self.get_state()
            self.state_changed.emit(reading)
            if time.monotonic() > deadline:
                self.timed_out = True
                self._readback = reading
                self._report_stability_timeout(value, timeout)
                return
            interval = min(poll_interval, max(0.0, deadline - time.monotonic()))
            thread = getattr(self.sequence_engine, "_thread", None)
            stop_event = getattr(thread, "_stop_event", None)
            if stop_event is not None and stop_event.is_set():
                return
            if updates is not None:
                if not updates.wait(revision, interval, stop_event):
                    if stop_event is not None and stop_event.is_set():
                        return
                    controller.read_controller_state()
                revision = updates.revision
            else:
                time.sleep(interval)
        self._readback = self.get_state()
        self.state_reached.emit(self.readback)

    def _should_skip_unstable_point(self) -> bool:
        """Return whether the current point should be skipped after a timeout."""
        return False

    def _report_stability_timeout(self, value: float, timeout: float) -> None:
        """Report a timed-out ramp according to the point's skip policy."""
        if self._should_skip_unstable_point():
            self.log.warning(
                "%s skipped setpoint %g %s after %g s without stability",
                self.instance_name,
                value,
                self.units,
                timeout,
            )
        else:
            self.state_error.emit(f"Timeout after {timeout}s waiting for state to reach {value}")

    def _ramp_to_scan_point(self) -> bool:
        """Ramp, publish the readback and return whether to run the point's steps."""
        self._readback = None
        self.ramp_to(float(self.value))
        if self._should_skip_unstable_point():
            self.meas_flag = False
            return False
        if self._readback is None:
            # A custom ramp may bypass the base class's final reading.
            self._readback = self.get_state()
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
        """Return action code lines for a scan loop over :attr:`scan_generator`.

        Args:
            indent (int):
                Number of four-space indentation levels.
            sub_steps (list):
                Raw sub-step descriptors from the sequence tree.
            render_sub_step (Callable):
                Callback ``(step, indent) -> list[str]`` provided by the engine.

        Returns:
            (list[str]):
                Lines implementing the scan loop with nested sub-step bodies.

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
            ...     def set_state(self, v): pass
            ...     def get_state(self): return 0.0
            ...     def is_at_target(self): return True
            >>> p = _S()
            >>> lines = p.generate_action_code(1, [], lambda s, i: [])
            >>> any("for s.ix, s.value, s.meas_flag, s.stage in s.scan_points():" in line for line in lines)
            True
            >>> p.clear_on_start = True
            >>> lines2 = p.generate_action_code(1, [], lambda s, i: [])
            >>> any("s.clear_data()" in line for line in lines2)
            True
            >>> any("s.point_hook_scope()" in line for line in lines)
            True
        """
        prefix = "    " * indent
        sequence_prefix = "    " * (indent + 1)
        loop_prefix = "    " * (indent + 2)
        point_prefix = "    " * (indent + 3)
        var_name = self.instance_name
        lines: list[str] = [
            f"{prefix}with {var_name}.sequence_hook_scope():",
            f"{sequence_prefix}{var_name}._reset_iteration_state()",
        ]
        if self.clear_on_start:
            lines.append(f"{sequence_prefix}{var_name}.clear_data()")
        lines += [
            (
                f"{sequence_prefix}for {var_name}.ix, {var_name}.value, {var_name}.meas_flag, "
                f"{var_name}.stage in {var_name}.scan_points():"
            ),
            f"{loop_prefix}with {var_name}.point_hook_scope():",
            f"{point_prefix}wait_for_plot_ready()",
            f"{point_prefix}if {var_name}._ramp_to_scan_point() is False:",
            f"{point_prefix}    continue",
            (
                f'{point_prefix}log.debug("%s: %.4g %s", '
                f"{self.state_name!r}, {var_name}.readback, {self.units!r})"
            ),
        ]
        for sub_step in sub_steps:
            lines.extend(render_sub_step(sub_step, indent + 3))
        lines.append("")
        return lines
