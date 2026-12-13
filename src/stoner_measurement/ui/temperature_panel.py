"""Non-blocking temperature controller panel window.

Provides :class:`TemperatureControlPanel`, a non-modal :class:`~PyQt6.QtWidgets.QWidget`
window that lets the user configure and monitor a temperature controller through
the :class:`~stoner_measurement.temperature_control.engine.TemperatureControllerEngine`
singleton.

The panel has five sections arranged in a :class:`~PyQt6.QtWidgets.QTabWidget`:

* **Connection** — driver type, transport type, address, Connect/Disconnect.
* **Control** — setpoint, mode, ramp, PID, needle valve per loop.
* **Stability** — tolerance, window, minimum rate-of-change settings.
* **Zone Table** — read/edit/write the zone PID/heater-range/ramp-rate table;
  only enabled when the connected driver advertises ``has_zone = True``.
* **Chart** — live scrolling pyqtgraph plot of temperatures, setpoints,
  heater output, and needle valve.

A status bar at the bottom shows the last-updated timestamp, engine status,
and at-setpoint/stable boolean indicators.

Closing the window only hides it; the engine keeps running.
"""

from __future__ import annotations

import json
import logging
from dataclasses import fields
from datetime import UTC, datetime
from functools import wraps

import numpy as np
import pyqtgraph as pg
from qtpy.QtCore import QSettings, Qt
from qtpy.QtGui import QColor, QIcon, QPixmap
from qtpy.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from stoner_measurement.core.sequence_engine import SequenceEngine
from stoner_measurement.instruments.driver_manager import InstrumentDriverManager
from stoner_measurement.instruments.temperature_controller import (
    ControllerCapabilities,
    ControlMode,
    InputChannelSettings,
    ZoneEntry,
)
from stoner_measurement.qt_compat import pyqtSlot
from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
from stoner_measurement.temperature_control.references import LoopRef, loop_ref
from stoner_measurement.temperature_control.types import (
    EngineStatus,
    StabilityBand,
    StabilityConfig,
    TemperatureEngineState,
)
from stoner_measurement.ui.chart_trace_controls import ChartTraceControls
from stoner_measurement.ui.font_aware_tabs import FontAwareTabWidget
from stoner_measurement.ui.icons import make_temperature_icon
from stoner_measurement.ui.plot_widget import PlotWidget, configure_chart_legend
from stoner_measurement.ui.temperature_connection import (
    TemperatureConnectionGroup,
    TemperatureConnectionMixin,
)
from stoner_measurement.ui.temperature_tasks import invalidate_request, read_session, tasks_for
from stoner_measurement.ui.theme import (
    colour,
    disabled_tab_stylesheet,
)
from stoner_measurement.ui.time_utils import format_local_time
from stoner_measurement.ui.widgets import (
    PercentSliderWidget,
    SISpinBox,
    TimeIntervalSpinBox,
    VisaResourceStatus,
    restore_connection_address,
)
from stoner_measurement.ui.widgets.make_safe_button import MakeSafeButton
from stoner_measurement.ui.window_activation import show_window_in_front

logger = logging.getLogger(__name__)

#: Colours assigned to successive temperature channels on the chart.
_CHANNEL_COLOURS = [
    QColor(colour("trace_blue")),
    QColor(colour("trace_orange")),
    QColor(colour("trace_green")),
    QColor(colour("trace_red")),
    QColor(colour("trace_purple")),
]

#: Colour for setpoint trace lines.
_SETPOINT_COLOUR = QColor(colour("setpoint_trace"))

#: Colour for heater output trace.
_HEATER_COLOUR = QColor(colour("trace_brown"))

#: Colour for needle valve trace.
_NEEDLE_COLOUR = QColor(colour("trace_teal"))

#: Available chart duration options (minutes, label).
_CHART_DURATIONS: list[tuple[int, str]] = [
    (5, "5 min"),
    (10, "10 min"),
    (30, "30 min"),
    (60, "60 min"),
]

#: Status indicator colours.
_STATUS_COLOURS: dict[EngineStatus, str] = {
    EngineStatus.STOPPED: "#888888",
    EngineStatus.DISCONNECTED: "#cc4444",
    EngineStatus.CONNECTED: "#cc8800",
    EngineStatus.POLLING: "#44aa44",
    EngineStatus.ERROR: "#cc0000",
}

_SETTINGS_ORGANISATION = "University of Leeds"
_SETTINGS_APPLICATION = "Stoner Measurement"


def _colour_dot(colour: str, size: int = 12) -> str:
    """Return an HTML span rendering a filled coloured circle for use in labels.

    Args:
        colour (str):
            CSS colour string.

    Keyword Parameters:
        size (int):
            Circle diameter in pixels.  Defaults to ``12``.

    Returns:
        (str):
            HTML string for a coloured dot.
    """
    return (
        f'<span style="display:inline-block;width:{size}px;height:{size}px;'
        f"border-radius:{size // 2}px;background:{colour};\"></span>"
    )


def _panel_settings() -> QSettings:
    """Return the application settings store used by this panel."""
    return QSettings(_SETTINGS_ORGANISATION, _SETTINGS_APPLICATION)


def _report_hardware_error(action):
    """Present hardware failures at the Qt action boundary without swallowing engine errors."""
    @wraps(action)
    def invoke(self, *args, **kwargs):
        try:
            return action(self, *args, **kwargs)
        except Exception as error:
            logger.exception("Temperature panel operation failed")
            QMessageBox.warning(self, "Temperature controller", str(error))
            return None
    return invoke


class TemperatureControlPanel(TemperatureConnectionMixin, QWidget):
    """Non-blocking window for temperature controller configuration and monitoring.

    Opens from the *Temperature* menu or toolbar button.  Communicates
    exclusively through the :class:`~stoner_measurement.temperature_control.engine.TemperatureControllerEngine`
    singleton — never talking to instrument hardware directly.

    Opening the window a second time raises the existing instance rather than
    creating a new one (call :meth:`show_and_raise`).

    Closing the window hides it; the engine keeps running.

    Args:
        parent (QWidget | None):
            Optional Qt parent widget.

    Examples:
        >>> from qtpy.QtWidgets import QApplication
        >>> _ = QApplication.instance() or QApplication([])
        >>> from stoner_measurement.ui.temperature_panel import TemperatureControlPanel
        >>> panel = TemperatureControlPanel()
        >>> panel.windowTitle()
        'Temperature Control'
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        sequence_engine: SequenceEngine | None = None,
        engine: TemperatureControllerEngine | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Temperature Control")
        self.setMinimumSize(700, 560)
        self.setWindowIcon(make_temperature_icon())
        self.setWindowFlags(Qt.WindowType.Window)

        self._engine = engine if engine is not None else TemperatureControllerEngine.instance()
        self._sequence_engine = sequence_engine
        self._service = self._engine
        self._slot = "primary"
        self._stability_engine = self._engine
        self._driver_manager = InstrumentDriverManager()
        self._driver_manager.discover()

        # Chart data buffers — timestamps (seconds since epoch) and values.
        self._chart_times: dict[str, list[float]] = {}
        self._chart_values: dict[str, list[float]] = {}
        self._chart_curves: dict[str, pg.PlotDataItem] = {}

        self._chart_duration_min: int = _CHART_DURATIONS[0][0]
        self._rate_source_channel: str | None = None
        self._legend_items: dict[str, QTreeWidgetItem] = {}

        # Current capabilities (populated after connection).
        self._capabilities = None
        self._secondary_cryogen = None
        self._synced_drivers = {}
        self._input_settings_loaded = set()
        self._zone_target = None
        self._zone_loaded = None
        self._syncing_connection = False
        self._loading_settings = False
        self._allow_exit_close = False

        self._build_ui()
        self._tabs.currentChanged.connect(self._load_visible_settings)
        self._input_tabs.currentChanged.connect(lambda _index: self._load_visible_settings(self._tabs.currentIndex()))
        self._load_connection_preferences()
        self._connect_engine_signals()

        initial_height = max(self.minimumHeight(), self.sizeHint().height())
        self.resize(round(initial_height * 1.618), initial_height)

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def show_and_raise(self) -> None:
        """Show the panel and bring it to the front.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.ui.temperature_panel import TemperatureControlPanel
            >>> panel = TemperatureControlPanel()
            >>> panel.show_and_raise()
            >>> panel.isVisible()
            True
        """
        show_window_in_front(self)

    # ------------------------------------------------------------------
    # QWidget overrides
    # ------------------------------------------------------------------

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """Hide the window instead of destroying it.

        The engine continues running when the panel is closed.
        """
        if self._allow_exit_close:
            logger.info("Closing temperature control panel during application shutdown.")
            self._chart_widget.close()
            super().closeEvent(event)
            return
        event.ignore()
        self.hide()

    def showEvent(self, event) -> None:  # type: ignore[override]
        """Refresh the UI from any existing engine connection when shown."""
        super().showEvent(event)
        self._sync_existing_connection_state()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """Build all UI sections and assemble the tab widget."""
        self._tabs = FontAwareTabWidget(self)
        self._tabs.setStyleSheet(disabled_tab_stylesheet())

        self._tabs.addTab(self._build_connection_tab(), "Connection")
        self._tabs.addTab(self._build_control_tab(), "Control")
        self._tabs.addTab(self._build_stability_tab(), "Stability")
        self._zone_tab_index = self._tabs.count()
        self._tabs.addTab(self._build_zone_tab(), "Zone Table")
        self._tabs.setTabEnabled(self._zone_tab_index, False)
        self._input_settings_tab_index = self._tabs.count()
        self._tabs.addTab(self._build_input_settings_tab(), "Input Settings")
        self._tabs.setTabEnabled(self._input_settings_tab_index, False)
        self._tabs.addTab(self._build_chart_tab(), "Chart")

        status_bar = self._build_status_bar()

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 4)
        root.setSpacing(4)
        root.addWidget(self._tabs)
        root.addWidget(status_bar)
        root.addLayout(self._build_hide_button_row())
        self.setLayout(root)

    def _build_hide_button_row(self) -> QHBoxLayout:
        """Build the bottom-right Hide button row."""
        row = QHBoxLayout()
        row.addStretch()
        self._btn_hide = QPushButton("Hide")
        self._btn_hide.setToolTip("Hide this panel")
        self._btn_hide.clicked.connect(self.hide)
        row.addWidget(self._btn_hide)
        return row

    # --- Connection tab ---

    def _build_connection_tab(self) -> QWidget:
        """Show per-controller connection tabs above the shared settings."""
        primary = QWidget()
        primary_layout = QVBoxLayout(primary)
        primary_layout.addWidget(self._build_connection_form())
        self._primary_connection_status = QLabel()
        primary_layout.addWidget(self._primary_connection_status)
        primary_layout.addStretch()

        secondary = QWidget()
        secondary_layout = QVBoxLayout(secondary)
        self._secondary_enabled = QCheckBox("Enable secondary controller")
        self._secondary_enabled.setChecked(self._engine.controller_enabled("secondary"))
        secondary_layout.addWidget(self._secondary_enabled)
        self._secondary_connection = TemperatureConnectionGroup(
            self._engine, "secondary", self._driver_manager
        )
        self._secondary_connection.setEnabled(self._secondary_enabled.isChecked())
        self._secondary_enabled.toggled.connect(self._set_secondary_enabled)
        secondary_layout.addWidget(self._secondary_connection)
        secondary_layout.addStretch()

        self._connection_tabs = FontAwareTabWidget()
        for title, page in (("Primary", primary), ("Secondary", secondary)):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self._connection_tabs.addTab(scroll, title)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._connection_tabs, 1)
        self._polling_rate_spin = SISpinBox()
        self._polling_rate_spin.setOpts(bounds=(0, 10), suffix="Hz", decimals=1)
        self._polling_rate_spin.setValue(self._engine.polling_rate_hz)
        self._polling_rate_spin.sigValueChanged.connect(lambda spin: self._engine.set_polling_rate(spin.value()))
        polling_label = QLabel("Shared polling rate (0 disables):")
        polling_label.setBuddy(self._polling_rate_spin)
        self._btn_save_configuration = QPushButton("Save Settings to YAML")
        self._btn_save_configuration.clicked.connect(self._on_save_configuration)
        shared_settings = QHBoxLayout()
        shared_settings.setContentsMargins(8, 0, 8, 0)
        shared_settings.addWidget(polling_label)
        shared_settings.addWidget(self._polling_rate_spin)
        shared_settings.addStretch()
        shared_settings.addWidget(self._btn_save_configuration)
        layout.addLayout(shared_settings)
        return content

    def _set_secondary_enabled(self, enabled):
        engine = self._engine
        session = engine.controller("secondary")
        self._secondary_enabled.setEnabled(False)

        def done(_result):
            self._secondary_enabled.setEnabled(True)
            self._secondary_connection.setEnabled(enabled)

        def failed(error):
            self._secondary_enabled.setEnabled(True)
            self._secondary_enabled.blockSignals(True)
            self._secondary_enabled.setChecked(not enabled)
            self._secondary_enabled.blockSignals(False)
            QMessageBox.warning(self, "Secondary controller", str(error))

        tasks_for(engine).submit(self, "secondary-enabled", session,
                                 lambda: engine.set_controller_enabled("secondary", enabled),
                                 done, failed, lifecycle=True)

    # --- Control tab ---

    def _build_control_tab(self) -> QWidget:
        """Build the Control tab widget.

        Returns:
            (QWidget):
                The assembled control tab.
        """
        self._control_widget = QWidget()
        self._control_layout = QVBoxLayout(self._control_widget)
        self._loop_container = QWidget()
        self._loop_layout = QHBoxLayout(self._loop_container)
        self._loop_layout.setContentsMargins(0, 0, 0, 0)
        self._loop_layout.setSpacing(6)
        self._control_layout.addWidget(self._loop_container)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._control_widget)
        wrapper = QWidget()
        outer = QVBoxLayout(wrapper)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        # Loop groups are populated dynamically after connection.
        self._loop_groups: dict[int, _LoopControlGroup] = {}
        # Needle valve row (shown only for cryogen instruments).
        self._needle_group = QGroupBox("Needle Valve / Gas Flow")
        needle_form = QFormLayout(self._needle_group)
        self._needle_spin = PercentSliderWidget()
        self._needle_spin.setToolTip("Needle valve / gas flow position (0–100 %)")
        self._needle_apply_btn = QPushButton("Apply")
        self._needle_apply_btn.clicked.connect(self._on_apply_needle)
        self._needle_read_btn = QPushButton("Read")
        self._needle_read_btn.setToolTip("Read current needle valve position from instrument")
        self._needle_read_btn.clicked.connect(self._on_read_needle)
        needle_row = QHBoxLayout()
        needle_row.addWidget(self._needle_spin)
        needle_row.addWidget(self._needle_read_btn)
        needle_row.addWidget(self._needle_apply_btn)
        needle_form.addRow("Position:", needle_row)
        # Gas auto mode toggle (shown only for drivers with has_gas_auto_mode).
        self._gas_auto_check = QCheckBox("Automatic gas flow")
        self._gas_auto_check.setToolTip(
            "When checked the controller manages the needle valve automatically"
        )
        self._gas_auto_check.stateChanged.connect(self._on_gas_auto_changed)
        self._gas_auto_row_label = QLabel("Gas mode:")
        needle_form.addRow(self._gas_auto_row_label, self._gas_auto_check)
        self._gas_auto_row_label.hide()
        self._gas_auto_check.hide()
        self._control_layout.addWidget(self._needle_group)
        self._needle_group.hide()
        self._control_layout.addStretch()
        self._secondary_control_widget = QWidget()
        self._secondary_control_layout = QVBoxLayout(self._secondary_control_widget)
        self._secondary_loop_container = QWidget()
        self._secondary_loop_layout = QHBoxLayout(self._secondary_loop_container)
        self._secondary_loop_layout.setContentsMargins(0, 0, 0, 0)
        self._secondary_loop_layout.setSpacing(6)
        self._secondary_control_layout.addWidget(self._secondary_loop_container)
        self._secondary_control_layout.addStretch()
        secondary_scroll = QScrollArea()
        secondary_scroll.setWidgetResizable(True)
        secondary_scroll.setWidget(self._secondary_control_widget)
        self._control_tabs = FontAwareTabWidget()
        self._control_tabs.addTab(wrapper, "Primary")
        self._control_tabs.addTab(secondary_scroll, "Secondary")
        self._control_tabs.setTabVisible(1, self._engine.controller_enabled("secondary"))
        page = QWidget()
        layout = QVBoxLayout(page)
        self.make_safe_button = MakeSafeButton(self._engine, page, tasks=tasks_for(self._engine))
        layout.addWidget(self.make_safe_button, alignment=Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self._control_tabs)
        return page

    # --- Stability tab ---

    def _build_stability_tab(self) -> QWidget:
        """Build the Stability settings tab.

        Returns:
            (QWidget):
                The assembled stability tab.
        """
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(6)
        priority_label = QLabel(
            "Shared rig criteria: first matching row wins (target at or below upper limit). "
            "The last row covers higher targets. Secondary sensors use .2."
        )
        priority_label.setWordWrap(True)
        layout.addWidget(priority_label)

        self._stab_table = QTableWidget(0, 6)
        self._stab_table.setHorizontalHeaderLabels(
            [
                "Max temp (K)",
                "Tolerance sensor",
                "Tolerance (K)",
                "Rate sensor",
                "Max rate (K/min)",
                "Window (s)",
            ]
        )
        self._stab_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self._stab_table)

        self._stab_holdoff_spin = TimeIntervalSpinBox(bounds=(0.0, 120.0))
        self._stab_holdoff_spin.setValue(self._engine.stability_config.unstable_holdoff_s)
        holdoff_form = QFormLayout()
        holdoff_form.addRow("Unstable holdoff:", self._stab_holdoff_spin)
        layout.addLayout(holdoff_form)

        table_row = QHBoxLayout()
        add_btn = QPushButton("Add Band")
        add_btn.clicked.connect(self._on_add_stability_band)
        remove_btn = QPushButton("Remove Band")
        remove_btn.clicked.connect(self._on_remove_stability_band)
        apply_btn = QPushButton("Apply Stability Table")
        apply_btn.clicked.connect(self._on_apply_stability)
        table_row.addWidget(add_btn)
        table_row.addWidget(remove_btn)
        for title, offset in (("Move Up", -1), ("Move Down", 1)):
            button = QPushButton(title)
            button.clicked.connect(lambda _checked=False, step=offset: self._move_stability_band(step))
            table_row.addWidget(button)
        table_row.addStretch()
        table_row.addWidget(apply_btn)
        layout.addLayout(table_row)

        self._stab_diagnostics_check = QCheckBox("Show live stability diagnostics")
        layout.addWidget(self._stab_diagnostics_check)
        self._stab_diagnostics_label = QLabel()
        self._stab_diagnostics_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._stab_diagnostics_label.hide()
        self._stab_diagnostics_check.toggled.connect(self._stab_diagnostics_label.setVisible)
        layout.addWidget(self._stab_diagnostics_label)
        layout.addStretch()

        self._populate_stability_table(self._engine.stability_config)

        return widget

    # --- Zone table tab ---


    def _build_zone_tab(self) -> QWidget:
        """Build the Zone Table tab widget.

        Returns:
            (QWidget):
                The assembled zone table tab.
        """
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(6)

        # Loop selector row (hidden when only one loop is present).
        selector_row = QHBoxLayout()
        selector_row.addWidget(QLabel("Loop:"))
        self._zone_loop_combo = QComboBox()
        self._zone_loop_combo.currentIndexChanged.connect(self._on_zone_loop_changed)
        selector_row.addWidget(self._zone_loop_combo)
        selector_row.addStretch()
        self._zone_loop_selector_widget = QWidget()
        self._zone_loop_selector_widget.setLayout(selector_row)
        self._zone_loop_selector_widget.hide()
        layout.addWidget(self._zone_loop_selector_widget)

        # Zone table
        self._zone_table_widget = _ZoneTableWidget(self._engine)
        layout.addWidget(self._zone_table_widget)

        return widget

    # --- Input Settings tab ---

    def _build_input_settings_tab(self) -> QWidget:
        """Build the Input Settings tab widget.

        Returns:
            (QWidget):
                The assembled input settings tab.
        """
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(6)

        # Settings table
        self._input_settings_widget = _InputSettingsTableWidget(self._engine)
        self._secondary_input_settings = _InputSettingsTableWidget(self._engine.controller("secondary"))
        self._input_tabs = FontAwareTabWidget()
        for editor, title in ((self._input_settings_widget, "Primary"),
                              (self._secondary_input_settings, "Secondary")):
            page = QWidget()
            page_layout = QVBoxLayout(page)
            page_layout.addWidget(editor)
            page_layout.addStretch()
            self._input_tabs.addTab(page, title)
        layout.addWidget(self._input_tabs)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(widget)
        return scroll

    # --- Chart tab ---

    def _build_chart_tab(self) -> QWidget:
        """Build the live chart tab.

        Returns:
            (QWidget):
                The assembled chart tab.
        """
        widget = QWidget()
        layout = QVBoxLayout(widget)

        # Controls row
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Duration:"))
        self._duration_combo = QComboBox()
        for minutes, label in _CHART_DURATIONS:
            self._duration_combo.addItem(label, minutes)
        self._duration_combo.currentIndexChanged.connect(self._on_duration_changed)
        controls.addWidget(self._duration_combo)
        self._chart_recording = ChartTraceControls(
            self._sequence_engine, "Temperature chart", widget
        )
        controls.addWidget(self._chart_recording, 1)

        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self._on_clear_chart)
        controls.addWidget(clear_btn)
        layout.addLayout(controls)

        self._chart_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._chart_splitter.setChildrenCollapsible(False)
        self._chart_splitter.setHandleWidth(7)
        content = self._chart_splitter

        self._chart_widget = PlotWidget(
            show_axis_controls=False,
            show_trace_table=False,
        )
        self._chart_widget.set_default_axis_labels("Time (s ago)", "Temperature (K)")
        self._chart_widget.add_y_axis("output", "Output (%)")
        self._chart_widget.add_y_axis("rate", "Rate (K/min)")
        self._chart_widget.set_rolling_time_window(self._chart_duration_min * 60.0)
        content.addWidget(self._chart_widget)
        content.setStretchFactor(0, 4)

        self._legend_tree = QTreeWidget()
        configure_chart_legend(self._legend_tree)
        self._legend_tree.setMinimumWidth(220)
        self._legend_tree.itemChanged.connect(self._on_legend_item_changed)
        self._legend_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._legend_tree.customContextMenuRequested.connect(self._on_legend_context_menu)
        content.addWidget(self._legend_tree)
        content.setStretchFactor(1, 1)
        content.setSizes([800, 240])
        content.handle(1).setToolTip("Drag to resize the chart and legend")

        layout.addWidget(content, 1)
        return widget

    # --- Status bar ---

    def _build_status_bar(self) -> QWidget:
        """Build the bottom status bar widget.

        Returns:
            (QWidget):
                The assembled status bar.
        """
        status_bar = QWidget()
        status_bar.setMinimumHeight(28)
        layout = QHBoxLayout(status_bar)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(12)

        self._status_label = QLabel("Engine: —")
        layout.addWidget(self._status_label)

        self._at_setpoint_label = QLabel("At setpoint: —")
        layout.addWidget(self._at_setpoint_label)

        self._stable_label = QLabel("Stable: —")
        layout.addWidget(self._stable_label)

        layout.addStretch()

        self._updated_label = QLabel("Last updated: —")
        layout.addWidget(self._updated_label)

        return status_bar

    # ------------------------------------------------------------------
    # Signal connections
    # ------------------------------------------------------------------

    def _connect_engine_signals(self) -> None:
        """Connect to engine publisher signals for live updates."""
        pub = self._engine.publisher
        pub.state_updated.connect(self._on_state_updated)
        pub.engine_status_changed.connect(self._on_engine_status_changed)
        pub.connection_changed.connect(self._on_connection_changed)
        # Reflect current status immediately.
        self._on_engine_status_changed(self._engine.status)

    # ------------------------------------------------------------------
    # Engine signal slots
    # ------------------------------------------------------------------

    @pyqtSlot(EngineStatus)
    def _on_engine_status_changed(self, status: EngineStatus) -> None:
        """Update status indicator and button states when engine status changes.

        Args:
            status (EngineStatus):
                The new engine status.
        """
        colour = _STATUS_COLOURS.get(status, "#888888")
        dot = _colour_dot(colour)
        self._status_label.setText(f"{dot} Engine: {status.value}")
        primary_status = self._engine.get_engine_state().controller_statuses.get("primary", status)
        self._primary_connection_status.setText(primary_status.value)
        self._update_connection_buttons()

    @pyqtSlot(TemperatureEngineState)
    def _on_state_updated(self, state: TemperatureEngineState) -> None:
        """Update all UI elements and chart traces from a new engine state.

        Args:
            state (TemperatureEngineState):
                The latest engine state snapshot.
        """
        now_ts = datetime.now(tz=UTC).timestamp()

        # Refresh read-only labels; editable controls are read on connection
        # or explicit Read actions so polling cannot overwrite user edits.
        for loop, group in self._loop_groups.items():
            local_state = state
            if isinstance(loop, LoopRef):
                local_state = state.for_controller(loop.controller_id)
                loop = loop.loop
            group.update_live(
                setpoint=local_state.setpoints.get(loop, 0.0),
                heater_output=local_state.heater_outputs.get(loop, 0.0),
                mode=local_state.loop_modes.get(loop),
                heater_range=local_state.heater_ranges.get(loop),
                input_channel=local_state.input_channels.get(loop),
            )

        # Update chart buffers and curves.
        self._update_chart(state, now_ts, update_rate=False)
        if state.secondary is not None:
            self._update_chart(state.secondary, now_ts, "secondary:", update_rate=False)
        self._update_rate_chart(state, now_ts)
        self._chart_recording.commit(now_ts)

        if self._stab_diagnostics_check.isChecked():
            lines = []
            for loop, values in sorted(state.loop_values("stability_diagnostics").items()):
                lines.append(
                    f"Loop {loop}: ΔT [{self._sensor_label(values.tolerance_channel)}] "
                    f"{values.current_difference_k:+.4f} K "
                    f"(min {values.min_difference_k:+.4f}, max {values.max_difference_k:+.4f}; "
                    f"limit ±{values.tolerance_k:g})    "
                    f"rate [{self._sensor_label(values.rate_channel)}] {values.current_rate_k_per_min:+.4f} K/min "
                    f"(min {values.min_rate_k_per_min:+.4f}, max {values.max_rate_k_per_min:+.4f}; "
                    f"limit ±{values.rate_limit_k_per_min:g}; {values.window_s:g} s window)"
                )
            self._stab_diagnostics_label.setText("\n".join(lines) or "No stability data")

        # Status bar
        self._updated_label.setText(
            f"Last updated: {format_local_time(datetime.fromtimestamp(now_ts).astimezone())}"
        )
        active_loops = {
            loop for loop, mode in state.loop_values("loop_modes").items() if mode is not ControlMode.OFF
        }
        at_values = [value for loop, value in state.loop_values("at_setpoint").items() if loop in active_loops]
        stable_values = [value for loop, value in state.loop_values("stable").items() if loop in active_loops]
        all_at = all(at_values) if at_values else None
        all_stable = all(stable_values) if stable_values else None
        at_colour = "#44aa44" if all_at else ("#cc4444" if all_at is False else "#888888")
        st_colour = "#44aa44" if all_stable else ("#cc4444" if all_stable is False else "#888888")
        self._at_setpoint_label.setText(
            f"{_colour_dot(at_colour)} At setpoint: {'yes' if all_at else 'no' if all_at is False else '—'}"
        )
        self._stable_label.setText(
            f"{_colour_dot(st_colour)} Stable: {'yes' if all_stable else 'no' if all_stable is False else '—'}"
        )

    @pyqtSlot()
    def _on_connection_changed(self) -> None:
        """Refresh the panel when the engine connection changes externally."""
        self._sync_existing_connection_state()

    # ------------------------------------------------------------------
    # Chart helpers
    # ------------------------------------------------------------------

    def _upsert_chart_curve(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self, key: str, xs: list[float], ys: list[float], pen, plot_widget, name: str
    ) -> None:
        """Create or update a named curve on *plot_widget*.

        Args:
            key (str):
                Unique identifier for this curve, used to look it up in
                :attr:`_chart_curves`.
            xs (list[float]):
                X-axis data (relative time offsets in seconds).
            ys (list[float]):
                Y-axis data.
            pen:
                :func:`pyqtgraph.mkPen` pen used when creating a new curve.
            plot_widget:
                pyqtgraph ``PlotItem`` to which a new curve is added.
            name (str):
                Legend name used when creating a new curve.
        """
        if key not in self._chart_curves:
            self._chart_curves[key] = plot_widget.plot(xs, ys, pen=pen, name=name)
        else:
            self._chart_curves[key].setData(xs, ys)

    def _append_chart_sample(
        self,
        key: str,
        timestamp: float,
        value: float,
        now_ts: float,
        duration_s: float,
        *,
        unit: str,
    ) -> tuple[list[float], list[float]]:
        """Append and time-trim one sample for a chart trace.

        Each trace retains its own timestamps so values remain paired with the
        poll that produced them when the rolling window starts discarding old
        samples.

        Args:
            key (str):
                Buffer identifier in :attr:`_chart_values`.
            timestamp (float):
                Sample time as a Unix timestamp.
            value (float):
                Value recorded at *timestamp*.
            now_ts (float):
                Current time as a Unix timestamp.
            duration_s (float):
                Length of the retained rolling window in seconds.
            unit (str): Physical unit of the plotted value.

        Returns:
            (tuple[list[float], list[float]]):
                Retained absolute timestamps and their paired values.
        """
        times = self._chart_times.setdefault(key, [])
        buf = self._chart_values.setdefault(key, [])
        times.append(timestamp)
        buf.append(value)
        self._chart_recording.collect(key, value, unit)
        while times and now_ts - times[0] > duration_s:
            times.pop(0)
            buf.pop(0)
        return times, buf

    def _update_chart(self, state: TemperatureEngineState, now_ts: float, prefix="", *, update_rate=True) -> None:
        """Append the latest readings to chart buffers and redraw curves.

        Args:
            state (TemperatureEngineState):
                Current state snapshot with channel readings and loop data.
            now_ts (float):
                Current time as a Unix timestamp.
        """
        duration_s = self._chart_duration_min * 60.0

        for i, (ch, reading) in enumerate(state.readings.items()):
            ts = reading.timestamp.timestamp()
            trace_name = f"{prefix}T_{ch}"
            buf_t, buf_v = self._append_chart_sample(
                trace_name, ts, reading.value, now_ts, duration_s, unit=reading.units
            )
            xs = [t - now_ts for t in buf_t]
            self._chart_widget.set_trace(trace_name, xs, buf_v)
            self._chart_widget.assign_trace_axes(trace_name, y_axis="left")
            self._chart_widget.set_trace_style(
                trace_name,
                colour=_CHANNEL_COLOURS[i % len(_CHANNEL_COLOURS)].name(),
            )
            self._update_legend_value(trace_name, f"{reading.value:.2f} K")

        # Setpoint traces
        reference_reading = next(iter(state.readings.values()), None)
        if reference_reading is not None:
            sample_ts = reference_reading.timestamp.timestamp()
            for loop, sp in state.setpoints.items():
                trace_name = f"{prefix}SP_{loop}"
                sp_times, sp_buf = self._append_chart_sample(
                    trace_name, sample_ts, sp, now_ts, duration_s, unit="K"
                )
                xs = [t - now_ts for t in sp_times]
                self._chart_widget.set_trace(trace_name, xs, sp_buf)
                self._chart_widget.assign_trace_axes(trace_name, y_axis="left")
                self._chart_widget.set_trace_style(
                    trace_name,
                    line_style="dash",
                    colour=_SETPOINT_COLOUR.name(),
                )
                self._update_legend_value(trace_name, f"{sp:.2f} K")

            for loop, ho in state.heater_outputs.items():
                trace_name = f"{prefix}H_{loop}"
                heater_times, h_buf = self._append_chart_sample(
                    trace_name, sample_ts, ho, now_ts, duration_s, unit="%"
                )
                xs = [t - now_ts for t in heater_times]
                self._chart_widget.set_trace(trace_name, xs, h_buf)
                self._chart_widget.assign_trace_axes(trace_name, y_axis="output")
                self._chart_widget.set_trace_style(trace_name, colour=_HEATER_COLOUR.name())
                self._update_legend_value(trace_name, f"{ho:.1f} %")

            if state.needle_valve is not None:
                needle_times, nv_buf = self._append_chart_sample(
                    f"{prefix}NV", sample_ts, state.needle_valve, now_ts, duration_s, unit="%"
                )
                xs = [t - now_ts for t in needle_times]
                self._chart_widget.set_trace(f"{prefix}NV", xs, nv_buf)
                self._chart_widget.assign_trace_axes(f"{prefix}NV", y_axis="output")
                self._chart_widget.set_trace_style(
                    f"{prefix}NV",
                    line_style="dot",
                    colour=_NEEDLE_COLOUR.name(),
                )
                self._update_legend_value(f"{prefix}NV", f"{state.needle_valve:.1f} %")

        self._chart_widget.set_rolling_time_window(duration_s)
        if update_rate:
            self._update_rate_chart(state, now_ts)
            self._chart_recording.commit(now_ts)

    # ------------------------------------------------------------------
    # Connection tab slots
    # ------------------------------------------------------------------








    @pyqtSlot()
    @_report_hardware_error
    def _on_disconnect(self) -> None:
        """Tell the engine to disconnect."""
        self._request_disconnect()

    def _apply_disconnected_ui_state(self) -> None:
        """Clear connected-only UI state without issuing engine commands."""
        self._capabilities = None
        self._clear_loop_groups("primary")
        self._needle_group.hide()
        self._gas_auto_row_label.hide()
        self._gas_auto_check.hide()
        # Disable zone table tab and clear its contents.
        self._tabs.setTabEnabled(self._zone_tab_index, False)
        self._zone_loop_combo.blockSignals(True)
        self._zone_loop_combo.clear()
        self._zone_loop_combo.blockSignals(False)
        self._zone_loop_selector_widget.hide()
        self._zone_table_widget.clear_table()
        self._zone_loaded = None
        # Disable input settings tab.
        self._tabs.setTabEnabled(self._input_settings_tab_index, False)
        self._rate_source_channel = None
        self._input_settings_widget.set_curve_names({})
        self._input_settings_widget.clear()
        # Reset address widget colours to disconnected state.
        self._set_address_widget_status(2, VisaResourceStatus.DISCONNECTED)
        self._set_address_widget_status(3, VisaResourceStatus.DISCONNECTED)
        self._serial_port_combo.set_status(VisaResourceStatus.DISCONNECTED)
        self._gpib_resource_combo.set_status(VisaResourceStatus.DISCONNECTED)

    def _sync_existing_connection_state(self) -> None:
        """Mirror an already-open engine connection into the panel widgets."""
        if self._syncing_connection:
            return
        drivers = {slot: session.connected_driver for slot, session in self._engine.controllers.items()}
        # connect_driver publishes the driver before storing its connection
        # metadata. Refresh address/status on the follow-up notification too,
        # even though the driver identity (and its loaded settings) is unchanged.
        self._sync_driver_choice()
        transport_name = self._engine.connected_transport_name
        if drivers["primary"] is not None and transport_name:
            self._sync_live_connection_widgets(transport_name, self._engine.connected_address or "")
        changed = {slot for slot, driver in drivers.items()
                   if slot not in self._synced_drivers or self._synced_drivers[slot] is not driver}
        if not changed:
            self._sync_secondary_ui(refresh_settings=False)
            return
        self._syncing_connection = True
        blocked = self._tabs.blockSignals(True)
        try:
            self._sync_connection_changes(drivers, changed)
        finally:
            self._tabs.blockSignals(blocked)
            self._syncing_connection = False
        self._load_visible_settings(self._tabs.currentIndex())

    def _sync_connection_changes(self, drivers, changed):
        """Refresh only sessions whose connected driver identity changed."""
        self._synced_drivers = drivers
        self._input_settings_loaded.difference_update(changed)
        try:
            if "primary" in changed:
                if drivers["primary"] is None:
                    self._apply_disconnected_ui_state()
                else:
                    self._sync_connected_driver_ui()
            self._rebuild_loop_groups()
            self._sync_secondary_ui(refresh_settings="secondary" in changed)
        except Exception:
            logger.exception("Failed to refresh temperature panel from existing connection")

    def _sync_secondary_ui(self, *, refresh_settings=True):
        """Refresh combined controls with capabilities from each owning session."""
        self._secondary_enabled.blockSignals(True)
        self._secondary_enabled.setChecked(self._engine.controller_enabled("secondary"))
        self._secondary_enabled.blockSignals(False)
        self._secondary_connection.setEnabled(self._secondary_enabled.isChecked())
        self._control_tabs.setTabVisible(1, self._secondary_enabled.isChecked())
        self._input_tabs.setTabVisible(1, self._secondary_enabled.isChecked())
        if self._engine.connected_driver is None and self._engine.controller("secondary").connected_driver is not None:
            self._control_tabs.setCurrentIndex(1)
        session = self._engine.controller("secondary")
        driver = session.connected_driver
        caps = driver.get_capabilities() if driver is not None else None
        has_inputs = caps is not None and caps.has_input_settings
        if has_inputs and refresh_settings:
            self._select_input_settings_editor("_secondary_input_settings", session, caps)
            self._secondary_input_settings.set_curve_names({})
            self._secondary_input_settings.set_channels(caps.input_channels)
            self._tabs.setTabEnabled(self._input_settings_tab_index, True)
        elif not has_inputs:
            self._secondary_input_settings.clear()
        self._secondary_input_settings.setVisible(has_inputs)
        primary = self._engine.connected_driver
        self._tabs.setTabEnabled(
            self._input_settings_tab_index,
            has_inputs or (primary is not None and primary.get_capabilities().has_input_settings),
        )
        self._input_tabs.setTabEnabled(0, primary is not None and primary.get_capabilities().has_input_settings)
        self._input_tabs.setTabEnabled(1, has_inputs)
        if not self._input_tabs.isTabEnabled(self._input_tabs.currentIndex()):
            self._input_tabs.setCurrentIndex(0 if self._input_tabs.isTabEnabled(0) else 1)
        if self._secondary_cryogen is not None and refresh_settings:
            self._secondary_control_layout.removeWidget(self._secondary_cryogen)
            self._secondary_cryogen.deleteLater()
            self._secondary_cryogen = None
        if caps is not None and caps.has_cryogen_control and refresh_settings:
            self._secondary_cryogen = _CryogenGroup(session, caps)
            self._secondary_control_layout.insertWidget(
                self._secondary_control_layout.count() - 1, self._secondary_cryogen
            )
        self._zone_loop_combo.blockSignals(True)
        selected = self._zone_loop_combo.currentData()
        self._zone_loop_combo.clear()
        for descriptor in self._engine.loop_catalogue():
            if descriptor.capabilities.has_zone:
                ref = descriptor.reference
                key = ref.loop if ref.controller_id == "primary" else ref
                self._zone_loop_combo.addItem(descriptor.label, key)
        index = next((i for i in range(self._zone_loop_combo.count())
                      if self._zone_loop_combo.itemData(i) == selected), -1)
        self._zone_loop_combo.setCurrentIndex(max(0, index))
        self._zone_loop_combo.blockSignals(False)
        has_zones = self._zone_loop_combo.count() > 0
        self._tabs.setTabEnabled(self._zone_tab_index, has_zones)
        self._zone_loop_selector_widget.setVisible(has_zones)
        self._on_zone_loop_changed(self._zone_loop_combo.currentIndex())
        self._refresh_stability_channel_selectors()

    def _sync_live_connection_widgets(self, transport_name: str, address: str) -> None:
        """Select and colour the widgets for the active engine connection."""
        transport_index = self._transport_combo.findText(transport_name)
        if transport_index < 0:
            return
        self._transport_combo.setCurrentIndex(transport_index)
        restore_connection_address(self, transport_name, address)
        self._set_address_widget_status(transport_index, VisaResourceStatus.CONNECTED)
        self._on_engine_status_changed(self._engine.status)

    def _sync_connected_driver_ui(self) -> None:
        """Populate capabilities and live state from the connected driver."""
        driver = self._engine.connected_driver
        if driver is None:
            return
        caps = driver.get_capabilities()
        self._capabilities = caps
        self._needle_group.setVisible(caps.has_cryogen_control)
        self._gas_auto_row_label.setVisible(caps.has_gas_auto_mode)
        self._gas_auto_check.setVisible(caps.has_gas_auto_mode)
        self._configure_input_settings_tab(caps)
        self._refresh_stability_channel_selectors()
        if caps.has_cryogen_control:
            self._on_read_needle()
        else:
            session = self._engine
            tasks_for(session).submit(
                self, "initial-state", session, lambda: read_session(session),
                lambda _state: self._on_state_updated(session.get_engine_state()),
                lambda error: logger.error("Initial temperature read failed: %s", error),
            )

    # ------------------------------------------------------------------
    # Control tab slots
    # ------------------------------------------------------------------

    @pyqtSlot(int)
    def _on_zone_loop_changed(self, index: int) -> None:
        """Update the zone table widget when a different loop is selected.

        Args:
            index (int):
                Index of the newly selected loop in the loop combo box.
        """
        loop = self._zone_loop_combo.itemData(index)
        if loop is not None:
            slot = loop.controller_id if isinstance(loop, LoopRef) else "primary"
            local = loop.loop if isinstance(loop, LoopRef) else loop
            driver = self._engine.controller(slot).connected_driver
            labels = driver.get_capabilities().heater_range_labels.get(local, ()) if driver else ()
            target = (driver, loop)
            changed = target != self._zone_target
            if changed:
                self._zone_table_widget.clear_table()
                self._zone_target = target
                self._zone_loaded = None
            self._zone_table_widget.set_loop(loop, labels)
            if changed and not self._syncing_connection:
                self._load_visible_settings(self._tabs.currentIndex())
        else:
            self._zone_target = self._zone_loaded = None
            self._zone_table_widget.clear_table()

    def _load_visible_settings(self, index):
        """Load expensive tables once on first use in the current connection."""
        if self._loading_settings or self._syncing_connection:
            return
        self._loading_settings = True
        try:
            self._load_settings_page(index)
        finally:
            self._loading_settings = False

    def _load_settings_page(self, index):
        """Read only the selected table and its owning controller."""
        if index == self._zone_tab_index and self._zone_target is not None:
            if self._zone_loaded != self._zone_target:
                target = self._zone_target
                self._zone_table_widget.request_read(
                    show_warning=False,
                    completed=lambda success: setattr(self, "_zone_loaded", target) if success else None,
                )
        elif index == self._input_settings_tab_index:
            for slot, attribute in (("primary", "_input_settings_widget"),
                                    ("secondary", "_secondary_input_settings")):
                if (slot == "secondary") != (self._input_tabs.currentIndex() == 1):
                    continue
                session = self._engine.controller(slot)
                driver = session.connected_driver
                if driver is None or not driver.get_capabilities().has_input_settings:
                    continue
                if slot not in self._input_settings_loaded:
                    editor = getattr(self, attribute)
                    editor.request_read(
                        show_warning=False,
                        completed=lambda success, slot=slot: self._input_settings_loaded.add(slot) if success else None,
                    )

    def _configure_input_settings_tab(self, caps: ControllerCapabilities) -> None:
        """Enable or disable the Input Settings tab based on driver capabilities.

        Populates the channel selector with the available input channels and
        loads settings for the first channel.

        Args:
            caps (ControllerCapabilities):
                The driver's capability descriptor.
        """
        enabled = caps.has_input_settings
        self._tabs.setTabEnabled(self._input_settings_tab_index, enabled)

        if enabled:
            self._select_input_settings_editor("_input_settings_widget", self._engine, caps)
            self._input_settings_widget.set_curve_names({})
            self._input_settings_widget.set_channels(caps.input_channels)
        else:
            self._input_settings_widget.set_curve_names({})
            self._input_settings_widget.clear()

    def _select_input_settings_editor(self, attribute, session, caps):
        """Install the owning controller's input editor while preserving page position."""
        editor_type = _InputSettingsTableWidget
        if caps.input_settings_model == "itc503":
            from stoner_measurement.ui.itc503_input_settings import ITC503InputSettingsTable

            editor_type = ITC503InputSettingsTable
        elif caps.input_settings_model == "lakeshore340":
            # Imported when needed, after the shared table class is defined.
            from stoner_measurement.ui.lakeshore340_input_settings import (
                Lakeshore340InputSettingsTable,
            )

            editor_type = Lakeshore340InputSettingsTable
        current = getattr(self, attribute)
        # The Model 340 editor subclasses the generic editor; isinstance would
        # retain the specialised editor when switching back to a generic model.
        # pylint: disable-next=unidiomatic-typecheck
        if type(current) is editor_type:
            return
        parent = current.parentWidget()
        layout = parent.layout()
        index = layout.indexOf(current)
        layout.removeWidget(current)
        current.close()
        current.deleteLater()
        replacement = editor_type(session, parent)
        if caps.input_settings_model == "itc503":
            replacement.calibration_changed.connect(lambda: self._on_temperature_scales_changed(session))
        layout.insertWidget(index, replacement)
        setattr(self, attribute, replacement)

    def _on_temperature_scales_changed(self, session):
        """Refresh loop values and discard zone temperatures in the previous scale."""
        for group in self._loop_groups.values():
            if group._engine is session:
                group.read_from_hardware()
        if self._zone_target is not None and self._zone_target[0] is session.connected_driver:
            self._zone_loaded = None
            self._zone_table_widget.clear_table()

    def _on_legend_item_changed(self, item, _column: int) -> None:
        """Show/hide traces from legend checkboxes."""
        trace = item.data(0, Qt.ItemDataRole.UserRole)
        if not trace:
            return
        visible = item.checkState(0) == Qt.CheckState.Checked
        self._chart_widget.set_trace_visible(trace, visible)
        self._save_chart_settings()

    def _on_legend_context_menu(self, pos) -> None:
        """Show a trace styling context menu."""
        item = self._legend_tree.itemAt(pos)
        if item is None:
            return

        trace = item.data(0, Qt.ItemDataRole.UserRole)
        if not trace:
            return

        menu = QMenu(self)

        colour_action = menu.addAction("Colour…")

        line_menu = menu.addMenu("Line Style")
        line_actions = {
            line_menu.addAction("Solid"): "solid",
            line_menu.addAction("Dash"): "dash",
            line_menu.addAction("Dot"): "dot",
            line_menu.addAction("Dash-Dot"): "dash-dot",
        }

        width_menu = menu.addMenu("Line Width")
        width_actions = {width_menu.addAction(str(w)): float(w) for w in (1, 2, 3, 4, 5)}

        marker_menu = menu.addMenu("Marker")
        marker_actions = {
            marker_menu.addAction("None"): "none",
            marker_menu.addAction("Circle"): "circle",
            marker_menu.addAction("Square"): "square",
            marker_menu.addAction("Triangle"): "triangle",
            marker_menu.addAction("Diamond"): "diamond",
            marker_menu.addAction("Cross"): "cross",
        }

        action = menu.exec(self._legend_tree.viewport().mapToGlobal(pos))
        if action is None:
            return

        if action == colour_action:
            current = self._chart_widget.trace_style(trace).get("colour", "#808080")
            selected = QColorDialog.getColor(
                QColor(current),
                self,
                f"Select colour for {item.text(0)}",
                QColorDialog.ColorDialogOption.DontUseNativeDialog,
            )
            if selected.isValid():
                self._chart_widget.set_trace_style(trace, colour=selected.name())
                pixmap = QPixmap(12, 12)
                pixmap.fill(selected)
                item.setIcon(0, QIcon(pixmap))
                self._save_chart_settings()
            return

        if action in line_actions:
            self._chart_widget.set_trace_style(trace, line_style=line_actions[action])
            self._save_chart_settings()
            return

        if action in width_actions:
            self._chart_widget.set_trace_style(trace, line_width=width_actions[action])
            self._save_chart_settings()
            return

        if action in marker_actions:
            self._chart_widget.set_trace_style(trace, point_style=marker_actions[action])
            self._save_chart_settings()

    def _update_legend_value(self, trace: str, value: str) -> None:
        """Create or update a live-value legend entry."""
        item = self._legend_items.get(trace)
        if item is None:
            label = trace.removeprefix("secondary:") + ".2" if trace.startswith("secondary:") else trace
            item = QTreeWidgetItem([label, value])
            item.setData(0, Qt.ItemDataRole.UserRole, trace)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked)

            style = self._chart_widget.trace_style(trace)
            colour = QColor(style.get("colour", "#808080"))
            pixmap = QPixmap(12, 12)
            pixmap.fill(colour)
            item.setIcon(0, QIcon(pixmap))

            self._legend_tree.addTopLevelItem(item)
            self._legend_items[trace] = item
            self._restore_trace_settings(trace, item)
        else:
            item.setText(1, value)

    def _save_chart_settings(self) -> None:
        """Persist chart preferences."""
        settings = _panel_settings()

        for trace, item in self._legend_items.items():
            settings.setValue(
                f"temperaturePanel/chart/traceVisibility/{trace}",
                item.checkState(0) == Qt.CheckState.Checked,
            )
            style = self._chart_widget.trace_style(trace)
            for key, value in style.items():
                settings.setValue(
                    f"temperaturePanel/chart/traceStyle/{trace}/{key}",
                    value,
                )
        settings.sync()

    def _restore_trace_settings(self, trace: str, item: QTreeWidgetItem) -> None:
        """Restore persisted visibility and style for a trace."""
        settings = _panel_settings()

        visible = settings.value(
            f"temperaturePanel/chart/traceVisibility/{trace}",
            True,
            type=bool,
        )

        item.setCheckState(
            0,
            Qt.CheckState.Checked if visible else Qt.CheckState.Unchecked,
        )
        self._chart_widget.set_trace_visible(trace, visible)

        colour = settings.value(
            f"temperaturePanel/chart/traceStyle/{trace}/colour",
            None,
            type=str,
        )
        line_style = settings.value(
            f"temperaturePanel/chart/traceStyle/{trace}/line",
            None,
            type=str,
        )
        point_style = settings.value(
            f"temperaturePanel/chart/traceStyle/{trace}/point",
            None,
            type=str,
        )

        colour = colour or None
        line_style = line_style or None
        point_style = point_style or None

        if any(v is not None for v in (colour, line_style, point_style)):
            self._chart_widget.set_trace_style(
                trace,
                colour=colour,
                line_style=line_style,
                point_style=point_style,
            )

            style = self._chart_widget.trace_style(trace)
            colour_name = style.get("colour", "#808080")
            pixmap = QPixmap(12, 12)
            pixmap.fill(QColor(colour_name))
            item.setIcon(0, QIcon(pixmap))

    @staticmethod
    def _calculate_rate(times: list[float], values: list[float]) -> tuple[list[float], list[float]]:
        """Calculate smoothed dT/dt using a rolling linear fit."""
        if len(times) < 5:
            return [], []

        window_s = 30.0
        xs_out: list[float] = []
        ys_out: list[float] = []

        for t_end in times:
            pts = [
                (t, v)
                for t, v in zip(times, values, strict=False)
                if (t_end - t) <= window_s and t <= t_end
            ]
            if len(pts) < 3:
                continue

            ts = np.asarray([p[0] for p in pts], dtype=float)
            vs = np.asarray([p[1] for p in pts], dtype=float)
            mean_t = float(np.mean(ts))
            mean_v = float(np.mean(vs))
            denom = float(np.sum((ts - mean_t) ** 2))
            if np.isclose(denom, 0.0):
                continue
            slope = float(np.sum((ts - mean_t) * (vs - mean_v)) / denom)
            xs_out.append(t_end)
            ys_out.append(slope * 60.0)

        return xs_out, ys_out

    def _rebuild_loop_groups(self, caps=None):
        """Combine all advertised loops while preserving native session ownership."""
        desired = {}
        for descriptor in self._engine.loop_catalogue():
            ref = descriptor.reference
            session = self._engine.controller(ref.controller_id)
            key = ref.loop if ref.controller_id == "primary" else ref
            desired[key] = (descriptor, session)
        for key, group in list(self._loop_groups.items()):
            target = desired.get(key)
            if target is None or group._connected_driver is not target[1].connected_driver:
                layout = self._secondary_loop_layout if isinstance(key, LoopRef) else self._loop_layout
                layout.removeWidget(group)
                group.deleteLater()
                del self._loop_groups[key]
        for key, (descriptor, session) in desired.items():
            if key in self._loop_groups:
                continue
            ref = descriptor.reference
            group = _LoopControlGroup(ref.loop, session, descriptor.capabilities)
            group._connected_driver = session.connected_driver
            group.setTitle(descriptor.label)
            self._loop_groups[key] = group
            layout = self._loop_layout if ref.controller_id == "primary" else self._secondary_loop_layout
            layout.addWidget(group)
            group.request_read()

    def _clear_loop_groups(self, controller_id=None) -> None:
        """Remove all existing per-loop control group widgets."""
        for key, group in list(self._loop_groups.items()):
            slot = "secondary" if isinstance(key, LoopRef) else "primary"
            if controller_id is not None and slot != controller_id:
                continue
            layout = self._secondary_loop_layout if isinstance(key, LoopRef) else self._loop_layout
            layout.removeWidget(group)
            group.deleteLater()
            del self._loop_groups[key]

    @pyqtSlot()
    @_report_hardware_error
    def _on_apply_needle(self) -> None:
        """Send the needle valve position to the engine."""
        engine, position = self._engine, self._needle_spin.value()
        self._needle_apply_btn.setEnabled(False)
        tasks_for(engine).submit(
            self, "needle", engine, lambda: engine.set_needle_valve(position),
            lambda _result: self._needle_apply_btn.setEnabled(not self._gas_auto_check.isChecked()),
            lambda error: QMessageBox.warning(self, "Needle valve", str(error)), context="write",
        )

    @pyqtSlot()
    def _on_read_needle(self) -> None:
        """Read the needle valve position and automatic mode from the instrument."""
        self._needle_spin.setEnabled(False)
        self._needle_apply_btn.setEnabled(False)
        self._gas_auto_check.setEnabled(False)
        self._needle_group.repaint()
        engine = self._engine
        tasks_for(engine).submit(
            self, "needle", engine, lambda: read_session(engine), self._apply_needle_state,
            lambda error: QMessageBox.warning(self, "Needle valve", str(error)), context="read",
        )

    def _apply_needle_state(self, state):
        """Apply a completed primary valve read on the GUI thread."""
        if state is None:
            return
        if state.needle_valve is not None:
            self._needle_spin.setEnabled(not state.gas_auto_mode)
            self._needle_apply_btn.setEnabled(not state.gas_auto_mode)
            self._needle_spin.blockSignals(True)
            self._needle_spin.setValue(state.needle_valve)
            self._needle_spin.blockSignals(False)
        if state.gas_auto_mode is not None:
            self._gas_auto_check.setEnabled(True)
            self._gas_auto_check.blockSignals(True)
            self._gas_auto_check.setChecked(state.gas_auto_mode)
            self._gas_auto_check.blockSignals(False)
            self._needle_spin.setEnabled(not state.gas_auto_mode)
            self._needle_apply_btn.setEnabled(not state.gas_auto_mode)

    @pyqtSlot(int)
    @_report_hardware_error
    def _on_gas_auto_changed(self, state: int) -> None:
        """Send the gas auto mode toggle to the engine and update UI.

        Args:
            state (int):
                Qt check state integer (non-zero means checked).
        """
        auto = bool(state)
        if self._engine.connected_driver is not None:
            engine = self._engine
            tasks_for(engine).submit(
                self, "gas-auto", engine, lambda: engine.set_gas_auto(auto), lambda _result: None,
                lambda error: QMessageBox.warning(self, "Gas flow", str(error)), context=auto,
            )
        # Disable manual position when in auto mode; Read is always available
        # so the operator can check (and update) the current valve state.
        self._needle_spin.setEnabled(not auto)
        self._needle_apply_btn.setEnabled(not auto)

    # ------------------------------------------------------------------
    # Stability tab slot
    # ------------------------------------------------------------------

    def _update_rate_chart(self, state, now_ts):
        """Plot one engine-derived rate, resetting history when its sensor changes."""
        from stoner_measurement.instruments.temperature_controller import SensorStatus

        source = state.stability_rate_channel
        if not state.controller_statuses and source is None:
            source = next(iter(state.stability_rate_channels.values()), next(iter(state.readings), None))
        readings = dict(state.readings)
        if state.secondary is not None:
            readings.update({f"secondary:{key}": value for key, value in state.secondary.readings.items()})
        reading = readings.get(source)
        valid = reading is not None and np.isfinite(reading.rate_of_change)
        if source != self._rate_source_channel or not valid:
            self._chart_times.pop("dT/dt", None)
            self._chart_values.pop("dT/dt", None)
        self._rate_source_channel = source
        xs, rates = [], []
        if valid:
            times, rates = self._append_chart_sample(
                "dT/dt", reading.timestamp.timestamp(), reading.rate_of_change,
                now_ts, self._chart_duration_min * 60.0, unit="K/min",
            )
            xs = [time - now_ts for time in times]
        self._chart_widget.set_trace("dT/dt", xs, rates)
        self._chart_widget.assign_trace_axes("dT/dt", y_axis="rate")
        self._chart_widget.set_trace_style("dT/dt", colour=colour("muted_text"))
        self._update_legend_value("dT/dt", f"{rates[-1]:.3f} K/min" if rates else "Unavailable")
        tooltip = f"Stability rate sensor: {self._sensor_label(source)}" if source else "No active stability sensor"
        if source:
            if reading is None:
                tooltip += "\nNo reading in the latest controller update"
            elif not valid:
                tooltip += "\nNo usable rate estimate"
            elif not rates:
                tooltip += "\nLatest reading is outside the chart window"
            elif isinstance(reading.status, SensorStatus) and reading.status is not SensorStatus.OK:
                tooltip += f"\nSensor reports {reading.status.value}. Using earlier valid samples."
            elif not np.isfinite(reading.value):
                tooltip += "\nLatest temperature is non-finite. Using earlier valid samples."
        self._legend_items["dT/dt"].setToolTip(0, tooltip)
        self._legend_items["dT/dt"].setToolTip(1, tooltip)

    def _stability_channels(self):
        return tuple(
            f"secondary:{item.reference.channel}" if item.reference.controller_id == "secondary"
            else item.reference.channel for item in self._engine.channel_catalogue()
        )

    @staticmethod
    def _sensor_label(channel):
        return channel.removeprefix("secondary:") + ".2" if channel.startswith("secondary:") else channel

    def _make_stability_channel_combo(self, selected: str) -> QComboBox:
        """Select sensors from either controller while retaining offline choices."""
        combo = QComboBox()
        channels = self._stability_channels()
        combo.addItem("First available", "")
        combo.setToolTip("Choose either controller; First available uses primary sensors before secondary.")
        for channel in channels:
            combo.addItem(self._sensor_label(channel), channel)
        if selected and selected not in channels:
            combo.addItem(f"{self._sensor_label(selected)} (unavailable)", selected)
        index = combo.findData(selected)
        combo.setCurrentIndex(index if index >= 0 else 0)
        return combo

    def _set_stability_row(self, row: int, band: StabilityBand) -> None:
        """Populate one row of the stability table from *band*."""
        self._stab_table.setItem(row, 0, QTableWidgetItem(f"{band.max_temperature_k:g}"))
        self._stab_table.setCellWidget(row, 1, self._make_stability_channel_combo(band.tolerance_channel))
        self._stab_table.setItem(row, 2, QTableWidgetItem(f"{band.tolerance_k:g}"))
        self._stab_table.setCellWidget(row, 3, self._make_stability_channel_combo(band.rate_channel))
        self._stab_table.setItem(row, 4, QTableWidgetItem(f"{band.min_rate:g}"))
        self._stab_table.setItem(row, 5, QTableWidgetItem(f"{band.window_s:g}"))

    def _resize_stability_table(self):
        """Keep criteria and actions together; scroll tables with many rows."""
        height = self._stab_table.horizontalHeader().height() + 2 * self._stab_table.frameWidth()
        height += sum(self._stab_table.rowHeight(row) for row in range(min(self._stab_table.rowCount(), 8)))
        self._stab_table.setFixedHeight(height + 2)

    def _populate_stability_table(self, config: StabilityConfig) -> None:
        """Replace the table contents with *config*."""
        self._stab_table.setRowCount(0)
        for band in config.bands:
            row = self._stab_table.rowCount()
            self._stab_table.insertRow(row)
            self._set_stability_row(row, band)
        self._stab_holdoff_spin.setValue(config.unstable_holdoff_s)
        self._resize_stability_table()

    def _stability_cell_float(self, row: int, column: int, fallback: float) -> float:
        """Return a float from a stability-table cell."""
        item = self._stab_table.item(row, column)
        if item is None:
            return fallback
        text = item.text().strip()
        if not text:
            return fallback
        return float(text)

    def _stability_cell_channel(self, row: int, column: int) -> str:
        """Return the selected channel from a stability-table cell."""
        widget = self._stab_table.cellWidget(row, column)
        if isinstance(widget, QComboBox):
            data = widget.currentData()
            return str(data) if data is not None else ""
        item = self._stab_table.item(row, column)
        return item.text().strip() if item is not None else ""

    def _collect_stability_config(self) -> StabilityConfig:
        """Build a stability configuration from the table."""
        bands: list[StabilityBand] = []
        for row in range(self._stab_table.rowCount()):
            bands.append(
                StabilityBand(
                    max_temperature_k=self._stability_cell_float(row, 0, 1000.0),
                    tolerance_channel=self._stability_cell_channel(row, 1),
                    tolerance_k=self._stability_cell_float(row, 2, 0.1),
                    rate_channel=self._stability_cell_channel(row, 3),
                    min_rate=self._stability_cell_float(row, 4, 0.005),
                    window_s=self._stability_cell_float(row, 5, 60.0),
                )
            )
        return StabilityConfig(
            unstable_holdoff_s=self._stab_holdoff_spin.seconds,
            bands=bands,
        )

    def _refresh_stability_channel_selectors(self) -> None:
        """Rebuild channel selectors after connecting to a controller."""
        config = self._collect_stability_config()
        self._populate_stability_table(config)

    def _move_stability_band(self, offset):
        """Move a selected criterion to change its overlap priority."""
        row = self._stab_table.currentRow()
        target = row + offset
        if row < 0 or not 0 <= target < self._stab_table.rowCount():
            return
        config = self._collect_stability_config()
        config.bands[row], config.bands[target] = config.bands[target], config.bands[row]
        self._populate_stability_table(config)
        self._stab_table.setCurrentCell(target, 0)

    @pyqtSlot()
    def _on_add_stability_band(self) -> None:
        """Append a new stability-table band."""
        bands = self._collect_stability_config().bands
        previous = bands[-1] if bands else StabilityBand()
        band = StabilityBand(
            max_temperature_k=previous.max_temperature_k + 100.0,
            tolerance_channel=previous.tolerance_channel,
            tolerance_k=previous.tolerance_k,
            rate_channel=previous.rate_channel,
            min_rate=previous.min_rate,
            window_s=previous.window_s,
        )
        row = self._stab_table.rowCount()
        self._stab_table.insertRow(row)
        self._set_stability_row(row, band)
        self._resize_stability_table()

    @pyqtSlot()
    def _on_remove_stability_band(self) -> None:
        """Remove the selected stability-table band."""
        if self._stab_table.rowCount() <= 1:
            return
        row = self._stab_table.currentRow()
        self._stab_table.removeRow(row if row >= 0 else self._stab_table.rowCount() - 1)
        self._resize_stability_table()

    @pyqtSlot()
    def _on_apply_stability(self) -> None:
        """Apply the stability settings to the engine."""
        try:
            cfg = self._collect_stability_config()
        except ValueError as exc:
            QMessageBox.warning(self, "Stability Table", f"Invalid stability table value:\n{exc}")
            return
        self._stability_engine.set_stability_config(cfg)
        self._populate_stability_table(cfg)

    @pyqtSlot()
    def _on_save_configuration(self) -> None:
        """Save the current engine configuration to the machine YAML file."""
        try:
            self._stability_engine.set_stability_config(self._collect_stability_config())
            self.store_preferences()
            self._secondary_connection.store_preferences()
            path = self._engine.save_configuration()
        except (Exception, ValueError) as exc:
            QMessageBox.critical(
                self,
                "Save Configuration",
                f"Failed to save configuration:\n{exc}",
            )
            return

        QMessageBox.information(
            self,
            "Save Configuration",
            f"Configuration saved to:\n{path}",
        )

    # ------------------------------------------------------------------
    # Chart tab slots
    # ------------------------------------------------------------------

    @pyqtSlot(int)
    def _on_duration_changed(self, index: int) -> None:
        """Update the chart scroll duration.

        Args:
            index (int):
                Index of the selected duration in the duration combo box.
        """
        self._chart_duration_min = self._duration_combo.itemData(index)
        self._chart_widget.set_rolling_time_window(self._chart_duration_min * 60.0)

    @pyqtSlot()
    def _on_clear_chart(self) -> None:
        """Clear all chart history buffers and remove all curve items."""
        self._chart_times.clear()
        self._chart_values.clear()
        self._legend_tree.clear()
        self._legend_items.clear()
        if hasattr(self, "_chart_widget"):
            self._chart_widget.clear_all()
        self._chart_curves.clear()


# ---------------------------------------------------------------------------
# Zone table widget
# ---------------------------------------------------------------------------

#: Column indices for the zone table.
_COL_UPPER = 0
_COL_P = 1
_COL_I = 2
_COL_D = 3
_COL_RAMP = 4
_COL_RANGE = 5
_COL_OUTPUT = 6

_ZONE_COLUMNS = [
    "Upper Bound (K)",
    "P",
    "I",
    "D",
    "Ramp Rate (K/min)",
    "Heater Range",
    "Heater Output (%)",
]


class _CryogenGroup(QGroupBox):
    """Controller-owned auxiliary outputs for the secondary instrument."""

    def __init__(self, session, caps):
        super().__init__("Secondary / Needle Valve / Gas Flow")
        self._session = session
        form = QFormLayout(self)
        self._position = PercentSliderWidget()
        form.addRow("Position:", self._position)
        self._auto = QCheckBox("Automatic gas flow")
        self._auto.setVisible(caps.has_gas_auto_mode)
        form.addRow(self._auto)
        self._apply = QPushButton("Apply")
        read = QPushButton("Read")
        row = QHBoxLayout()
        row.addWidget(read)
        row.addWidget(self._apply)
        form.addRow(row)
        self._apply.clicked.connect(self._write)
        self._auto.toggled.connect(self._set_auto)
        read.clicked.connect(self._read)
        self._read()

    def _write(self):
        session, position = self._session, self._position.value()
        self._apply.setEnabled(False)
        tasks_for(session).submit(
            self, "cryogen", session, lambda: session.set_needle_valve(position),
            lambda _result: self._apply.setEnabled(not self._auto.isChecked()),
            lambda error: QMessageBox.warning(self, "Secondary gas flow", str(error)), context="write",
        )

    def _set_auto(self, enabled):
        session = self._session
        tasks_for(session).submit(
            self, "gas-auto", session, lambda: session.set_gas_auto(enabled), lambda _result: None,
            lambda error: QMessageBox.warning(self, "Secondary gas flow", str(error)), context=enabled,
        )
        self._position.setEnabled(not enabled)
        self._apply.setEnabled(not enabled)

    def _read(self):
        self._position.setEnabled(False)
        self._apply.setEnabled(False)
        self._auto.setEnabled(False)
        self.repaint()
        session = self._session
        tasks_for(session).submit(
            self, "cryogen", session, lambda: read_session(session), self.update_state,
            lambda error: QMessageBox.warning(self, "Secondary gas flow", str(error)), context="read",
        )

    def update_state(self, state):
        if state is None:
            return
        if state.needle_valve is not None:
            self._position.setValue(state.needle_valve)
            self._position.setEnabled(not state.gas_auto_mode)
            self._apply.setEnabled(not state.gas_auto_mode)
        if state.gas_auto_mode is not None:
            self._auto.setEnabled(True)
            self._auto.blockSignals(True)
            self._auto.setChecked(state.gas_auto_mode)
            self._auto.blockSignals(False)
            self._position.setEnabled(not state.gas_auto_mode)
            self._apply.setEnabled(not state.gas_auto_mode)


class _ZoneTableWidget(QWidget):
    """Self-contained widget for viewing and editing a zone PID table.

    Displays a :class:`~PyQt6.QtWidgets.QTableWidget` with one row per zone
    entry.  Provides buttons to read the table from and write it to the
    connected temperature controller via the engine, and to serialise/
    deserialise the table as JSON.

    Args:
        engine (TemperatureControllerEngine):
            Engine instance used to read and write zone data.
        parent (QWidget | None):
            Optional Qt parent widget.
    """

    def __init__(
        self, engine: TemperatureControllerEngine, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._engine = engine
        self._loop: int = 1
        self._heater_range_labels: tuple[str, ...] = ()
        self._input_channels: list[int] = []
        self._build()

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def set_loop(self, loop: int, heater_range_labels: tuple[str, ...] = ()) -> None:
        """Set the active control loop number.

        Args:
            loop (int):
                Control loop number (1-based) whose zone table will be
                read or written.
        """
        if loop != self._loop:
            invalidate_request(self._engine, self, "table")
        self._loop = loop
        self._heater_range_labels = heater_range_labels

    def clear_table(self) -> None:
        """Remove all rows from the zone table."""
        invalidate_request(self._engine, self, "table")
        self._table.setRowCount(0)
        self._set_table_ready(False)
        self._input_channels.clear()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build(self) -> None:
        """Assemble the layout."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # Table
        self._table = QTableWidget(0, len(_ZONE_COLUMNS))
        self._table.setHorizontalHeaderLabels(_ZONE_COLUMNS)
        self._table.verticalHeader().setVisible(True)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setAlternatingRowColors(True)
        layout.addWidget(self._table)

        # Button row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)
        self._editing_buttons = []
        for label, slot in (
            ("Read", self._on_read),
            ("Apply", self._on_apply),
            ("Add Row", self._on_add_row),
            ("Remove Row", self._on_remove_row),
            ("Load JSON", self._on_load_json),
            ("Save JSON", self._on_save_json),
        ):
            btn = QPushButton(label)
            if label != "Read":
                self._editing_buttons.append(btn)
                btn.setEnabled(False)
            if label == "Apply":
                self._apply_button = btn
                btn.setEnabled(False)
            btn.clicked.connect(slot)
            btn_row.addWidget(btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

    def _set_table_ready(self, ready):
        """Keep table mutations unavailable while asynchronous work is outstanding."""
        self._table.setEnabled(ready)
        for button in self._editing_buttons:
            button.setEnabled(ready)

    # ------------------------------------------------------------------
    # Table helpers
    # ------------------------------------------------------------------

    def _populate_table(self, entries: list[ZoneEntry]) -> None:
        """Replace all table rows with *entries*.

        Args:
            entries (list[ZoneEntry]):
                Zone-table entries to display.
        """
        self._table.setRowCount(0)
        self._input_channels.clear()
        for i, entry in enumerate(entries):
            self._append_row(i + 1, entry)

    def _append_row(self, zone_number: int, entry: ZoneEntry | None = None) -> None:
        """Append one editable row to the table.

        Args:
            zone_number (int):
                Display-only zone index shown in the row header.
            entry (ZoneEntry | None):
                Initial values; when ``None`` all numeric fields default to
                ``0.0`` / ``0``.
        """
        row = self._table.rowCount()
        self._table.insertRow(row)

        # Zone number is the table's read-only vertical row header.
        self._table.setVerticalHeaderItem(row, QTableWidgetItem(str(zone_number)))
        self._input_channels.append(entry.input_channel if entry else 0)

        def _dspin(value: float, max_val: float = 1000.0, decimals: int = 3) -> QDoubleSpinBox:
            w = QDoubleSpinBox()
            w.setRange(0.0, max_val)
            w.setDecimals(decimals)
            w.setValue(value)
            w.setFrame(False)
            return w

        def _ispin(value: int, max_val: int = 9) -> QSpinBox:
            w = QSpinBox()
            w.setRange(0, max_val)
            w.setValue(value)
            w.setFrame(False)
            return w

        ub = entry.upper_bound if entry else 0.0
        p = entry.p if entry else 0.0
        i = entry.i if entry else 0.0
        d = entry.d if entry else 0.0
        ramp = entry.ramp_rate if entry else 0.0
        hr = entry.heater_range if entry else 0
        ho = entry.heater_output if entry else 0.0

        self._table.setCellWidget(row, _COL_UPPER, _dspin(ub, max_val=9999.0))
        self._table.setCellWidget(row, _COL_P, _dspin(p))
        self._table.setCellWidget(row, _COL_I, _dspin(i))
        self._table.setCellWidget(row, _COL_D, _dspin(d))
        self._table.setCellWidget(row, _COL_RAMP, _dspin(ramp, max_val=999.0))
        if self._heater_range_labels:
            range_combo = QComboBox()
            for index, label in enumerate(self._heater_range_labels):
                range_combo.addItem(label, index)
            selected = range_combo.findData(hr)
            range_combo.setCurrentIndex(selected if selected >= 0 else 0)
            self._table.setCellWidget(row, _COL_RANGE, range_combo)
        else:
            self._table.setCellWidget(row, _COL_RANGE, _ispin(hr))
        self._table.setCellWidget(row, _COL_OUTPUT, _dspin(ho, max_val=100.0))

    def _collect_entries(self) -> list[ZoneEntry]:
        """Read all rows from the table and return a list of :class:`ZoneEntry`.

        Returns:
            (list[ZoneEntry]):
                Zone-table entries built from the current cell widget values.
        """
        entries = []
        for row in range(self._table.rowCount()):
            entries.append(
                ZoneEntry(
                    upper_bound=self._double_value(row, _COL_UPPER),
                    p=self._double_value(row, _COL_P),
                    i=self._double_value(row, _COL_I),
                    d=self._double_value(row, _COL_D),
                    ramp_rate=self._double_value(row, _COL_RAMP),
                    heater_range=self._int_value(row, _COL_RANGE),
                    heater_output=self._double_value(row, _COL_OUTPUT),
                    input_channel=self._input_channels[row],
                )
            )
        return entries

    def _double_value(self, row: int, column: int) -> float:
        """Return a float value from the zone table."""
        widget = self._table.cellWidget(row, column)
        return widget.value() if widget is not None else 0.0

    def _int_value(self, row: int, column: int) -> int:
        """Return an integer value from the zone table."""
        widget = self._table.cellWidget(row, column)
        if isinstance(widget, QComboBox):
            return int(widget.currentData())
        return widget.value() if widget is not None else 0

    def _renumber_zones(self) -> None:
        """Refresh the read-only zone-number column after row additions/removals."""
        for row in range(self._table.rowCount()):
            self._table.setVerticalHeaderItem(row, QTableWidgetItem(str(row + 1)))

    # ------------------------------------------------------------------
    # Button slots
    # ------------------------------------------------------------------

    @pyqtSlot()
    def _on_read(self) -> None:
        """Read the zone table from the instrument via the engine."""
        self.request_read()

    def request_read(self, *, show_warning=True, completed=None):
        """Read the selected table on the temperature worker."""
        engine, loop = self._engine, self._loop
        ref = loop_ref(loop)
        session = engine.controller(ref.controller_id)
        self._set_table_ready(False)

        def done(entries):
            ready = entries is not None
            if ready:
                self._populate_table(entries)
            self._set_table_ready(ready)
            if not ready and show_warning:
                QMessageBox.warning(self, "Zone Table", "Could not read the zone table.")
            if completed is not None:
                completed(ready)

        def failed(error):
            if show_warning:
                QMessageBox.warning(self, "Zone Table", str(error))
            if completed is not None:
                completed(False)

        tasks_for(session).submit(self, "table", session, lambda: engine.get_zone_table(loop),
                                  done, failed, context=loop)

    def read_from_hardware(self, *, show_warning: bool = True) -> bool:
        """Read the active loop's zone table and update the editor."""
        self._set_table_ready(False)
        self.repaint()
        entries = self._engine.get_zone_table(self._loop)
        if entries is None:
            if show_warning:
                QMessageBox.warning(self, "Zone Table", "No instrument connected.")
            return False
        self._populate_table(entries)
        self._set_table_ready(True)
        return True

    @pyqtSlot()
    @_report_hardware_error
    def _on_apply(self) -> None:
        """Write the current table contents to the instrument via the engine."""
        entries = self._collect_entries()
        engine, loop = self._engine, self._loop
        session = engine.controller(loop_ref(loop).controller_id)
        self._set_table_ready(False)

        def done(_result):
            self._set_table_ready(True)

        tasks_for(session).submit(
            self, "table", session, lambda: engine.set_zone_table(loop, entries), done,
            lambda error: QMessageBox.warning(self, "Zone Table", str(error)), context=("write", loop),
        )

    @pyqtSlot()
    def _on_add_row(self) -> None:
        """Append a blank row to the table."""
        self._append_row(self._table.rowCount() + 1)

    @pyqtSlot()
    def _on_remove_row(self) -> None:
        """Remove the currently selected row (or the last row if none selected)."""
        selected = self._table.selectedItems()
        if selected:
            row = self._table.row(selected[0])
        else:
            row = self._table.rowCount() - 1
        if row >= 0:
            self._table.removeRow(row)
            self._input_channels.pop(row)
            self._renumber_zones()

    @pyqtSlot()
    def _on_load_json(self) -> None:
        """Load zone-table entries from a JSON file chosen by the user."""
        path, _ = QFileDialog.getOpenFileName(
            self, "Load Zone Table", "", "JSON files (*.json);;All files (*)"
        )
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            entries = [
                ZoneEntry(
                    upper_bound=float(item["upper_bound"]),
                    p=float(item["p"]),
                    i=float(item["i"]),
                    d=float(item["d"]),
                    ramp_rate=float(item["ramp_rate"]),
                    heater_range=int(item["heater_range"]),
                    heater_output=float(item["heater_output"]),
                    input_channel=int(item.get("input_channel", 0)),
                )
                for item in data
            ]
        except (OSError, KeyError, TypeError, ValueError) as exc:
            QMessageBox.critical(self, "Load Zone Table", f"Failed to load file:\n{exc}")
            return
        self._populate_table(entries)

    @pyqtSlot()
    def _on_save_json(self) -> None:
        """Save the current zone table to a JSON file chosen by the user."""
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Zone Table", "zone_table.json", "JSON files (*.json);;All files (*)"
        )
        if not path:
            return
        entries = self._collect_entries()
        data = [
            {
                "upper_bound": e.upper_bound,
                "p": e.p,
                "i": e.i,
                "d": e.d,
                "ramp_rate": e.ramp_rate,
                "heater_range": e.heater_range,
                "heater_output": e.heater_output,
                "input_channel": e.input_channel,
            }
            for e in entries
        ]
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        except OSError as exc:
            QMessageBox.critical(self, "Save Zone Table", f"Failed to save file:\n{exc}")


# ---------------------------------------------------------------------------
# Input settings widget
# ---------------------------------------------------------------------------

#: Human-readable sensor type labels for Lakeshore controllers.
_LAKESHORE_SENSOR_TYPES = [
    (0, "Disabled"),
    (1, "Diode"),
    (2, "PTC RTD"),
    (3, "NTC RTD"),
    (4, "Thermocouple"),
]

#: Human-readable temperature units labels.
_LAKESHORE_UNITS = [
    (1, "Kelvin"),
    (2, "Celsius"),
    (3, "Sensor"),
]
_MAX_CALIBRATION_CURVE = 60


class _InputSettingsWidget(QWidget):
    """Self-contained widget for viewing and editing a single input channel's settings.

    Displays sensor type, range, filter, and calibration curve assignment.
    Provides Read and Apply buttons to synchronise with the connected
    instrument via the engine.

    Args:
        engine (TemperatureControllerEngine):
            Engine instance used to read and write settings.
        parent (QWidget | None):
            Optional Qt parent widget.
    """

    def __init__(
        self, engine: TemperatureControllerEngine, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._engine = engine
        self._channel: str = "A"
        self._curve_names: dict[int, str] = {}
        self._build()

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def set_channel(self, channel: str) -> None:
        """Set the active sensor channel and reset the editor state.

        Changing channel clears the current form values so settings from a
        previously selected channel are not shown or applied inadvertently.

        Args:
            channel (str):
                Sensor channel identifier whose settings will subsequently
                be edited.
        """
        if channel == self._channel:
            return
        self._channel = channel
        self.clear()

    def set_curve_names(self, curve_names: dict[int, str]) -> None:
        """Update calibration-curve selector labels.

        Args:
            curve_names (dict[int, str]):
                Mapping from curve number to human-readable curve name.
        """
        selected_curve = self._selected_curve_number()
        self._curve_names = {}
        for number, name in curve_names.items():
            stripped_name = name.strip()
            if stripped_name:
                self._curve_names[number] = stripped_name
        self._rebuild_curve_options()
        self._set_selected_curve(selected_curve)

    def clear(self) -> None:
        """Reset all fields to their default/blank state."""
        self._sensor_type_combo.setCurrentIndex(0)
        self._autorange_check.setChecked(False)
        self._range_spin.setValue(0)
        self._compensation_check.setChecked(False)
        self._units_combo.setCurrentIndex(0)
        self._filter_enable_check.setChecked(False)
        self._filter_points_spin.setValue(1)
        self._filter_window_spin.setValue(0.0)
        self._set_selected_curve(0)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build(self) -> None:
        """Assemble the form layout."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        # Sensor type
        self._sensor_type_combo = QComboBox()
        for code, label in _LAKESHORE_SENSOR_TYPES:
            self._sensor_type_combo.addItem(label, code)
        form.addRow("Sensor type:", self._sensor_type_combo)

        # Autorange
        self._autorange_check = QCheckBox("Enabled")
        form.addRow("Autorange:", self._autorange_check)

        # Manual range
        self._range_spin = QSpinBox()
        self._range_spin.setRange(0, 15)
        self._range_spin.setToolTip("Manual range index (instrument-specific)")
        form.addRow("Range:", self._range_spin)

        # Compensation
        self._compensation_check = QCheckBox("Enabled")
        self._compensation_check.setToolTip("Current reversal compensation (diode/RTD inputs)")
        form.addRow("Compensation:", self._compensation_check)

        # Units
        self._units_combo = QComboBox()
        for code, label in _LAKESHORE_UNITS:
            self._units_combo.addItem(label, code)
        form.addRow("Units:", self._units_combo)

        # Filter separator
        filter_group = QGroupBox("Digital Filter")
        filter_form = QFormLayout(filter_group)

        self._filter_enable_check = QCheckBox("Enabled")
        filter_form.addRow("Filter:", self._filter_enable_check)

        self._filter_points_spin = QSpinBox()
        self._filter_points_spin.setRange(1, 200)
        self._filter_points_spin.setToolTip("Number of readings averaged (1 = no averaging)")
        filter_form.addRow("Points:", self._filter_points_spin)

        self._filter_window_spin = QDoubleSpinBox()
        self._filter_window_spin.setRange(0.0, 10.0)
        self._filter_window_spin.setDecimals(1)
        self._filter_window_spin.setSuffix(" %")
        self._filter_window_spin.setToolTip("Deviation window that resets the filter (0 = no windowing)")
        filter_form.addRow("Window:", self._filter_window_spin)

        # Curve number / name
        self._curve_combo = QComboBox()
        self._curve_combo.setToolTip("Calibration curve (0 = none)")
        self._rebuild_curve_options()
        form.addRow("Calibration curve:", self._curve_combo)

        layout.addLayout(form)
        layout.addWidget(filter_group)

        # Button row
        btn_row = QHBoxLayout()
        read_btn = QPushButton("Read")
        read_btn.setToolTip("Read input channel settings from the instrument")
        read_btn.clicked.connect(self._on_read)
        apply_btn = QPushButton("Apply")
        apply_btn.setToolTip("Write input channel settings to the instrument")
        apply_btn.clicked.connect(self._on_apply)
        btn_row.addWidget(read_btn)
        btn_row.addWidget(apply_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

    # ------------------------------------------------------------------
    # Button slots
    # ------------------------------------------------------------------

    @pyqtSlot()
    def _on_read(self) -> None:
        """Read input channel settings from the instrument via the engine."""
        settings = self._engine.get_input_channel_settings(self._channel)
        if settings is None:
            QMessageBox.warning(self, "Input Settings", "No instrument connected or read failed.")
            return
        self._populate_from_settings(settings)

    @pyqtSlot()
    @_report_hardware_error
    def _on_apply(self) -> None:
        """Write current input channel settings to the instrument via the engine."""
        settings = self._collect_settings()
        self._engine.set_input_channel_settings(self._channel, settings)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _populate_from_settings(self, settings: InputChannelSettings) -> None:
        """Update form widgets from *settings*.

        Args:
            settings (InputChannelSettings):
                Settings read from the instrument.
        """
        if settings.sensor_type is not None:
            idx = self._sensor_type_combo.findData(settings.sensor_type)
            if idx >= 0:
                self._sensor_type_combo.setCurrentIndex(idx)
        if settings.autorange is not None:
            self._autorange_check.setChecked(settings.autorange)
        if settings.range_ is not None:
            self._range_spin.setValue(settings.range_)
        if settings.compensation is not None:
            self._compensation_check.setChecked(settings.compensation)
        if settings.units is not None:
            idx = self._units_combo.findData(settings.units)
            if idx >= 0:
                self._units_combo.setCurrentIndex(idx)
        if settings.filter_enabled is not None:
            self._filter_enable_check.setChecked(settings.filter_enabled)
        if settings.filter_points is not None:
            self._filter_points_spin.setValue(settings.filter_points)
        if settings.filter_window is not None:
            self._filter_window_spin.setValue(settings.filter_window)
        if settings.curve_number is not None:
            self._set_selected_curve(settings.curve_number)

    def _collect_settings(self) -> InputChannelSettings:
        """Build an :class:`InputChannelSettings` from the current form values.

        Returns:
            (InputChannelSettings):
                Settings ready to be sent to the instrument.
        """
        return InputChannelSettings(
            sensor_type=self._sensor_type_combo.currentData(),
            autorange=self._autorange_check.isChecked(),
            range_=self._range_spin.value(),
            compensation=self._compensation_check.isChecked(),
            units=self._units_combo.currentData(),
            filter_enabled=self._filter_enable_check.isChecked(),
            filter_points=self._filter_points_spin.value(),
            filter_window=self._filter_window_spin.value(),
            curve_number=self._selected_curve_number(),
        )

    def _rebuild_curve_options(self) -> None:
        """Populate the calibration-curve selector from cached names.

        Curve 0 is always present as the "no curve assigned" option.
        """
        self._curve_combo.blockSignals(True)
        self._curve_combo.clear()
        for curve_number in range(0, _MAX_CALIBRATION_CURVE + 1):
            curve_name = self._curve_names.get(curve_number)
            label = f"{curve_name} ({curve_number})" if curve_name else str(curve_number)
            self._curve_combo.addItem(label, curve_number)
        self._curve_combo.blockSignals(False)

    def _selected_curve_number(self) -> int:
        """Return the currently selected calibration-curve number."""
        data = self._curve_combo.currentData()
        return int(data) if data is not None else 0

    def _set_selected_curve(self, curve_number: int) -> None:
        """Select *curve_number* in the calibration-curve combo box."""
        index = self._curve_combo.findData(int(curve_number))
        self._curve_combo.setCurrentIndex(index if index >= 0 else 0)


# ---------------------------------------------------------------------------
# Multi-channel input settings table
# ---------------------------------------------------------------------------

_INPUT_SETTING_ROWS = (
    ("sensor_type", "Sensor type"),
    ("autorange", "Autorange"),
    ("range", "Range"),
    ("compensation", "Compensation"),
    ("units", "Units"),
    ("filter_enabled", "Digital filter"),
    ("filter_points", "Filter points"),
    ("filter_window", "Filter window (%)"),
    ("curve_number", "Calibration curve"),
)


class _InputSettingsTableWidget(QWidget):
    """Edit all available sensor input settings in adjacent table columns."""

    _ROWS = _INPUT_SETTING_ROWS

    def __init__(
        self, engine: TemperatureControllerEngine, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._engine = engine
        self._channels: tuple[str, ...] = ()
        self._curve_names: dict[int, str] = {}
        self._editors: dict[str, dict[str, QWidget]] = {}
        self._build()

    def _build(self) -> None:
        """Build the settings table and shared read/write actions."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._table = QTableWidget(len(self._ROWS), 0)
        self._table.setVerticalHeaderLabels([label for _, label in self._ROWS])
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._table.setAlternatingRowColors(True)
        self._table.setFixedHeight(self._table.horizontalHeader().height() +
                                   sum(self._table.rowHeight(i) for i in range(self._table.rowCount())) + 8)
        self._table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        layout.addWidget(self._table, stretch=1)

        buttons = QHBoxLayout()
        read_button = QPushButton("Read All")
        read_button.setToolTip("Read input settings for every sensor channel")
        read_button.clicked.connect(self._on_read)
        write_button = QPushButton("Write All")
        self._write_button = write_button
        write_button.setToolTip("Write input settings for every sensor channel")
        write_button.clicked.connect(self._on_write)
        buttons.addWidget(read_button)
        buttons.addWidget(write_button)
        buttons.addStretch()
        layout.addLayout(buttons)

    def set_channels(self, channels: tuple[str, ...]) -> None:
        """Rebuild the table with one column for each input channel."""
        invalidate_request(self._engine, self, "inputs")
        self._table.setEnabled(False)
        self._write_button.setEnabled(False)
        self._channels = tuple(channels)
        self._editors.clear()
        self._table.setColumnCount(len(self._channels))
        self._table.setHorizontalHeaderLabels(list(self._channels))
        for column, channel in enumerate(self._channels):
            editors = self._make_channel_editors()
            self._editors[channel] = editors
            for row, (key, _label) in enumerate(self._ROWS):
                self._table.setCellWidget(row, column, editors[key])
        # Cell widgets can increase row heights after construction. Size the
        # bounded table using their final hints, including the header/frame.
        self._table.resizeRowsToContents()
        self._table.setFixedHeight(
            self._table.horizontalHeader().sizeHint().height()
            + sum(self._table.rowHeight(row) for row in range(self._table.rowCount()))
            + 2 * self._table.frameWidth()
        )

    def set_curve_names(self, curve_names: dict[int, str]) -> None:
        """Use controller-reported names in every calibration-curve selector."""
        self._curve_names = {
            number: name.strip() for number, name in curve_names.items() if name.strip()
        }
        for editors in self._editors.values():
            combo = editors["curve_number"]
            selected = combo.currentData()
            self._populate_curve_combo(combo)
            index = combo.findData(selected)
            combo.setCurrentIndex(index if index >= 0 else 0)

    def clear(self) -> None:
        """Remove all channel columns and their editor widgets."""
        self.set_channels(())

    def read_all(self, *, show_warning: bool = True) -> bool:
        """Read every channel from hardware and populate successful columns."""
        self._table.setEnabled(False)
        self._write_button.setEnabled(False)
        self.repaint()
        failed = []
        for channel in self._channels:
            settings = self._engine.get_input_channel_settings(channel)
            if settings is None:
                failed.append(channel)
            else:
                self._populate_channel(channel, settings)
        if failed and show_warning:
            QMessageBox.warning(
                self,
                "Input Settings",
                f"Could not read input settings for: {', '.join(failed)}.",
            )
        ready = bool(self._channels) and not failed
        self._table.setEnabled(ready)
        self._write_button.setEnabled(ready)
        return ready

    def write_all(self) -> None:
        """Write every channel's current table values to the hardware."""
        for channel in self._channels:
            self._engine.set_input_channel_settings(channel, self._collect_channel(channel))

    @pyqtSlot()
    def _on_read(self) -> None:
        self.request_read()

    def request_read(self, *, show_warning=True, completed=None):
        """Fetch input settings and curve names without accessing widgets in a worker."""
        engine, channels = self._engine, self._channels
        self._table.setEnabled(False)
        self._write_button.setEnabled(False)
        if hasattr(self, "_snapshots"):
            self._snapshots.clear()

        def read():
            names = engine.get_calibration_curve_names()
            settings = {channel: engine.get_input_channel_settings(channel) for channel in channels}
            return names, settings

        def done(result):
            names, settings = result
            self.set_curve_names(names)
            for channel, value in settings.items():
                if value is not None:
                    self._populate_channel(channel, value)
            ready = bool(channels) and all(value is not None for value in settings.values())
            self._table.setEnabled(ready)
            self._write_button.setEnabled(ready)
            if not ready and show_warning:
                QMessageBox.warning(self, "Input Settings", "Could not read all input settings.")
            if completed is not None:
                completed(ready)

        def failed(error):
            if show_warning:
                QMessageBox.warning(self, "Input Settings", str(error))
            if completed is not None:
                completed(False)

        tasks_for(engine).submit(self, "inputs", engine, read, done, failed, context=channels)

    @pyqtSlot()
    @_report_hardware_error
    def _on_write(self) -> None:
        engine = self._engine
        settings = {channel: self._collect_channel(channel) for channel in self._channels}
        changes = {channel: value for channel, value in settings.items()
                   if any(getattr(value, field.name) is not None for field in fields(value))}
        if not changes:
            return
        self._table.setEnabled(False)
        self._write_button.setEnabled(False)
        if hasattr(self, "_snapshots"):
            for channel in changes:
                self._snapshots.pop(channel, None)

        def write():
            readbacks = {}
            for channel, value in changes.items():
                engine.set_input_channel_settings(channel, value)
                readbacks[channel] = engine.get_input_channel_settings(channel)
                if readbacks[channel] is None:
                    raise RuntimeError(f"Input {channel} was written but readback failed. Use Read All.")
            return readbacks

        def done(readbacks):
            for channel, value in readbacks.items():
                if value is not None:
                    self._populate_channel(channel, value)
            ready = bool(settings) and all(value is not None for value in readbacks.values())
            self._table.setEnabled(ready)
            self._write_button.setEnabled(ready)
            if not ready:
                QMessageBox.warning(self, "Input Settings", "Settings were written but readback failed. Use Read All.")

        tasks_for(engine).submit(
            self, "inputs", engine, write, done,
            lambda error: QMessageBox.warning(self, "Input Settings", str(error)), context="write",
        )

    def _make_channel_editors(self) -> dict[str, QWidget]:
        """Create one complete set of editors for a channel column."""
        sensor_type = QComboBox()
        for code, label in _LAKESHORE_SENSOR_TYPES:
            sensor_type.addItem(label, code)

        autorange = QCheckBox("Enabled")
        range_spin = QSpinBox()
        range_spin.setRange(0, 15)
        compensation = QCheckBox("Enabled")

        units = QComboBox()
        for code, label in _LAKESHORE_UNITS:
            units.addItem(label, code)

        filter_enabled = QCheckBox("Enabled")
        filter_points = QSpinBox()
        filter_points.setRange(1, 200)
        filter_window = QDoubleSpinBox()
        filter_window.setRange(0.0, 10.0)
        filter_window.setDecimals(1)
        filter_window.setSuffix(" %")

        curve_number = QComboBox()
        self._populate_curve_combo(curve_number)
        return {
            "sensor_type": sensor_type,
            "autorange": autorange,
            "range": range_spin,
            "compensation": compensation,
            "units": units,
            "filter_enabled": filter_enabled,
            "filter_points": filter_points,
            "filter_window": filter_window,
            "curve_number": curve_number,
        }

    def _populate_curve_combo(self, combo: QComboBox) -> None:
        """Populate one calibration-curve selector."""
        combo.clear()
        for number in range(_MAX_CALIBRATION_CURVE + 1):
            name = self._curve_names.get(number)
            combo.addItem(f"{name} ({number})" if name else str(number), number)

    def _populate_channel(self, channel: str, settings: InputChannelSettings) -> None:
        """Populate one channel column from a hardware settings snapshot."""
        editors = self._editors[channel]
        for key, value in (
            ("sensor_type", settings.sensor_type),
            ("units", settings.units),
            ("curve_number", settings.curve_number),
        ):
            if value is not None:
                combo = editors[key]
                index = combo.findData(value)
                if index >= 0:
                    combo.setCurrentIndex(index)
        for key, value in (
            ("autorange", settings.autorange),
            ("compensation", settings.compensation),
            ("filter_enabled", settings.filter_enabled),
        ):
            if value is not None:
                editors[key].setChecked(value)
        for key, value in (
            ("range", settings.range_),
            ("filter_points", settings.filter_points),
            ("filter_window", settings.filter_window),
        ):
            if value is not None:
                editors[key].setValue(value)

    def _collect_channel(self, channel: str) -> InputChannelSettings:
        """Build an input-settings snapshot from one channel column."""
        editors = self._editors[channel]
        return InputChannelSettings(
            sensor_type=editors["sensor_type"].currentData(),
            autorange=editors["autorange"].isChecked(),
            range_=editors["range"].value(),
            compensation=editors["compensation"].isChecked(),
            units=editors["units"].currentData(),
            filter_enabled=editors["filter_enabled"].isChecked(),
            filter_points=editors["filter_points"].value(),
            filter_window=editors["filter_window"].value(),
            curve_number=editors["curve_number"].currentData(),
        )


# ---------------------------------------------------------------------------
# Per-loop control group widget
# ---------------------------------------------------------------------------


class _LoopControlGroup(QGroupBox):
    """A group box containing all control inputs for a single PID loop.

    Args:
        loop (int):
            Loop number (1-based).
        engine (TemperatureControllerEngine):
            Engine instance to send commands to.
        caps (ControllerCapabilities):
            Capability descriptor of the connected driver, used to populate
            the heater range combo and the input-channel selector.
    """

    def __init__(self, loop: int, engine: TemperatureControllerEngine, caps: ControllerCapabilities) -> None:
        super().__init__(f"Loop {loop}")
        self._loop = loop
        self._engine = engine
        self._caps = caps
        self._build()

    def _build(self) -> None:
        """Build the form layout."""
        layout = QVBoxLayout(self)
        self._settings_body = QWidget()
        form = QFormLayout(self._settings_body)
        self._build_readback_rows(form)
        self._build_control_rows(form)
        self._build_pid_row(form)
        layout.addWidget(self._settings_body)
        buttons = QFormLayout()
        layout.addLayout(buttons)
        self._build_button_row(buttons)
        # Apply initial visibility based on the default mode selection.
        self._update_mode_visibility(self._mode_combo.currentData())
        self._settings_body.setEnabled(False)
        self._apply_button.setEnabled(False)

    def _build_readback_rows(self, form: QFormLayout) -> None:
        """Add live-readback label rows to *form*."""
        self._setpoint_label = QLabel("—")
        self._heater_label = QLabel("—")
        self._mode_label = QLabel("—")
        form.addRow("Setpoint (live):", self._setpoint_label)
        form.addRow("Heater output:", self._heater_label)
        form.addRow("Mode (live):", self._mode_label)

        self._channel_combo = QComboBox()
        driver = self._engine.connected_driver
        method = getattr(driver, "get_loop_input_channels", None)
        channels = method(self._loop) if method else self._caps.input_channels
        for ch in channels:
            self._channel_combo.addItem(ch, ch)
        form.addRow("Control sensor:", self._channel_combo)

    def _build_control_rows(self, form: QFormLayout) -> None:
        """Add setpoint, mode, ramp, heater-range and manual-output rows to *form*."""
        self._sp_spin = SISpinBox()
        self._sp_spin.setOpts(
            bounds=(self._caps.min_temperature if self._caps.min_temperature is not None else 0.0,
                    self._caps.max_temperature if self._caps.max_temperature is not None else 1000.0),
            decimals=3, suffix="K", siPrefix=True)
        self._sp_row_label = QLabel("New setpoint:")
        form.addRow(self._sp_row_label, self._sp_spin)

        self._mode_combo = QComboBox()
        for mode in ControlMode:
            if self._caps.control_modes and mode not in self._caps.control_modes:
                continue
            if mode is ControlMode.ZONE and not self._caps.has_zone and mode not in self._caps.control_modes:
                continue
            if mode is ControlMode.OPEN_LOOP and not self._caps.has_manual_heater_output:
                continue
            self._mode_combo.addItem(mode.value.replace("_", " ").title(), mode)
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow("Control mode:", self._mode_combo)

        self._ramp_enable = QCheckBox("Enable")
        self._ramp_rate_spin = SISpinBox()
        self._ramp_rate_spin.setOpts(bounds=(0.0, 100.0), decimals=3, suffix="K/min", siPrefix=True)
        self._ramp_rate_spin.setMinimumWidth(self.fontMetrics().horizontalAdvance("100.000 K/min") + 32)
        ramp_row = QHBoxLayout()
        ramp_row.addWidget(self._ramp_enable)
        ramp_row.addWidget(self._ramp_rate_spin)
        self._ramp_widget = QWidget()
        self._ramp_widget.setLayout(ramp_row)
        self._ramp_row_label = QLabel("Ramp:")
        form.addRow(self._ramp_row_label, self._ramp_widget)

        self._heater_range_label = QLabel("Heater range:")
        range_labels = self._caps.heater_range_labels.get(self._loop, ())
        if range_labels:
            self._heater_range_combo = QComboBox()
            for idx, label in enumerate(range_labels):
                self._heater_range_combo.addItem(label, idx)
            self._heater_range_spin = None
            form.addRow(self._heater_range_label, self._heater_range_combo)
        else:
            self._heater_range_spin = QSpinBox()
            self._heater_range_spin.setRange(0, 5)
            self._heater_range_spin.setToolTip("Heater range index (0 = off; instrument-specific)")
            self._heater_range_combo = None
            form.addRow(self._heater_range_label, self._heater_range_spin)

        self._manual_output_spin = PercentSliderWidget()
        self._manual_output_spin.setToolTip(
            "Manual heater output percentage for open-loop control"
        )
        self._manual_output_label = QLabel("Manual output:")
        form.addRow(self._manual_output_label, self._manual_output_spin)

    def _build_pid_row(self, form: QFormLayout) -> None:
        """Add PID spin boxes row to *form*."""
        self._pid_p_spin = SISpinBox()
        self._pid_p_spin.setOpts(bounds=(0.0, 1000.0), decimals=3)
        self._pid_i_spin = SISpinBox()
        self._pid_i_spin.setOpts(bounds=(0.0, 1000.0), decimals=3)
        self._pid_d_spin = SISpinBox()
        self._pid_d_spin.setOpts(bounds=(0.0, 1000.0), decimals=3)
        pid_row = QFormLayout()
        pid_row.setContentsMargins(0, 0, 0, 0)
        for label, spin in (("P:", self._pid_p_spin), ("I:", self._pid_i_spin), ("D:", self._pid_d_spin)):
            spin.setMinimumWidth(self.fontMetrics().horizontalAdvance("1000.000") + 32)
            pid_row.addRow(label, spin)
        self._pid_widget = QWidget()
        self._pid_widget.setLayout(pid_row)
        self._pid_row_label = QLabel("PID:")
        form.addRow(self._pid_row_label, self._pid_widget)

    def _build_button_row(self, form: QFormLayout) -> None:
        """Add Apply/Read button row to *form*."""
        btn_row = QHBoxLayout()
        read_btn = QPushButton("Read")
        read_btn.setToolTip("Read all loop settings from the instrument and update this panel")
        read_btn.clicked.connect(self._on_read)
        apply_btn = QPushButton("Apply")
        self._apply_button = apply_btn
        apply_btn.setToolTip("Send all loop settings to the instrument")
        apply_btn.clicked.connect(self._on_apply_all)
        btn_row.addWidget(read_btn)
        btn_row.addWidget(apply_btn)
        btn_row.addStretch()
        form.addRow("", btn_row)

    # --- Mode visibility ---

    @pyqtSlot(int)
    def _on_mode_changed(self, _index: int) -> None:
        """Update widget visibility when the user selects a different control mode.

        Args:
            _index (int):
                Index of the newly selected item in the mode combo box (unused;
                the mode is read back via :meth:`~PyQt6.QtWidgets.QComboBox.currentData`).
        """
        self._update_mode_visibility(self._mode_combo.currentData())

    def _update_mode_visibility(self, mode: ControlMode | None) -> None:
        """Show or hide control widgets based on *mode*.

        The rules applied are:

        * **Off / Monitor**: heater range, setpoint, ramp, and PID are hidden
          because the loop is inactive or only observing.
        * **Open Loop**: setpoint and ramp are hidden (there is no PID feedback);
          the manual-output spin box becomes visible so the operator can drive a
          fixed heater output.  PID is hidden.
        * **Zone**: setpoint, ramp, and heater range remain visible; the PID
          spin boxes are shown but made read-only because PID gains are
          determined by the zone table rather than the operator.
        * **Closed Loop**: all control widgets are visible and editable.

        Args:
            mode (ControlMode | None):
                The mode to apply.  ``None`` is treated identically to
                :attr:`~ControlMode.OFF`.
        """
        off_like = mode in (ControlMode.OFF, ControlMode.MONITOR, None)
        open_loop = mode == ControlMode.OPEN_LOOP
        zone = mode == ControlMode.ZONE

        sp_visible = not off_like and not open_loop
        self._sp_row_label.setVisible(sp_visible)
        self._sp_spin.setVisible(sp_visible)

        ramp_visible = self._caps.has_ramp and not off_like and not open_loop
        self._ramp_row_label.setVisible(ramp_visible)
        self._ramp_widget.setVisible(ramp_visible)

        heater_range_visible = (
            self._caps.has_heater_range and not off_like
            and (self._caps.heater_range_loops is None or self._loop in self._caps.heater_range_loops)
        )
        self._heater_range_label.setVisible(heater_range_visible)
        heater_range_widget = (
            self._heater_range_combo
            if self._heater_range_combo is not None
            else self._heater_range_spin
        )
        if heater_range_widget is not None:
            heater_range_widget.setVisible(heater_range_visible)

        pid_visible = self._caps.has_pid and not off_like and not open_loop
        self._pid_row_label.setVisible(pid_visible)
        self._pid_widget.setVisible(pid_visible)
        pid_editable = pid_visible and not zone
        self._pid_p_spin.setEnabled(pid_editable)
        self._pid_i_spin.setEnabled(pid_editable)
        self._pid_d_spin.setEnabled(pid_editable)

        self._manual_output_label.setVisible(open_loop)
        self._manual_output_spin.setVisible(open_loop)

    # --- Live update ---

    def update_live(
        self,
        setpoint: float,
        heater_output: float,
        mode,
        *,
        heater_range: int | None = None,
        input_channel: str | None = None,
    ) -> None:
        """Refresh live-readback labels from the engine polling state.

        Only the read-only status labels are updated here; editable control
        widgets (mode combo, heater range, input channel, PID, ramp) are
        intentionally not overwritten during live polling to avoid disrupting
        values the user may be in the process of editing.  Use the **Read**
        button to populate the editable fields with the current hardware state.

        Args:
            setpoint (float):
                Current setpoint in Kelvin.
            heater_output (float):
                Current heater output percentage.
            mode (ControlMode | None):
                Current control mode.

        Keyword Parameters:
            heater_range (int | None):
                Current heater range index — provided for potential future use
                but not reflected in the editable range widget during live
                polling.
            input_channel (str | None):
                Current input channel — provided for potential future use but
                not reflected in the editable channel widget during live
                polling.
        """
        self._setpoint_label.setText(f"{setpoint:.3f} K")
        self._heater_label.setText(f"{heater_output:.1f} %")
        mode_text = mode.value.replace("_", " ").title() if mode is not None else "—"
        self._mode_label.setText(mode_text)

    # --- Apply / Read slots ---

    @pyqtSlot()
    @_report_hardware_error
    def _on_apply_all(self) -> None:
        """Send all loop settings to the engine in a single call."""
        mode = self._mode_combo.currentData()
        channel = self._channel_combo.currentData()
        heater_range = (
            self._heater_range_combo.currentData()
            if self._heater_range_combo is not None
            else self._heater_range_spin.value()
        )
        settings = dict(
            setpoint=self._sp_spin.value(),
            mode=mode,
            input_channel=channel,
            ramp_enabled=self._ramp_enable.isChecked(),
            ramp_rate=self._ramp_rate_spin.value(),
            pid_p=self._pid_p_spin.value(),
            pid_i=self._pid_i_spin.value(),
            pid_d=self._pid_d_spin.value(),
            heater_range=heater_range,
        )
        engine, loop = self._engine, self._loop
        manual = self._manual_output_spin.value()
        self._settings_body.setEnabled(False)
        self._apply_button.setEnabled(False)

        def write():
            engine.set_all_loop_settings(loop, **settings)
            if mode == ControlMode.OPEN_LOOP:
                engine.set_manual_heater_output(loop, manual)

        def done(_result):
            self._settings_body.setEnabled(True)
            self._apply_button.setEnabled(True)

        tasks_for(engine).submit(self, "loop", engine, write, done,
                                 lambda error: QMessageBox.warning(self, "Loop settings", str(error)),
                                 context=("write", loop))

    @pyqtSlot()
    def _on_read(self) -> None:
        """Query the hardware for all loop settings and update the UI."""
        self.request_read(show_warning=True)

    def request_read(self, *, show_warning=False):
        """Schedule a loop-settings read with GUI-only completion."""
        engine, loop = self._engine, self._loop
        self._settings_body.setEnabled(False)
        self._apply_button.setEnabled(False)

        def done(settings):
            if settings is not None:
                self._apply_loop_settings(settings)
            elif show_warning:
                QMessageBox.warning(self, "Loop settings", "Could not read the loop's Kelvin settings.")

        def failed(error):
            if show_warning:
                QMessageBox.warning(self, "Loop settings", str(error))

        tasks_for(engine).submit(self, "loop", engine, lambda: engine.get_loop_settings(loop),
                                 done, failed, context=loop)

    def read_from_hardware(self) -> bool:
        """Query the hardware for all loop settings and update the UI."""
        self._settings_body.setEnabled(False)
        self._apply_button.setEnabled(False)
        self.repaint()
        settings = self._engine.get_loop_settings(self._loop)
        if settings is None:
            return False
        self._apply_loop_settings(settings)
        return True

    def _apply_loop_settings(self, settings):
        """Populate the editor from a completed settings read on the GUI thread."""
        # Setpoint
        self._sp_spin.blockSignals(True)
        self._sp_spin.setValue(settings.setpoint)
        self._sp_spin.blockSignals(False)
        # Control mode — update visibility before re-enabling signals so that
        # the visibility slot fires once with the final mode value.
        self._mode_combo.blockSignals(True)
        idx = self._mode_combo.findData(settings.mode)
        if idx >= 0:
            self._mode_combo.setCurrentIndex(idx)
        self._mode_combo.blockSignals(False)
        self._update_mode_visibility(settings.mode)
        # Input channel
        ch_idx = self._channel_combo.findData(settings.input_channel)
        if ch_idx >= 0:
            self._channel_combo.setCurrentIndex(ch_idx)
        # Ramp
        self._ramp_enable.setChecked(settings.ramp_enabled)
        self._ramp_rate_spin.blockSignals(True)
        self._ramp_rate_spin.setValue(settings.ramp_rate)
        self._ramp_rate_spin.blockSignals(False)
        # PID
        self._pid_p_spin.blockSignals(True)
        self._pid_i_spin.blockSignals(True)
        self._pid_d_spin.blockSignals(True)
        self._pid_p_spin.setValue(settings.pid_p)
        self._pid_i_spin.setValue(settings.pid_i)
        self._pid_d_spin.setValue(settings.pid_d)
        self._pid_p_spin.blockSignals(False)
        self._pid_i_spin.blockSignals(False)
        self._pid_d_spin.blockSignals(False)
        # Heater range
        if settings.heater_range is not None:
            if self._heater_range_combo is not None:
                r_idx = self._heater_range_combo.findData(settings.heater_range)
                if r_idx >= 0:
                    self._heater_range_combo.setCurrentIndex(r_idx)
            elif self._heater_range_spin is not None:
                self._heater_range_spin.setValue(settings.heater_range)
        # Manual heater output (only meaningful in OPEN_LOOP mode)
        if settings.manual_output is not None:
            self._manual_output_spin.blockSignals(True)
            self._manual_output_spin.setValue(settings.manual_output)
            self._manual_output_spin.blockSignals(False)
        self._settings_body.setEnabled(True)
        self._apply_button.setEnabled(True)
        return True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _line_edit(placeholder: str = "") -> QWidget:
    """Return a QLineEdit-like widget via QWidget (avoids import cycle).

    Args:
        placeholder (str):
            Placeholder text.

    Returns:
        (QWidget):
            A line-edit widget.
    """
    from qtpy.QtWidgets import QLineEdit

    w = QLineEdit()
    w.setPlaceholderText(placeholder)
    w.setText(placeholder)
    return w
