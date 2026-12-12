"""Main application window for the Stoner Measurement application."""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from os.path import abspath
from pathlib import Path
from traceback import format_exception_only
from typing import Any
from uuid import uuid4

from qtpy.QtCore import QSettings, QSize, Qt
from qtpy.QtGui import QAction, QIcon, QKeySequence, QPixmap
from qtpy.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStatusBar,
    QStyle,
    QToolBar,
    QVBoxLayout,
)

from stoner_measurement.app_config import (
    console_font_size_setting,
    default_data_directory,
    editor_font_size_setting,
    font_size_setting,
    load_app_config,
    theme_setting,
    toolbar_icon_size_setting,
)
from stoner_measurement.core.plugin_manager import PluginManager
from stoner_measurement.core.sequence_engine import ScriptFailure, SequenceEngine
from stoner_measurement.qt_compat import pyqtSlot
from stoner_measurement.resources import (
    find_predefined_sequence,
    find_sequence_template,
    find_toolbar_icon,
    load_toolbar_config,
)
from stoner_measurement.ui.data_manager import DataManagerWindow
from stoner_measurement.ui.engine_status_indicators import EngineActivityStatusWidget
from stoner_measurement.ui.icons import (
    make_data_manager_icon,
    make_generate_icon,
    make_log_icon,
    make_magnet_icon,
    make_motor_icon,
    make_pause_icon,
    make_pressure_icon,
    make_run_icon,
    make_stop_icon,
    make_temperature_icon,
    make_watch_icon,
    make_xray_icon,
)
from stoner_measurement.ui.log_viewer import LogViewerWindow
from stoner_measurement.ui.main_window import MainWindow
from stoner_measurement.ui.script_error_dialog import ScriptErrorDialog
from stoner_measurement.ui.settings_dialog import SettingsDialog
from stoner_measurement.ui.theme import (
    apply_application_font,
    colour,
    status_bar_stylesheet,
    theme_name,
)
from stoner_measurement.ui.value_watch import ValueWatchWindow
from stoner_measurement.user_guide import open_user_guide

logger = logging.getLogger(__name__)

_RECENT_SEQUENCES_KEY = "recentFiles/sequences"
_RECENT_SCRIPTS_KEY = "recentFiles/scripts"
_RECENT_FILE_LIMIT = 10

# Backward-compatible status-bar colour constants retained for tests and
# external imports. These mirror the current theme token defaults at import
# time.
_STATUS_BACKGROUND_DEFAULT_COLOR = colour("status_default")
_STATUS_BACKGROUND_RUNNING_COLOR = colour("status_running")
_STATUS_BACKGROUND_PAUSED_COLOR = colour("status_paused")
_STATUS_BACKGROUND_ERROR_COLOR = colour("status_error")


class SequenceView:
    """Live view of the current sequence tree exposed in the console namespace."""

    def __init__(self, steps_provider) -> None:
        self._steps_provider = steps_provider

    @property
    def steps(self):
        """Return the current nested sequence-step structure."""
        return self._steps_provider()

    @property
    def top_level_plugins(self) -> list:
        """Return the plugin instance from each top-level sequence step."""
        result = []
        for step in self.steps:
            plugin_or_name = step[0] if isinstance(step, tuple) else step
            result.append(plugin_or_name)
        return result

    @property
    def plugins(self) -> list:
        """Return all plugin instances in the sequence tree."""
        result = []

        def visit(plugin):
            result.append(plugin)
            members = getattr(plugin, "member_plugins", None)
            if callable(members):
                for child in members():
                    visit(child)

        for plugin in self.top_level_plugins:
            visit(plugin)
        return result

    def full_refresh(self) -> None:
        """Recursively refresh all plugins in the current sequence."""
        for plugin in self.top_level_plugins:
            refresh = getattr(plugin, "full_refresh", None)
            if callable(refresh):
                refresh()


@dataclass
class SequenceDocument:
    """Serialized state and file metadata for one open measurement sequence."""

    document_id: str
    display_name: str
    data: dict[str, Any]
    path: Path | None = None
    clean_digest: str = ""


class MeasurementApp(QMainWindow):
    """Top-level application window.

    Composes the :class:`MainWindow` central widget and wires together the
    :class:`~stoner_measurement.core.plugin_manager.PluginManager` and
    :class:`~stoner_measurement.core.sequence_engine.SequenceEngine`.

    The window provides:

    * A **menu bar** with File, Sequence, View and Help menus.
    * A **toolbar** with Run, Pause, Stop, Generate Code, Open and Save actions.
    * A **status bar** that reflects engine status messages.

    When plugins are loaded, instances are automatically injected into the
    engine namespace under sanitised variable names (e.g. the ``"dummy"``
    entry-point plugin becomes ``dummy`` in the script namespace).
    :class:`~stoner_measurement.plugins.command.PlotTraceCommand` instances
    have their ``plot_trace`` signals wired to the plot widget so that data
    can be sent to the plot from within a sequence.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Stoner Measurement")
        self._measurement_details: tuple[str, str, str] | None = None
        self.setMinimumSize(QSize(1200, 700))

        # Core objects ---------------------------------------------------------
        self._plugin_manager = PluginManager()
        self._engine = SequenceEngine(parent=self)
        self._app_config = load_app_config()

        # Tracks which plugins have been wired to the engine / plot so they can
        # be cleanly removed when the plugin list changes.
        self._engine_plugins: dict[str, object] = {}

        # Open measurement sequences share one live editor. Inactive documents
        # are retained as serialized sequence dictionaries.
        self._sequence_documents: dict[str, SequenceDocument] = {}
        self._active_sequence_id: str | None = None
        self._untitled_sequence_counter = 0
        self._sequence_switching = False

        # Central widget -------------------------------------------------------
        self._main_window = MainWindow(
            plugin_manager=self._plugin_manager, display_settings=QSettings()
        )
        self.setCentralWidget(self._main_window)

        # Borrow the host's stable service so producers share one GUI dispatcher.
        from stoner_measurement.ui.plotting_bridge import LegacyPlotFacade

        self._plot_service = self._main_window.plot_display_host.service
        self._main_window.plot_display_host.idle_check = lambda: self._engine.is_plot_idle
        self._engine.plot_client = self._plot_service
        self._engine.plot_widget = LegacyPlotFacade(self._plot_service)
        self._engine.plot_display_host = self._main_window.plot_display_host
        self._engine.preferred_display_plugin = self._main_window.plot_display_host.factory_id
        self._main_window.dock_panel.sequence_display_plugin = lambda: (
            self._engine.preferred_display_plugin
        )

        # Log viewer (created before actions so actions can reference it) ------
        self._log_viewer = LogViewerWindow(parent=None)
        self._engine.log_handler.record_emitted.connect(self._log_viewer.append_record)

        self._value_watch = ValueWatchWindow(
            engine=self._engine,
            parent=None,
            snap_reference_widget=self._main_window.tabs,
        )
        self._data_manager = DataManagerWindow(engine=self._engine, parent=None)
        self._data_manager.trace_plotted.connect(self._on_data_manager_trace_plotted)

        # Temperature control panel (hidden initially) -------------------------
        from stoner_measurement.ui.temperature_panel import TemperatureControlPanel

        self._temp_panel = TemperatureControlPanel(parent=None, sequence_engine=self._engine)

        # Magnet control panel (hidden initially) ------------------------------
        from stoner_measurement.ui.magnet_panel import MagnetControlPanel

        self._magnet_panel = MagnetControlPanel(parent=None, sequence_engine=self._engine)

        # Motor control panel (hidden initially) -------------------------------
        from stoner_measurement.ui.motor_panel import MotorControlPanel

        self._motor_panel = MotorControlPanel(parent=None)

        # Pressure control panel (hidden initially) ----------------------------
        from stoner_measurement.ui.pressure_panel import PressureControlPanel

        self._pressure_panel = PressureControlPanel(parent=None, sequence_engine=self._engine)

        # X-ray diffractometer panel (hidden initially) -----------------------
        from stoner_measurement.ui.xray_panel import XrayControlPanel

        self._xray_panel = XrayControlPanel(parent=None)

        # Status bar -----------------------------------------------------------
        self._status_bar = QStatusBar()
        self.setStatusBar(self._status_bar)
        self._engine_activity_status = EngineActivityStatusWidget(self._status_bar)
        self._status_bar.addPermanentWidget(self._engine_activity_status)
        self._wire_engine_activity_status()
        self._show_status_message("Ready")
        self._engine.status_changed.connect(self._on_engine_status_changed)
        self._engine.script_failed.connect(self._show_script_failure)
        self._engine.execution_progress.connect(self._on_engine_status_changed)
        self._engine.measurement_details_changed.connect(self._on_measurement_details_changed)
        self._selection_script_pane = None
        self._engine.script_finished.connect(self._discard_selection_script)

        # Wire the console to the engine --------------------------------------
        console = self._main_window.script_tab.console
        console.connect_engine(self._engine)
        self._engine.status_changed.connect(console.write)

        # Connect plugin manager so plugins are synced to the engine ----------
        self._plugin_manager.plugins_changed.connect(self._on_plugins_changed)

        # Wire sequence step selection → config panel -------------------------
        # Use an intermediate slot so step plugins are synced into the engine
        # namespace (and _traces rebuilt) before the config widget is shown.
        self._main_window.dock_panel.plugin_selected.connect(self._on_plugin_selected_for_config)
        self._main_window.dock_panel.run_selection_requested.connect(self._on_run_selection)
        self._main_window.dock_panel.sequence_structure_changed.connect(
            self._sync_sequence_steps_to_engine
        )
        self._main_window.sequence_tabs.currentChanged.connect(self._on_sequence_tab_changed)
        self._main_window.sequence_tabs.tabCloseRequested.connect(self._close_sequence_tab)
        self._main_window.sequence_tabs.tabMoved.connect(self._on_sequence_tab_moved)

        # Build the UI before discovering plugins (so signals are in place) ---
        self._build_actions()
        self._build_menu_bar()
        self._main_window.tabs.currentChanged.connect(self._on_tab_changed)
        self._on_tab_changed(self._main_window.tabs.currentIndex())
        self._build_toolbar()
        self._initialise_feature_registry()
        self._apply_app_config()

        # Update window title when the active script tab changes --------------
        self._main_window.script_tab._script_tabs.currentChanged.connect(  # noqa: SLF001
            lambda _: self._update_window_title()
        )

        self._shutdown_in_progress = False
        QApplication.instance().aboutToQuit.connect(self.shutdown)  # type: ignore[union-attr]

        self._restore_settings()

        # Discover plugins (emits plugins_changed → _on_plugins_changed) ------
        self._plugin_manager.discover()

        # Load the template sequence (or empty sequence if none configured) ----
        template_migrated = self._load_template_sequence()
        data = self._current_sequence_data()
        document = self._new_sequence_document(
            data,
            migrated=template_migrated,
        )
        self._add_sequence_document(document, activate=False)
        self._active_sequence_id = document.document_id
        self._main_window.sequence_tabs.setCurrentIndex(0)
        self._refresh_sequence_tab_titles()
        self._update_window_title()

    def _initialise_feature_registry(self) -> None:
        """Collect per-feature UI objects so visibility is driven from one registry."""
        self._feature_ui = {
            "temperature": {
                "action": self._act_show_temp_panel,
                "make_safe_action": self._act_make_safe_temp,
                "stop_action": self._act_stop_temp_engine,
                "menu_action": self._temperature_menu.menuAction(),
                "indicator": self._engine_activity_status.temperature_indicator,
                "panel": self._temp_panel,
            },
            "magnetic_field": {
                "action": self._act_show_magnet_panel,
                "make_safe_action": self._act_make_safe_magnet,
                "stop_action": self._act_stop_magnet_engine,
                "menu_action": self._magnet_menu.menuAction(),
                "indicator": self._engine_activity_status.magnet_indicator,
                "panel": self._magnet_panel,
            },
            "motor_position": {
                "action": self._act_show_motor_panel,
                "make_safe_action": self._act_make_safe_motor,
                "stop_action": self._act_stop_motor_engine,
                "menu_action": self._motor_menu.menuAction(),
                "indicator": self._engine_activity_status.motor_indicator,
                "panel": self._motor_panel,
            },
            "pressure": {
                "action": self._act_show_pressure_panel,
                "make_safe_action": self._act_make_safe_pressure,
                "stop_action": self._act_stop_pressure_engine,
                "menu_action": self._pressure_menu.menuAction(),
                "indicator": self._engine_activity_status.pressure_indicator,
                "panel": self._pressure_panel,
            },
            "xray": {
                "action": self._act_show_xray_panel,
                "make_safe_action": self._act_make_safe_xray,
                "stop_action": self._act_stop_xray_engine,
                "menu_action": self._xray_menu.menuAction(),
                "indicator": self._engine_activity_status.xray_indicator,
                "panel": self._xray_panel,
            },
        }

    def _feature_enabled(self, feature: str) -> bool:
        return bool(self._app_config.get("features", {}).get(feature, True))

    def _on_make_all_safe(self) -> None:
        """Start Make Safe for each enabled controller with an available action."""
        for feature, entry in self._feature_ui.items():
            action = entry["make_safe_action"]
            if self._feature_enabled(feature) and action.isEnabled():
                action.trigger()

    def _plugin_is_visible(self, _ep_name: str, plugin: object) -> bool:
        required = getattr(plugin, "controller_features", frozenset())
        return all(self._feature_enabled(feature) for feature in required)

    def _apply_app_config(self) -> None:
        """Apply the current application config to plugin visibility and UI affordances."""
        app = QApplication.instance()
        if app is not None:
            apply_application_font(app, font_size_setting(config=self._app_config))
        if hasattr(self, "_toolbar"):
            size = toolbar_icon_size_setting(config=self._app_config)
            self._toolbar.setIconSize(QSize(size, size))
            self._refresh_generated_toolbar_icons(size)
        self._plugin_manager.set_plugin_filter(self._plugin_is_visible)
        any_engine_visible = False
        for feature, entry in self._feature_ui.items():
            enabled = self._feature_enabled(feature)
            any_engine_visible = any_engine_visible or enabled
            entry["action"].setVisible(enabled)
            entry["stop_action"].setVisible(enabled)
            entry["menu_action"].setVisible(enabled)
            entry["indicator"].setVisible(enabled)
            if not enabled:
                entry["panel"].close()
        self._engines_menu.menuAction().setVisible(any_engine_visible)

    # ------------------------------------------------------------------
    # Plugin synchronisation
    # ------------------------------------------------------------------

    def _wire_engine_activity_status(self) -> None:
        """Connect background controller engine signals to status-bar indicators."""
        temp_engine = self._temp_panel._engine  # noqa: SLF001
        magnet_engine = self._magnet_panel._engine  # noqa: SLF001
        motor_engine = self._motor_panel._engine  # noqa: SLF001
        pressure_engine = self._pressure_panel._engine  # noqa: SLF001
        xray_engine = self._xray_panel._engine  # noqa: SLF001

        status = self._engine_activity_status

        temp_engine.publisher.engine_status_changed.connect(status.set_temperature_status)
        temp_engine.publisher.poll_activity.connect(status.blink_temperature)
        status.set_temperature_status(temp_engine.status)
        status.temperature_indicator.set_safe_state_reader(lambda: temp_engine.is_safe)

        magnet_engine.publisher.engine_status_changed.connect(status.set_magnet_status)
        magnet_engine.publisher.poll_activity.connect(status.blink_magnet)
        status.set_magnet_status(magnet_engine.status)
        status.magnet_indicator.set_safe_state_reader(lambda: magnet_engine.is_safe)

        motor_engine.publisher.engine_status_changed.connect(status.set_motor_status)
        motor_engine.publisher.poll_activity.connect(status.blink_motor)
        status.set_motor_status(motor_engine.status)
        status.motor_indicator.set_safe_state_reader(lambda: motor_engine.is_safe)

        pressure_engine.publisher.engine_status_changed.connect(status.set_pressure_status)
        pressure_engine.publisher.poll_activity.connect(status.blink_pressure)
        status.set_pressure_status(pressure_engine.status)

        xray_engine.publisher.engine_status_changed.connect(status.set_xray_status)
        xray_engine.publisher.poll_activity.connect(status.blink_xray)
        status.set_xray_status(xray_engine.status)
        for engine in (pressure_engine, xray_engine):
            engine.publisher.make_safe_unavailable.connect(
                self._show_make_safe_reminder, Qt.ConnectionType.QueuedConnection
            )

        status.temperature_indicator.set_context_menu_builder(
            lambda: self._build_engine_indicator_menu(
                "Temperature controller",
                temp_engine,
                status.temperature_indicator.status_text,
            )
        )
        status.magnet_indicator.set_context_menu_builder(
            lambda: self._build_engine_indicator_menu(
                "Magnet controller",
                magnet_engine,
                status.magnet_indicator.status_text,
            )
        )
        status.motor_indicator.set_context_menu_builder(
            lambda: self._build_engine_indicator_menu(
                "Motor controller",
                motor_engine,
                status.motor_indicator.status_text,
            )
        )
        status.pressure_indicator.set_context_menu_builder(
            lambda: self._build_engine_indicator_menu(
                "Pressure controller",
                pressure_engine,
                status.pressure_indicator.status_text,
            )
        )
        status.xray_indicator.set_context_menu_builder(
            lambda: self._build_engine_indicator_menu(
                "X-ray diffractometer",
                xray_engine,
                status.xray_indicator.status_text,
            )
        )

    def _build_engine_indicator_menu(
        self,
        engine_label: str,
        engine: object,
        status_text: str,
    ) -> QMenu:
        """Return the context menu used by a status-bar engine indicator."""
        from stoner_measurement.temperature_control.engine import TemperatureControllerEngine

        menu = QMenu(self)

        can_connect = status_text in {"disconnected", "error"}
        can_disconnect = status_text not in {"disconnected", "stopped"}
        if isinstance(engine, TemperatureControllerEngine):
            can_connect = status_text != "stopped" and any(
                engine.controller_enabled(slot) and session.connected_driver is None
                for slot, session in engine.controllers.items()
            )
            can_disconnect = any(
                session.connected_driver is not None for session in engine.controllers.values()
            )

        connect_action = menu.addAction("Connect")
        connect_action.setEnabled(can_connect)
        connect_action.triggered.connect(
            lambda: self._connect_engine_from_indicator(engine_label, engine)
        )

        disconnect_action = menu.addAction("Disconnect")
        disconnect_action.setEnabled(can_disconnect)
        disconnect_action.triggered.connect(
            lambda: self._disconnect_engine_from_indicator(engine_label, engine)
        )
        return menu

    def _connect_engine_from_indicator(self, engine_label: str, engine: object) -> None:
        """Connect an engine from its persisted preferred settings."""
        from stoner_measurement.temperature_control.engine import TemperatureControllerEngine

        if isinstance(engine, TemperatureControllerEngine):
            from stoner_measurement.ui.temperature_tasks import tasks_for

            for slot, session in engine.controllers.items():
                if not engine.controller_enabled(slot) or session.connected_driver is not None:
                    continue
                tasks_for(engine).submit(
                    self, ("temperature-connection", slot), session,
                    session.connect_preferred_driver, lambda _result: None,
                    lambda error, slot=slot: QMessageBox.warning(
                        self, "Temperature Connect", f"{slot.capitalize()} controller: {error}"
                    ), lifecycle=True,
                )
            return
        try:
            engine.connect_preferred_driver()
        except Exception as exc:
            QMessageBox.warning(
                self,
                f"{engine_label} Connect",
                f"Could not connect {engine_label.lower()}.\n\n{exc}",
            )

    def _disconnect_engine_from_indicator(self, engine_label: str, engine: object) -> None:
        """Disconnect an engine so it stops polling hardware."""
        from stoner_measurement.temperature_control.engine import TemperatureControllerEngine

        if isinstance(engine, TemperatureControllerEngine):
            from stoner_measurement.ui.temperature_tasks import tasks_for

            for slot, session in engine.controllers.items():
                tasks_for(engine).submit(
                    self, ("temperature-connection", slot), session,
                    session.disconnect_instrument, lambda _result: None,
                    lambda error, slot=slot: QMessageBox.warning(
                        self, "Temperature Disconnect", f"{slot.capitalize()} controller: {error}"
                    ), lifecycle=True,
                )
            return
        try:
            engine.disconnect_instrument()
        except Exception as exc:
            QMessageBox.warning(
                self,
                f"{engine_label} Disconnect",
                f"Could not disconnect {engine_label.lower()}.\n\n{exc}",
            )

    @pyqtSlot(str)
    def _show_make_safe_reminder(self, message: str) -> None:
        """Show the controller's reminder without delaying sequence cleanup."""
        dialog = QMessageBox(QMessageBox.Icon.Warning, "Make Safe", message, QMessageBox.StandardButton.Ok, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setModal(False)
        dialog.show()

    def _on_plugin_selected_for_config(self, plugin: object) -> None:
        """Sync sequence-step plugins into the engine namespace, then show config.

        This intermediate slot is wired to
        :attr:`~stoner_measurement.ui.dock_panel.DockPanel.plugin_selected`.
        Before delegating to :meth:`~stoner_measurement.ui.config_panel.ConfigPanel.show_plugin`
        it calls :meth:`_sync_sequence_steps_to_engine` so that the ``_traces``
        and ``_values`` catalogs in the engine namespace reflect the current
        sequence steps.  This ensures that command-plugin configuration widgets
        (such as :class:`~stoner_measurement.plugins.command.PlotTraceCommand`)
        can populate their dropdowns from the live trace catalogue even before
        a sequence has been run.

        Args:
            plugin (object):
                The plugin instance selected in the sequence editor, or ``None``
                when the selection is cleared.
        """
        self._sync_sequence_steps_to_engine()
        self._main_window.config_panel.show_plugin(plugin)  # type: ignore[arg-type]
        self._update_disable_action(plugin)

    def _sync_sequence_steps_to_engine(self) -> None:
        """Inject sequence-step plugins into the engine namespace and rebuild catalogs.

        Traverses every step in the current sequence (including nested sub-steps)
        and, for each plugin instance that is not yet attached to the engine,
        sets its :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.sequence_engine`
        to this application's engine.  The ``_traces`` and ``_values`` entries
        in the engine namespace are then rebuilt from both the base plugins
        (registered via :meth:`~stoner_measurement.core.sequence_engine.SequenceEngine.add_plugin`)
        and the step plugins discovered here.

        This makes the trace catalogue available to configuration widgets (e.g.
        :class:`~stoner_measurement.plugins.command.PlotTraceCommand`) which
        read ``engine_namespace["_traces"]`` to populate their dropdowns.

        Notes:
            Step plugins are attached to the engine so that
            ``engine_namespace`` becomes functional in their configuration
            widgets.  The catalog is rebuilt by
            :meth:`~stoner_measurement.core.sequence_engine.SequenceEngine.update_step_plugin_catalog`,
            which includes contributions from both base plugins and the
            step plugins passed here.
        """
        from stoner_measurement.plugins.base_plugin import BasePlugin

        step_plugins: list[BasePlugin] = []

        def _process(steps: list) -> None:
            """Recursively collect step plugins and attach them to the engine."""
            for step in steps:
                if isinstance(step, tuple):
                    step_plugin, sub_steps = step
                    _process(sub_steps)
                else:
                    step_plugin = step
                if isinstance(step_plugin, BasePlugin):
                    if step_plugin.sequence_engine is None:
                        step_plugin.sequence_engine = self._engine
                    step_plugins.append(step_plugin)

        _process(self._main_window.dock_panel.sequence_steps)

        self._engine._namespace["sequence"] = SequenceView(  # noqa: SLF001
            lambda: self._main_window.dock_panel.sequence_steps
        )

        self._engine.update_step_plugin_catalog(step_plugins)

    def _on_plugins_changed(self) -> None:
        """Synchronise the engine namespace with the current plugins."""
        current = self._plugin_manager.plugins

        # Remove plugins that are no longer registered ----------------------
        for ep_name in list(self._engine_plugins):
            if ep_name not in current:
                old_plugin = self._engine_plugins.pop(ep_name)
                self._engine.remove_plugin(ep_name)
                if hasattr(old_plugin, "instance_name_changed"):
                    try:
                        old_plugin.instance_name_changed.disconnect()
                    except (TypeError, RuntimeError):
                        pass

        # Add plugins that are newly registered -----------------------------
        for ep_name, plugin in current.items():
            if ep_name not in self._engine_plugins:
                self._engine.add_plugin(ep_name, plugin)
                self._engine_plugins[ep_name] = plugin
                if hasattr(plugin, "instance_name_changed"):
                    plugin.instance_name_changed.connect(
                        lambda _, new, ep=ep_name: self._engine.rename_plugin(ep, new)
                    )

    # ------------------------------------------------------------------
    # Disable / enable action helpers
    # ------------------------------------------------------------------

    def _update_disable_action(self, plugin: object) -> None:
        """Update the toggle-disable action label and enabled state.

        Called whenever the sequence-step selection changes (via
        :attr:`~stoner_measurement.ui.dock_panel.DockPanel.plugin_selected`).
        When *plugin* is a
        :class:`~stoner_measurement.plugins.base_plugin.BasePlugin` instance
        (single-item selection) the action is enabled and its label reflects
        the plugin's current :attr:`~stoner_measurement.plugins.base_plugin.BasePlugin.disabled`
        state.  Otherwise the action is disabled.

        Args:
            plugin (object):
                The selected plugin, or ``None`` when nothing is selected or
                multiple steps are selected.
        """
        from stoner_measurement.plugins.base_plugin import BasePlugin

        if isinstance(plugin, BasePlugin):
            self._act_toggle_disable.setEnabled(True)
            label = "Enable Plugin" if plugin.disabled else "Disable Plugin"
            self._act_toggle_disable.setText(label)
        else:
            self._act_toggle_disable.setEnabled(False)
            self._act_toggle_disable.setText("Disable Plugin")

    def _on_toggle_disable(self) -> None:
        """Toggle the disabled state of the selected sequence step(s).

        Delegates to
        :meth:`~stoner_measurement.ui.dock_panel.DockPanel.toggle_disable_selected_steps`.
        """
        self._main_window.dock_panel.toggle_disable_selected_steps()

    # ------------------------------------------------------------------
    # Action construction
    # ------------------------------------------------------------------

    def _build_actions(self) -> None:
        """Create all QAction instances used by the menu bar and toolbar."""
        style = QApplication.style()
        self._build_file_actions(style)
        self._build_sequence_actions(style)
        self._build_edit_actions()
        self._build_view_actions()

    def _show_status_message(
        self,
        message: str,
        background_colour: str = colour("status_default"),
    ) -> None:
        """Show a status-bar message and apply a coloured background.

        Args:
            message (str):
                Text to show in the status bar.
            background_colour (str):
                CSS colour value used for the status bar background.
        """
        self._status_bar.showMessage(message)
        self._status_bar.setStyleSheet(status_bar_stylesheet(background_colour))

    def _on_engine_status_changed(self, status: str) -> None:
        """Update status text and colour in response to sequence-engine status changes.

        Args:
            status (str):
                Current sequence engine state string.
        """
        colour_by_status = {
            "Running": colour("status_running"),
            "Paused": colour("status_paused"),
            "Error": colour("status_error"),
        }
        background_colour = colour("status_default")
        for state, status_colour in colour_by_status.items():
            if status.startswith(state):
                background_colour = status_colour
                break
        sequence_tabs_enabled = not (status.startswith("Running") or status.startswith("Paused"))
        self._main_window.sequence_tabs.setEnabled(sequence_tabs_enabled)
        if status in {"Error", "Stopped"}:
            # Keep unsuccessful one-off scripts for inspection, but never let
            # a later successful run discard them.
            self._selection_script_pane = None
        self._show_status_message(status, background_colour)

    @pyqtSlot(object)
    def _show_script_failure(self, failure: ScriptFailure) -> None:
        """Present the engine's diagnostic on the GUI thread."""
        if self._shutdown_in_progress:
            return
        dialog = ScriptErrorDialog(failure, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def _build_file_actions(self, style: QStyle) -> None:
        """Create file-related QAction instances."""
        self._act_new = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_FileIcon),
            "&New",
            self,
        )
        self._act_new.setShortcut(QKeySequence.StandardKey.New)
        self._act_new.triggered.connect(self._on_new)

        self._act_open = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_DialogOpenButton),
            "&Open…",
            self,
        )
        self._act_open.setShortcut(QKeySequence.StandardKey.Open)
        self._act_open.triggered.connect(self._on_open)

        self._act_import_data = QAction("Import Sequence from &Data…", self)
        self._act_import_data.setStatusTip(
            "Reconstruct a measurement sequence from metadata in a saved data file"
        )
        self._act_import_data.triggered.connect(self._on_import_sequence_from_data)

        self._act_save = QAction(
            style.standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton),
            "&Save",
            self,
        )
        self._act_save.setShortcut(QKeySequence.StandardKey.Save)
        self._act_save.triggered.connect(self._on_save)

        self._act_save_as = QAction("Save &As…", self)
        self._act_save_as.setShortcut(QKeySequence.StandardKey.SaveAs)
        self._act_save_as.triggered.connect(self._on_save_as)

        self._act_close_tab = QAction("&Close Sequence Tab", self)
        self._act_close_tab.setShortcuts([QKeySequence("Ctrl+F4"), QKeySequence("Ctrl+W")])
        self._act_close_tab.setStatusTip("Close the current sequence tab")
        self._act_close_tab.triggered.connect(self._on_close_tab)
        # Compatibility alias retained for external callers and older tests.
        self._act_close_script_tab = self._act_close_tab

        self._act_exit = QAction("E&xit", self)
        self._act_exit.setShortcut(QKeySequence.StandardKey.Quit)
        self._act_exit.setStatusTip("Exit the application")
        self._act_exit.triggered.connect(self.close)

    def _build_sequence_actions(self, _style: QStyle) -> None:
        """Create sequence-related QAction instances."""
        del _style

        self._act_run = QAction(
            make_run_icon(),
            "&Run",
            self,
        )
        self._act_run.setShortcut(Qt.Key.Key_F5)
        self._act_run.setStatusTip("Run the current sequence or script")
        self._act_run.triggered.connect(self._on_run)

        self._act_pause = QAction(
            make_pause_icon(),
            "&Pause",
            self,
        )
        self._act_pause.setShortcut(Qt.Key.Key_F7)
        self._act_pause.setStatusTip("Pause or resume the running sequence")
        self._act_pause.triggered.connect(self._on_pause)

        self._act_stop = QAction(
            make_stop_icon(),
            "S&top",
            self,
        )
        self._act_stop.setShortcut(Qt.Key.Key_F6)
        self._act_stop.setStatusTip("Stop the running sequence")
        self._act_stop.triggered.connect(self._on_stop)

        self._act_generate = QAction(make_generate_icon(), "&Generate Code", self)
        self._act_generate.setStatusTip(
            "Render the current sequence steps as Python code in the editor"
        )
        self._act_generate.triggered.connect(self._on_load_to_editor)

    def _build_edit_actions(self) -> None:
        """Create edit-related QAction instances."""
        self._act_cut = QAction("Cu&t", self)
        self._act_cut.setShortcut(QKeySequence.StandardKey.Cut)
        self._act_cut.triggered.connect(self._on_cut)

        self._act_copy = QAction("&Copy", self)
        self._act_copy.setShortcut(QKeySequence.StandardKey.Copy)
        self._act_copy.triggered.connect(self._on_copy)

        self._act_paste = QAction("&Paste", self)
        self._act_paste.setShortcut(QKeySequence.StandardKey.Paste)
        self._act_paste.triggered.connect(self._on_paste)

        self._act_toggle_disable = QAction("Disable Plugin", self)
        self._act_toggle_disable.setStatusTip("Disable or re-enable the selected sequence step")
        self._act_toggle_disable.setEnabled(False)
        self._act_toggle_disable.triggered.connect(self._on_toggle_disable)

        self._act_settings = QAction("&Preferences…", self)
        self._act_settings.setShortcut(QKeySequence.StandardKey.Preferences)
        self._act_settings.setStatusTip("Configure application preferences")
        self._act_settings.setMenuRole(QAction.MenuRole.PreferencesRole)
        self._act_settings.triggered.connect(self._on_settings)

    def _build_view_actions(self) -> None:
        """Create view, engine panel, and help QAction instances."""
        self._act_view_measurement = QAction("&Measurement", self)
        self._act_view_measurement.setStatusTip("Switch to the Measurement tab")
        self._act_view_measurement.triggered.connect(
            lambda: self._main_window.tabs.setCurrentIndex(0)
        )

        self._act_view_editor = QAction("&Script Editor", self)
        self._act_view_editor.setStatusTip("Switch to the Script Editor tab")
        self._act_view_editor.triggered.connect(lambda: self._main_window.tabs.setCurrentIndex(1))

        self._act_show_log = QAction(make_log_icon(), "Show &Log", self)
        self._act_show_log.setShortcut(QKeySequence("Ctrl+L"))
        self._act_show_log.setStatusTip("Open the log viewer window")
        self._act_show_log.triggered.connect(self._on_show_log)

        self._act_show_value_watch = QAction(make_watch_icon(), "Show &Value Watch", self)
        self._act_show_value_watch.setShortcut(QKeySequence("Ctrl+Shift+L"))
        self._act_show_value_watch.setStatusTip("Open the live value watch window")
        self._act_show_value_watch.triggered.connect(self._on_show_value_watch)

        self._act_show_data_manager = QAction(make_data_manager_icon(), "Show &Data Manager", self)
        self._act_show_data_manager.setShortcut(QKeySequence("Ctrl+Shift+D"))
        self._act_show_data_manager.setStatusTip("Inspect, plot and save trace data")
        self._act_show_data_manager.triggered.connect(self._on_show_data_manager)

        self._act_show_temp_panel = QAction(
            make_temperature_icon(), "Show &Temperature Control", self
        )
        self._act_show_temp_panel.setStatusTip("Open the temperature controller panel")
        self._act_show_temp_panel.triggered.connect(self._on_show_temp_panel)

        self._act_make_safe_temp = self._temp_panel.make_safe_button.action

        self._act_stop_temp_engine = QAction("Stop Temperature &Engine", self)
        self._act_stop_temp_engine.setStatusTip(
            "Stop the temperature controller engine and disconnect hardware"
        )
        self._act_stop_temp_engine.triggered.connect(self._on_stop_temp_engine)

        self._act_show_magnet_panel = QAction(make_magnet_icon(), "Show &Magnet Control", self)
        self._act_show_magnet_panel.setStatusTip("Open the magnet controller panel")
        self._act_show_magnet_panel.triggered.connect(self._on_show_magnet_panel)

        self._act_make_safe_magnet = self._magnet_panel.make_safe_button.action

        self._act_stop_magnet_engine = QAction("Stop Magnet &Engine", self)
        self._act_stop_magnet_engine.setStatusTip(
            "Stop the magnet controller engine and disconnect hardware"
        )
        self._act_stop_magnet_engine.triggered.connect(self._on_stop_magnet_engine)

        self._act_show_motor_panel = QAction(make_motor_icon(), "Show &Motor Control", self)
        self._act_show_motor_panel.setStatusTip("Open the motor controller panel")
        self._act_show_motor_panel.triggered.connect(self._on_show_motor_panel)

        self._act_make_safe_motor = self._motor_panel.make_safe_button.action

        self._act_stop_motor_engine = QAction("Stop Motor &Engine", self)
        self._act_stop_motor_engine.setStatusTip(
            "Stop the motor controller engine and disconnect hardware"
        )
        self._act_stop_motor_engine.triggered.connect(self._on_stop_motor_engine)

        self._act_show_pressure_panel = QAction(
            make_pressure_icon(), "Show &Pressure Control", self
        )
        self._act_show_pressure_panel.setStatusTip("Open the pressure controller panel")
        self._act_show_pressure_panel.triggered.connect(self._on_show_pressure_panel)

        self._act_make_safe_pressure = self._pressure_panel.make_safe_button.action

        self._act_stop_pressure_engine = QAction("Stop Pressure &Engine", self)
        self._act_stop_pressure_engine.setStatusTip(
            "Stop the pressure controller engine and disconnect hardware"
        )
        self._act_stop_pressure_engine.triggered.connect(self._on_stop_pressure_engine)

        self._act_show_xray_panel = QAction(make_xray_icon(), "Show &X-ray Control", self)
        self._act_show_xray_panel.setStatusTip("Open the X-ray diffractometer panel")
        self._act_show_xray_panel.triggered.connect(self._on_show_xray_panel)

        self._act_make_safe_xray = self._xray_panel.make_safe_button.action

        self._act_stop_xray_engine = QAction("Stop X-ray &Engine", self)
        self._act_stop_xray_engine.setStatusTip(
            "Stop the X-ray controller engine and disconnect hardware"
        )
        self._act_stop_xray_engine.triggered.connect(self._on_stop_xray_engine)

        self._act_make_all_safe = QAction("Make All Safe", self)
        self._act_make_all_safe.setStatusTip("Run Make Safe for every controller enabled in Preferences")
        self._act_make_all_safe.triggered.connect(self._on_make_all_safe)

        self._act_user_guide = QAction("&User Guide", self)
        self._act_user_guide.setShortcut(QKeySequence("F1"))
        self._act_user_guide.setStatusTip("Open the offline User Guide")
        self._act_user_guide.triggered.connect(self._on_user_guide)

        self._act_about = QAction("&About", self)
        self._act_about.setStatusTip("Show information about this application")
        self._act_about.triggered.connect(self._on_about)

    # ------------------------------------------------------------------
    # Menu bar
    # ------------------------------------------------------------------

    @staticmethod
    def _add_recent_files_menu(
        file_menu: QMenu, title: str, settings_key: str, open_file: Callable[[Path], None]
    ) -> QAction:
        """Add a submenu backed by recent-file settings and return its action."""
        menu = file_menu.addMenu(title)
        menu.setToolTipsVisible(True)

        def populate() -> None:
            menu.clear()
            paths = QSettings().value(settings_key, [], type=list)
            if not paths:
                menu.addAction("No recent files").setEnabled(False)
            for filename in paths:
                path = Path(filename)
                action = menu.addAction(path.name.replace("&", "&&"))
                action.setData(filename)
                action.setToolTip(filename)
                action.setStatusTip(filename)

        def open_selected(action: QAction) -> None:
            if filename := action.data():
                open_file(Path(filename))

        menu.aboutToShow.connect(populate)
        menu.triggered.connect(open_selected)
        populate()
        return menu.menuAction()

    @staticmethod
    def _remember_recent_file(settings_key: str, path: Path) -> None:
        """Move a successfully opened or saved file to the front of its history."""
        path = Path(abspath(path))
        settings = QSettings()
        history = settings.value(settings_key, [], type=list)
        paths = [str(path), *(filename for filename in history if Path(filename) != path)]
        settings.setValue(settings_key, paths[:_RECENT_FILE_LIMIT])

    def _build_file_menu(self, file_menu: QMenu) -> None:
        """Populate the File menu with file actions and histories."""
        file_menu.addAction(self._act_new)
        file_menu.addAction(self._act_open)
        self._act_recent_sequences = self._add_recent_files_menu(
            file_menu, "Recent Sequences", _RECENT_SEQUENCES_KEY, self._open_measurement_file
        )
        self._act_recent_scripts = self._add_recent_files_menu(
            file_menu, "Recent Scripts", _RECENT_SCRIPTS_KEY, self._open_script_file
        )
        file_menu.addAction(self._act_import_data)
        file_menu.addAction(self._act_save)
        file_menu.addAction(self._act_save_as)
        file_menu.addAction(self._act_close_tab)
        file_menu.addSeparator()
        file_menu.addAction(self._act_exit)

    def _build_menu_bar(self) -> None:
        """Populate the menu bar with File, Sequence, View, Engines and Help menus."""
        menu_bar = self.menuBar()
        self._build_file_menu(menu_bar.addMenu("&File"))

        # Edit menu
        edit_menu = menu_bar.addMenu("&Edit")
        edit_menu.addAction(self._act_cut)
        edit_menu.addAction(self._act_copy)
        edit_menu.addAction(self._act_paste)
        edit_menu.addAction(self._act_toggle_disable)
        edit_menu.addSeparator()
        edit_menu.addAction(self._act_settings)

        # Sequence menu
        seq_menu = menu_bar.addMenu("&Sequence")
        seq_menu.addAction(self._act_run)
        seq_menu.addAction(self._act_pause)
        seq_menu.addAction(self._act_stop)
        seq_menu.addSeparator()
        seq_menu.addAction(self._act_generate)

        # View menu
        view_menu = menu_bar.addMenu("&View")
        view_menu.addAction(self._act_view_measurement)
        view_menu.addAction(self._act_view_editor)
        display_menu = view_menu.addMenu("Plot display")
        host = self._main_window.plot_display_host
        self._plot_display_actions = {}
        for factory_id, factory in host.registry.factories.items():
            action = display_menu.addAction(factory.name)
            self._plot_display_actions[factory_id] = action
            action.setCheckable(True)
            action.setChecked(factory_id == host.factory_id)
            action.triggered.connect(
                lambda _checked=False, name=factory_id: self._switch_plot_display(name)
            )
        display_menu.aboutToShow.connect(self._refresh_plot_display_menu)
        view_menu.addSeparator()
        view_menu.addAction(self._act_show_log)
        view_menu.addAction(self._act_show_value_watch)
        view_menu.addAction(self._act_show_data_manager)

        # Engines menu (contains per-engine submenus)
        self._engines_menu = menu_bar.addMenu("&Engines")
        self._engines_menu.addAction(self._act_make_all_safe)
        self._engines_menu.addSeparator()

        self._temperature_menu = self._engines_menu.addMenu(make_temperature_icon(), "&Temperature")
        self._temperature_menu.addAction(self._act_show_temp_panel)
        self._temperature_menu.addAction(self._act_make_safe_temp)
        self._temperature_menu.addSeparator()
        self._temperature_menu.addAction(self._act_stop_temp_engine)

        self._magnet_menu = self._engines_menu.addMenu(make_magnet_icon(), "&Magnet")
        self._magnet_menu.addAction(self._act_show_magnet_panel)
        self._magnet_menu.addAction(self._act_make_safe_magnet)
        self._magnet_menu.addSeparator()
        self._magnet_menu.addAction(self._act_stop_magnet_engine)

        self._motor_menu = self._engines_menu.addMenu(make_motor_icon(), "&Motor")
        self._motor_menu.addAction(self._act_show_motor_panel)
        self._motor_menu.addAction(self._act_make_safe_motor)
        self._motor_menu.addSeparator()
        self._motor_menu.addAction(self._act_stop_motor_engine)

        self._pressure_menu = self._engines_menu.addMenu(make_pressure_icon(), "&Pressure")
        self._pressure_menu.addAction(self._act_show_pressure_panel)
        self._pressure_menu.addAction(self._act_make_safe_pressure)
        self._pressure_menu.addSeparator()
        self._pressure_menu.addAction(self._act_stop_pressure_engine)

        self._xray_menu = self._engines_menu.addMenu(make_xray_icon(), "&X-ray")
        self._xray_menu.addAction(self._act_show_xray_panel)
        self._xray_menu.addAction(self._act_make_safe_xray)
        self._xray_menu.addSeparator()
        self._xray_menu.addAction(self._act_stop_xray_engine)
        # Help menu
        help_menu = menu_bar.addMenu("&Help")
        help_menu.addAction(self._act_user_guide)
        help_menu.addSeparator()
        help_menu.addAction(self._act_about)

    # ------------------------------------------------------------------
    # Toolbar
    # ------------------------------------------------------------------

    def _switch_plot_display(self, factory_id: str) -> None:
        """Select a display while idle and explain capability/hydration refusal."""
        host = self._main_window.plot_display_host
        previous_diagnostics = len(host.diagnostics)
        if not host.switch_display(factory_id):
            if host.switch_requires_reset:
                dialog = QMessageBox(self)
                dialog.setWindowTitle("Plot display")
                dialog.setIcon(QMessageBox.Icon.Warning)
                dialog.setText("The selected display cannot show the current plot state.")
                dialog.setInformativeText(
                    "Clear the plotted data, markers and axis configuration and switch "
                    "to a fresh display, or cancel to keep the current display. "
                    "Acquired measurement data is retained."
                )
                dialog.setDetailedText(host.diagnostics[-1])
                clear = dialog.addButton("Clear and switch", QMessageBox.ButtonRole.DestructiveRole)
                cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
                dialog.setDefaultButton(cancel)
                dialog.setEscapeButton(cancel)
                dialog.exec()
                if dialog.clickedButton() is clear and not host.switch_display(
                    factory_id, reset=True
                ):
                    QMessageBox.warning(self, "Plot display", host.diagnostics[-1])
            else:
                QMessageBox.warning(self, "Plot display", host.diagnostics[-1])
        else:
            messages = host.diagnostics[previous_diagnostics:]
            if messages:
                self.statusBar().showMessage(" ".join(messages), 10000)
        self._refresh_plot_display_menu()

        if host.factory_id == factory_id:
            self._engine.preferred_display_plugin = factory_id
            self._store_active_sequence()
            self._update_window_title()

    def _refresh_plot_display_menu(self) -> None:
        """Keep the current selection checked, including after a refused switch."""
        selected = self._main_window.plot_display_host.factory_id
        for factory_id, action in self._plot_display_actions.items():
            action.setChecked(factory_id == selected)

    def _build_toolbar(self) -> None:
        """Build the main toolbar."""
        toolbar = QToolBar("Main Toolbar", self)
        toolbar.setObjectName("mainToolbar")
        size = toolbar_icon_size_setting(config=self._app_config)
        toolbar.setIconSize(QSize(size, size))
        toolbar.setMovable(False)
        toolbar.setStyleSheet(
            "QToolBar::separator {"
            f" background-color: {colour('border_subtle')};"
            " width: 3px;"
            " margin: 8px 10px;"
            "}"
        )
        self.addToolBar(toolbar)

        toolbar.addAction(self._act_new)
        toolbar.addAction(self._act_open)
        toolbar.addAction(self._act_save)
        toolbar.addSeparator()
        toolbar.addAction(self._act_run)
        toolbar.addAction(self._act_pause)
        toolbar.addAction(self._act_stop)
        toolbar.addAction(self._act_generate)
        toolbar.addSeparator()
        toolbar.addAction(self._act_show_value_watch)
        toolbar.addAction(self._act_show_log)
        toolbar.addAction(self._act_show_data_manager)
        toolbar.addSeparator()
        toolbar.addAction(self._act_show_temp_panel)
        toolbar.addAction(self._act_show_magnet_panel)
        toolbar.addAction(self._act_show_motor_panel)
        toolbar.addAction(self._act_show_pressure_panel)
        toolbar.addAction(self._act_show_xray_panel)
        self._toolbar = toolbar
        self._configured_toolbar_items = []
        self._add_configured_toolbar_buttons()

    def _refresh_generated_toolbar_icons(self, size: int) -> None:
        """Regenerate programmatic toolbar icons at their requested pixel size."""
        factories = (
            (self._act_run, make_run_icon),
            (self._act_pause, make_pause_icon),
            (self._act_stop, make_stop_icon),
            (self._act_generate, make_generate_icon),
            (self._act_show_value_watch, make_watch_icon),
            (self._act_show_log, make_log_icon),
            (self._act_show_data_manager, make_data_manager_icon),
            (self._act_show_temp_panel, make_temperature_icon),
            (self._act_show_magnet_panel, make_magnet_icon),
            (self._act_show_motor_panel, make_motor_icon),
            (self._act_show_pressure_panel, make_pressure_icon),
            (self._act_show_xray_panel, make_xray_icon),
        )
        for action, factory in factories:
            action.setIcon(factory(size))

    def _load_toolbar_configuration(self) -> dict:
        return load_toolbar_config()

    def _find_toolbar_icon(self, name: str) -> QIcon:
        path = find_toolbar_icon(name)
        return QIcon(str(path)) if path is not None else QIcon()

    def _find_predefined_sequence(self, name: str) -> Path | None:
        return find_predefined_sequence(name)

    def _find_sequence_template(self) -> Path | None:
        return find_sequence_template()

    def _add_configured_toolbar_buttons(self) -> None:
        config = self._load_toolbar_configuration()
        buttons = config.get("buttons", [])
        if not buttons:
            return
        self._configured_toolbar_items.append(self._toolbar.addSeparator())
        for button in buttons:
            logger.debug("Loading toolbar button definition: %s", button)
            if button.get("separator"):
                self._configured_toolbar_items.append(self._toolbar.addSeparator())
                continue
            sequence = button.get("sequence")
            if not sequence:
                continue
            action = QAction(button.get("name", Path(sequence).stem), self)
            image = button.get("image")
            if image:
                action.setIcon(self._find_toolbar_icon(image))
            if button.get("tooltip"):
                action.setToolTip(button["tooltip"])
                action.setStatusTip(button["tooltip"])
            action.triggered.connect(
                lambda checked=False, seq=sequence: self._load_predefined_sequence(seq)
            )
            self._toolbar.addAction(action)
            self._configured_toolbar_items.append(action)

    def _refresh_configured_toolbar_buttons(self) -> None:
        """Remove and rebuild toolbar items loaded from toolbar.yaml."""
        for item in self._configured_toolbar_items:
            if isinstance(item, QAction):
                self._toolbar.removeAction(item)
            else:
                self._toolbar.removeAction(item)
        self._configured_toolbar_items = []
        self._add_configured_toolbar_buttons()

    def _load_predefined_sequence(self, sequence_name: str) -> None:
        path = self._find_predefined_sequence(sequence_name)
        if path is None:
            QMessageBox.warning(
                self, "Load Sequence", f"Could not locate predefined sequence '{sequence_name}'."
            )
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            _steps, migrated = self._sequence_steps_from_json(data)
        except (OSError, json.JSONDecodeError, KeyError, ImportError, AttributeError) as exc:
            QMessageBox.critical(self, "Load Sequence", f"Could not load sequence:\n{exc}")
            return
        if self._engine.is_running:
            return
        self._store_active_sequence()
        document = self._new_sequence_document(data, migrated=migrated)
        self._add_sequence_document(document)

    # ------------------------------------------------------------------
    # Tab-change handler — keeps action labels/tips in sync
    # ------------------------------------------------------------------

    # Tab indices (must match the order addTab() is called in MainWindow)
    _TAB_MEASUREMENT = 0
    _TAB_EDITOR = 1

    def _on_tab_changed(self, index: int) -> None:
        """Update action labels, status tips and visibility for the active tab."""
        self._act_recent_sequences.setVisible(index == self._TAB_MEASUREMENT)
        self._act_recent_scripts.setVisible(index == self._TAB_EDITOR)
        self._act_import_data.setVisible(index == self._TAB_MEASUREMENT)
        if index == self._TAB_MEASUREMENT:
            self._act_close_tab.setEnabled(True)
            self._act_close_tab.setText("&Close Sequence Tab")
            self._act_close_tab.setStatusTip("Close the current sequence tab")
            self._act_import_data.setEnabled(True)
            self._act_new.setText("&New Sequence")
            self._act_new.setStatusTip("Clear the measurement sequence and start a new one")
            self._act_open.setText("&Open Sequence…")
            self._act_open.setStatusTip("Open a saved measurement sequence from disk")
            self._act_save.setText("&Save Sequence")
            self._act_save.setStatusTip("Save the current measurement sequence")
            self._act_save_as.setText("Save Sequence &As…")
            self._act_save_as.setStatusTip("Save the current measurement sequence to a new file")
            self._act_run.setStatusTip(
                "Convert the measurement sequence to a script and execute it"
            )
            self._act_generate.setStatusTip(
                "Render the current sequence steps as Python code in the editor (without switching tabs)"
            )
            self._act_cut.setText("Cu&t Step")
            self._act_cut.setStatusTip("Cut the selected sequence step to the clipboard")
            self._act_copy.setText("&Copy Step")
            self._act_copy.setStatusTip("Copy the selected sequence step to the clipboard")
            self._act_paste.setText("&Paste Step")
            self._act_paste.setStatusTip("Paste the sequence step from the clipboard")
        elif index == self._TAB_EDITOR:
            self._act_close_tab.setEnabled(True)
            self._act_close_tab.setText("&Close Script Tab")
            self._act_close_tab.setStatusTip("Close the current script tab")
            self._act_import_data.setEnabled(False)
            self._act_new.setText("&New Script")
            self._act_new.setStatusTip("Clear the sequence editor and start a new script")
            self._act_open.setText("&Open Script…")
            self._act_open.setStatusTip("Open a Python sequence script from disk")
            self._act_save.setText("&Save Script")
            self._act_save.setStatusTip("Save the current sequence script")
            self._act_save_as.setText("Save Script &As…")
            self._act_save_as.setStatusTip("Save the current sequence script to a new file")
            self._act_run.setStatusTip("Execute the sequence script in the editor")
            self._act_generate.setStatusTip(
                "Render the current sequence steps as Python code in the editor"
            )
            self._act_cut.setText("Cu&t")
            self._act_cut.setStatusTip("Cut the selected text")
            self._act_copy.setText("&Copy")
            self._act_copy.setStatusTip("Copy the selected text")
            self._act_paste.setText("&Paste")
            self._act_paste.setStatusTip("Paste text from the clipboard")

    # ------------------------------------------------------------------
    # Dispatcher — delegates to the correct handler for the active tab
    # ------------------------------------------------------------------

    def _on_new(self) -> None:
        """Dispatch the New action to the appropriate handler for the active tab."""
        if self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT:
            self._on_new_measurement()
        elif self._main_window.tabs.currentIndex() == self._TAB_EDITOR:
            self._on_new_script()

    def _on_open(self) -> None:
        """Dispatch the Open action to the appropriate handler for the active tab."""
        if self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT:
            self._on_open_measurement()
        elif self._main_window.tabs.currentIndex() == self._TAB_EDITOR:
            self._on_open_script()

    def _on_save(self) -> None:
        """Dispatch the Save action to the appropriate handler for the active tab."""
        self._main_window.config_panel.commit_pending_changes()
        if self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT:
            self._on_save_measurement()
        elif self._main_window.tabs.currentIndex() == self._TAB_EDITOR:
            self._on_save_script()

    def _on_save_as(self) -> None:
        """Dispatch the Save As action to the appropriate handler for the active tab."""
        self._main_window.config_panel.commit_pending_changes()
        if self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT:
            self._on_save_as_measurement()
        elif self._main_window.tabs.currentIndex() == self._TAB_EDITOR:
            self._on_save_as_script()

    def _on_close_tab(self) -> None:
        """Close the active sequence or script tab according to the main page."""
        if self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT:
            self._close_sequence_tab(self._main_window.sequence_tabs.currentIndex())
        elif self._main_window.tabs.currentIndex() == self._TAB_EDITOR:
            self._main_window.script_tab.close_current_tab()

    def _on_cut(self) -> None:
        """Dispatch the Cut action to the appropriate handler for the active tab.

        On the *Measurement* tab the selected sequence step is cut to the
        system clipboard as JSON.  On the *Script Editor* tab, the standard
        ``cut()`` method is called on whichever focusable text widget currently
        has keyboard focus (i.e. the script editor or the REPL command line).
        """
        if self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT:
            self._main_window.dock_panel.cut_selected_step()
        else:
            widget = QApplication.focusWidget()
            cut = getattr(widget, "cut", None)
            if callable(cut):
                cut()

    def _on_copy(self) -> None:
        """Dispatch the Copy action to the appropriate handler for the active tab.

        On the *Measurement* tab the selected sequence step is copied to the
        system clipboard as JSON.  On the *Script Editor* tab, the standard
        ``copy()`` method is called on the focused text widget.
        """
        if self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT:
            self._main_window.dock_panel.copy_selected_step()
        else:
            widget = QApplication.focusWidget()
            copy = getattr(widget, "copy", None)
            if callable(copy):
                copy()

    def _on_paste(self) -> None:
        """Dispatch the Paste action to the appropriate handler for the active tab.

        On the *Measurement* tab valid sequence JSON from the system clipboard
        is inserted into the sequence tree after the currently selected item.
        On the *Script Editor* tab, the standard ``paste()`` method is called
        on the focused text widget.
        """
        if self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT:
            self._main_window.dock_panel.paste_step()
        else:
            widget = QApplication.focusWidget()
            paste = getattr(widget, "paste", None)
            if callable(paste):
                paste()

    # ------------------------------------------------------------------
    # Measurement-tab actions
    # ------------------------------------------------------------------

    @property
    def _active_sequence_document(self) -> SequenceDocument | None:
        """Return the active sequence document, if one has been created."""
        if self._active_sequence_id is None:
            return None
        return self._sequence_documents.get(self._active_sequence_id)

    @property
    def _current_measurement_path(self) -> Path | None:
        """Compatibility view of the active sequence document's file path."""
        document = self._active_sequence_document
        return document.path if document is not None else None

    @_current_measurement_path.setter
    def _current_measurement_path(self, value: Path | None) -> None:
        document = self._active_sequence_document
        if document is not None:
            document.path = value
            if value is not None:
                document.display_name = value.name

    @property
    def _measurement_clean_digest(self) -> str:
        """Compatibility view of the active document's clean digest."""
        document = self._active_sequence_document
        return document.clean_digest if document is not None else ""

    @_measurement_clean_digest.setter
    def _measurement_clean_digest(self, value: str) -> None:
        document = self._active_sequence_document
        if document is not None:
            document.clean_digest = value

    @staticmethod
    def _sequence_data_digest(data: dict[str, Any]) -> str:
        """Return the SHA-256 digest of canonical sequence JSON data."""
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(canonical).hexdigest()

    def _current_sequence_data(self) -> dict[str, Any]:
        """Serialize the sequence currently displayed in the shared editor."""
        from stoner_measurement.core.serializer import sequence_to_json

        return sequence_to_json(
            self._main_window.dock_panel.sequence_steps,
            display_plugin=self._engine.preferred_display_plugin,
        )

    def _new_sequence_document(
        self,
        data: dict[str, Any],
        *,
        path: Path | None = None,
        migrated: bool = False,
        dirty: bool = False,
    ) -> SequenceDocument:
        """Create a sequence document with a stable identity and tab name."""
        data = dict(data)
        data.setdefault("display_plugin", "cartesian")
        if path is None:
            self._untitled_sequence_counter += 1
            display_name = f"Untitled {self._untitled_sequence_counter}"
        else:
            display_name = path.name
        clean_digest = "" if migrated or dirty else self._sequence_data_digest(data)
        return SequenceDocument(
            document_id=uuid4().hex,
            display_name=display_name,
            data=data,
            path=path,
            clean_digest=clean_digest,
        )

    def _add_sequence_document(
        self,
        document: SequenceDocument,
        *,
        activate: bool = True,
    ) -> int:
        """Add *document* to the backing store and sequence tab bar."""
        self._sequence_documents[document.document_id] = document
        tabs = self._main_window.sequence_tabs
        self._sequence_switching = True
        try:
            index = tabs.addTab(document.display_name)
            tabs.setTabData(index, document.document_id)
            if activate:
                tabs.setCurrentIndex(index)
        finally:
            self._sequence_switching = False
        if activate:
            if not self._activate_sequence_document(document.document_id):
                previous_index = (
                    self._sequence_tab_index(self._active_sequence_id)
                    if self._active_sequence_id is not None
                    else -1
                )
                self._sequence_switching = True
                try:
                    tabs.setCurrentIndex(previous_index)
                finally:
                    self._sequence_switching = False
        else:
            self._refresh_sequence_tab_titles()
        return index

    def _sequence_document_at(self, index: int) -> SequenceDocument | None:
        """Return the document represented by sequence-tab *index*."""
        if index < 0:
            return None
        document_id = self._main_window.sequence_tabs.tabData(index)
        return self._sequence_documents.get(document_id)

    def _sequence_tab_index(self, document_id: str) -> int:
        """Return the tab index for *document_id*, or ``-1``."""
        tabs = self._main_window.sequence_tabs
        for index in range(tabs.count()):
            if tabs.tabData(index) == document_id:
                return index
        return -1

    def _store_active_sequence(self) -> None:
        """Commit the live editor and store it in the active document."""
        document = self._active_sequence_document
        if document is None:
            return
        self._main_window.config_panel.commit_pending_changes()
        document.data = self._current_sequence_data()
        self._refresh_sequence_tab_titles()

    def _activate_sequence_document(self, document_id: str) -> bool:
        """Load one stored sequence into the shared measurement editor."""
        document = self._sequence_documents.get(document_id)
        if document is None:
            return False
        if document_id == self._active_sequence_id:
            self._refresh_sequence_tab_titles()
            return True
        try:
            steps, migrated = self._sequence_steps_from_json(document.data)
            self._resolve_sequence_display(document)
        except (KeyError, ImportError, AttributeError, ValueError, TypeError, RuntimeError) as exc:
            QMessageBox.critical(
                self,
                "Switch Sequence",
                f"Could not restore sequence {document.display_name!r}:\n{exc}",
            )
            return False
        self._main_window.config_panel.show_plugin(None)
        self._main_window.dock_panel.load_sequence(steps)
        self._active_sequence_id = document_id
        if migrated:
            document.data = self._current_sequence_data()
            document.clean_digest = ""
        self._sync_sequence_steps_to_engine()
        self._refresh_sequence_tab_titles()
        self._update_window_title()
        return True

    def _resolve_sequence_display(self, document: SequenceDocument) -> None:
        """Let the user reconcile an incoming sequence's display preference."""
        requested = document.data["display_plugin"]
        host = self._main_window.plot_display_host
        current = host.factory_id
        if requested == current:
            self._engine.preferred_display_plugin = requested
            return
        factories = host.registry.factories
        requested_name = getattr(factories.get(requested), "name", requested)
        current_name = getattr(factories.get(current), "name", current)
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Sequence display")
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setText(
            f"Sequence {document.display_name!r} requests {requested_name!r}, "
            f"but the current display is {current_name!r}."
        )
        dialog.setInformativeText(
            "Use the current display for this sequence, switch to its requested "
            "display, or ignore the difference. Switching displays clears plotted "
            "state and retains acquired data. If you ignore the difference, the "
            "generated script will still select the sequence's requested display."
        )
        use_current = dialog.addButton(
            "Use current display for sequence", QMessageBox.ButtonRole.AcceptRole
        )
        switch = dialog.addButton("Switch to sequence display", QMessageBox.ButtonRole.ActionRole)
        ignore = dialog.addButton("Ignore", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(switch)
        dialog.setEscapeButton(ignore)
        dialog.exec()
        if dialog.clickedButton() is use_current:
            document.data["display_plugin"] = current
            self._engine.preferred_display_plugin = current
        elif dialog.clickedButton() is switch:
            self._engine.select_display_plugin(requested)
        else:
            self._engine.preferred_display_plugin = requested

    def _on_sequence_tab_changed(self, index: int) -> None:
        """Snapshot the outgoing sequence and restore the selected document."""
        if self._sequence_switching:
            return
        target = self._sequence_document_at(index)
        if target is None or target.document_id == self._active_sequence_id:
            return
        previous_id = self._active_sequence_id
        if self._engine.is_running:
            previous_index = self._sequence_tab_index(previous_id) if previous_id else -1
            self._sequence_switching = True
            try:
                self._main_window.sequence_tabs.setCurrentIndex(previous_index)
            finally:
                self._sequence_switching = False
            return
        self._store_active_sequence()
        if not self._activate_sequence_document(target.document_id):
            previous_index = self._sequence_tab_index(previous_id) if previous_id else -1
            self._sequence_switching = True
            try:
                self._main_window.sequence_tabs.setCurrentIndex(previous_index)
            finally:
                self._sequence_switching = False

    def _on_sequence_tab_moved(self, _from: int, _to: int) -> None:
        """Keep backing-store iteration order aligned with visual tab order."""
        tabs = self._main_window.sequence_tabs
        ordered_ids = [tabs.tabData(index) for index in range(tabs.count())]
        self._sequence_documents = {
            document_id: self._sequence_documents[document_id]
            for document_id in ordered_ids
            if document_id in self._sequence_documents
        }

    def _document_is_dirty(self, document: SequenceDocument) -> bool:
        """Return whether *document* differs from its clean baseline."""
        return self._sequence_data_digest(document.data) != document.clean_digest

    def _refresh_sequence_tab_titles(self) -> None:
        """Refresh sequence tab names and dirty markers from document state."""
        tabs = self._main_window.sequence_tabs
        for index in range(tabs.count()):
            document = self._sequence_document_at(index)
            if document is None:
                continue
            suffix = " *" if self._document_is_dirty(document) else ""
            tabs.setTabText(index, f"{document.display_name}{suffix}")

    def _measurement_digest(self) -> str:
        """Return a digest of the current sequence's canonical JSON."""
        return self._sequence_data_digest(self._current_sequence_data())

    def _mark_measurement_clean(self) -> None:
        """Set the current sequence as the saved/loaded clean baseline."""
        document = self._active_sequence_document
        if document is not None:
            document.data = self._current_sequence_data()
            document.clean_digest = self._sequence_data_digest(document.data)
        self._refresh_sequence_tab_titles()
        self._update_window_title()

    def _mark_measurement_dirty(self) -> None:
        """Clear the saved baseline so the current sequence requires saving."""
        self._measurement_clean_digest = ""
        store_active = getattr(self, "_store_active_sequence", None)
        if callable(store_active):
            store_active()
        self._update_window_title()

    def _set_loaded_measurement_baseline(self, *, migrated: bool) -> None:
        """Mark a loaded sequence dirty only when deserialisation migrated it."""
        if migrated:
            self._mark_measurement_dirty()
        else:
            self._mark_measurement_clean()

    @staticmethod
    def _sequence_steps_from_json(data: dict) -> tuple[list, bool]:
        """Deserialize sequence JSON and report whether reserved names changed."""
        from stoner_measurement.core.serializer import sequence_from_json

        renamed_instances: list[tuple[str, str]] = []
        steps = sequence_from_json(
            data,
            on_reserved_name_renamed=lambda old, new: renamed_instances.append((old, new)),
        )
        return steps, bool(renamed_instances)

    def _confirm_discard_measurement_changes(self) -> bool:
        """Offer to save a changed sequence before replacing or closing it."""
        self._main_window.config_panel.commit_pending_changes()
        if self._measurement_digest() == self._measurement_clean_digest:
            return True
        answer = QMessageBox.question(
            self,
            "Unsaved Sequence Changes",
            "The measurement sequence has unsaved changes. Save them before continuing?",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.Yes:
            return self._on_save_as_measurement()
        return True

    def _load_template_sequence(self) -> bool:
        """Load the default sequence template, or an empty sequence if none is found.

        The template is loaded from ``sequence_template.json`` using the same
        lookup order as predefined toolbar sequences:

        * ``<user-config-dir>/sequences/sequence_template.json``
        * bundled ``stoner_measurement.conf/sequences/sequence_template.json``

        If no template is found, or the file cannot be parsed, an empty
        sequence is loaded instead.

        Returns:
            (bool):
                ``True`` when reserved instance names were migrated while
                loading the template, otherwise ``False``.
        """
        template_path = self._find_sequence_template()
        if template_path is not None:
            try:
                data = json.loads(template_path.read_text(encoding="utf-8"))
                steps, migrated = self._sequence_steps_from_json(data)
                self._engine.select_display_plugin(data.get("display_plugin", "cartesian"))
                self._main_window.dock_panel.load_sequence(steps)
                return migrated
            except (
                OSError,
                json.JSONDecodeError,
                KeyError,
                ImportError,
                AttributeError,
                RuntimeError,
            ):
                pass
        self._main_window.dock_panel.load_sequence([])
        return False

    def _on_new_measurement(self) -> None:
        """Open a new sequence document populated from the default template."""
        if self._engine.is_running:
            return
        self._store_active_sequence()
        template_migrated = self._load_template_sequence()
        document = self._new_sequence_document(
            self._current_sequence_data(),
            migrated=template_migrated,
        )
        self._add_sequence_document(document, activate=False)
        self._active_sequence_id = document.document_id
        index = self._sequence_tab_index(document.document_id)
        self._sequence_switching = True
        try:
            self._main_window.sequence_tabs.setCurrentIndex(index)
        finally:
            self._sequence_switching = False
        self._sync_sequence_steps_to_engine()
        self._refresh_sequence_tab_titles()
        self._update_window_title()

    def _on_open_measurement(self) -> None:
        """Open a saved measurement sequence from a JSON file.

        Prompts the user to select a ``.json`` file, loads it, deserialises
        the sequence, and populates the sequence tree.  Displays an error
        message if the file cannot be parsed.
        """
        start_dir = (
            str(self._current_measurement_path.parent)
            if self._current_measurement_path
            else default_data_directory(config=self._app_config)
        )
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Sequence",
            start_dir,
            "JSON Files (*.json);;All Files (*)",
        )
        if path:
            self._open_measurement_file(Path(path))

    def _open_measurement_file(self, file_path: Path) -> None:
        """Open a sequence from disk or switch to its existing tab."""
        if self._engine.is_running:
            return
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
            _steps, migrated = self._sequence_steps_from_json(data)
        except (OSError, ValueError, KeyError, ImportError, AttributeError) as exc:
            QMessageBox.critical(
                self,
                "Open Sequence",
                f"Could not load sequence from {file_path.name!r}:\n{exc}",
            )
            return
        resolved_path = file_path.resolve()
        for document in self._sequence_documents.values():
            if document.path is not None and document.path.resolve() == resolved_path:
                self._main_window.sequence_tabs.setCurrentIndex(
                    self._sequence_tab_index(document.document_id)
                )
                break
        else:
            self._store_active_sequence()
            document = self._new_sequence_document(data, path=file_path, migrated=migrated)
            self._add_sequence_document(document)
        if self._active_sequence_id == document.document_id:
            self._main_window.tabs.setCurrentIndex(self._TAB_MEASUREMENT)
            self._remember_recent_file(_RECENT_SEQUENCES_KEY, file_path)

    def _on_import_sequence_from_data(self) -> None:
        """Reconstruct a measurement sequence from saved data-file metadata."""
        from stoner_measurement.core.sequence_metadata import sequence_json_from_data_file

        start_dir = (
            str(self._current_measurement_path.parent)
            if self._current_measurement_path
            else default_data_directory(config=self._app_config)
        )
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import Sequence from Data",
            start_dir,
            "Saved Data (*.txt *.nxs *.h5 *.hdf5);;TDI Text Files (*.txt);;"
            "NeXus Files (*.nxs *.h5 *.hdf5);;All Files (*)",
        )
        if not path:
            return
        file_path = Path(path)
        try:
            data = sequence_json_from_data_file(file_path)
            _steps, _migrated = self._sequence_steps_from_json(data)
        except (
            OSError,
            ValueError,
            KeyError,
            ImportError,
            RuntimeError,
            AttributeError,
        ) as exc:
            QMessageBox.critical(
                self,
                "Import Sequence from Data",
                f"Could not reconstruct a sequence from {file_path.name!r}:\n{exc}",
            )
            return
        if self._engine.is_running:
            return
        self._store_active_sequence()
        document = self._new_sequence_document(data, dirty=True)
        self._add_sequence_document(document)

    def _on_save_measurement(self) -> None:
        """Save the current measurement sequence to the last-used file.

        Falls back to :meth:`_on_save_as_measurement` when no file has been
        chosen yet.
        """
        document = self._active_sequence_document
        if document is None:
            return
        self._store_active_sequence()
        if document.path is None:
            self._on_save_as_measurement()
            return
        self._save_sequence_document_to(document, document.path)

    def _on_save_as_measurement(self) -> bool:
        """Prompt the user for a file path and save the measurement sequence.

        Displays a save-file dialog restricted to ``.json`` files.  On
        success the chosen path becomes the new :attr:`_current_measurement_path`
        so that subsequent *Save* operations write to the same file.
        """
        document = self._active_sequence_document
        if document is None:
            return False
        self._store_active_sequence()
        return self._save_sequence_document_as(document)

    def _save_sequence_document_as(self, document: SequenceDocument) -> bool:
        """Prompt for a path and save one sequence document."""
        start_dir = (
            str(document.path.parent)
            if document.path
            else default_data_directory(config=self._app_config)
        )
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Sequence",
            start_dir,
            "JSON Files (*.json);;All Files (*)",
        )
        if not path:
            return False
        file_path = Path(path)
        if file_path.suffix.lower() != ".json":
            file_path = file_path.with_suffix(".json")
        return self._save_sequence_document_to(document, file_path)

    def _save_sequence_document_to(
        self,
        document: SequenceDocument,
        path: Path,
    ) -> bool:
        """Write a stored sequence document to *path*."""
        try:
            path.write_text(json.dumps(document.data, indent=2), encoding="utf-8")
        except (OSError, TypeError, ValueError) as exc:
            QMessageBox.critical(
                self,
                "Save Sequence",
                f"Could not save sequence to {path.name!r}:\n{exc}",
            )
            return False
        document.path = path
        document.display_name = path.name
        document.clean_digest = self._sequence_data_digest(document.data)
        self._refresh_sequence_tab_titles()
        self._update_window_title()
        self._remember_recent_file(_RECENT_SEQUENCES_KEY, path)
        return True

    def _save_measurement_to(self, path: Path) -> bool:
        """Serialise the current sequence tree and write it to *path*.

        Args:
            path (Path):
                Destination file path.

        Returns:
            (bool):
                ``True`` on success, ``False`` if an error occurred (an error
                message box is shown to the user in that case).
        """
        document = self._active_sequence_document
        if document is None:
            return False
        self._store_active_sequence()
        return self._save_sequence_document_to(document, path)

    def _confirm_close_sequence(self, document: SequenceDocument) -> bool:
        """Resolve unsaved changes before closing one sequence document."""
        if not self._document_is_dirty(document):
            return True
        answer = QMessageBox.question(
            self,
            "Unsaved Sequence Changes",
            f"Sequence {document.display_name!r} has unsaved changes. Save them before closing?",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.No:
            return True
        if document.path is None:
            return self._save_sequence_document_as(document)
        return self._save_sequence_document_to(document, document.path)

    def _close_sequence_tab(self, index: int) -> None:
        """Close one sequence tab after resolving its dirty state."""
        if self._engine.is_running:
            return
        document = self._sequence_document_at(index)
        if document is None:
            return
        if document.document_id == self._active_sequence_id:
            self._store_active_sequence()
        if not self._confirm_close_sequence(document):
            return

        tabs = self._main_window.sequence_tabs
        closing_active = document.document_id == self._active_sequence_id
        next_document_id: str | None = None
        if closing_active and tabs.count() > 1:
            next_index = index + 1 if index + 1 < tabs.count() else index - 1
            next_document = self._sequence_document_at(next_index)
            next_document_id = next_document.document_id if next_document is not None else None

        self._sequence_switching = True
        try:
            tabs.removeTab(index)
        finally:
            self._sequence_switching = False
        del self._sequence_documents[document.document_id]

        if not closing_active:
            self._refresh_sequence_tab_titles()
            return

        self._active_sequence_id = None
        if next_document_id is None:
            self._on_new_measurement()
            return
        self._activate_sequence_document(next_document_id)
        next_index = self._sequence_tab_index(next_document_id)
        self._sequence_switching = True
        try:
            tabs.setCurrentIndex(next_index)
        finally:
            self._sequence_switching = False

    def _confirm_close_all_sequences(self) -> bool:
        """Resolve dirty state for every sequence tab before application exit."""
        self._store_active_sequence()
        tabs = self._main_window.sequence_tabs
        documents = [
            document
            for index in range(tabs.count())
            if (document := self._sequence_document_at(index)) is not None
        ]
        return all(self._confirm_close_sequence(document) for document in documents)

    # ------------------------------------------------------------------
    # Sequence-editor (script) action handlers
    # ------------------------------------------------------------------

    def _on_new_script(self) -> None:
        """Open a new empty script tab in the editor."""
        self._main_window.script_tab.new_tab()
        self._update_window_title()
        self._main_window.tabs.setCurrentIndex(self._TAB_EDITOR)

    def _on_open_script(self) -> None:
        """Prompt the user to open a Python sequence file in a new tab."""
        pane = self._main_window.script_tab.current_pane()
        start_dir = (
            str(pane.path.parent)
            if pane and pane.path
            else default_data_directory(config=self._app_config)
        )
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Sequence Script",
            start_dir,
            "Python Files (*.py);;All Files (*)",
        )
        if path:
            self._open_script_file(Path(path))

    def _open_script_file(self, file_path: Path) -> None:
        """Open a script from disk in the editor."""
        try:
            text = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            QMessageBox.critical(
                self, "Open Script", f"Could not load script from {file_path.name!r}:\n{exc}"
            )
            return
        self._main_window.script_tab.add_tab(text, path=file_path)
        self._update_window_title()
        self._main_window.tabs.setCurrentIndex(self._TAB_EDITOR)
        self._remember_recent_file(_RECENT_SCRIPTS_KEY, file_path)

    def _on_save_script(self) -> None:
        """Save the active tab's editor contents, prompting for a path if needed."""
        pane = self._main_window.script_tab.current_pane()
        if pane is None or pane.path is None:
            self._on_save_as_script()
        else:
            self._write_current_file()

    def _on_save_as_script(self) -> None:
        """Prompt the user for a save path and write the active tab's editor contents."""
        pane = self._main_window.script_tab.current_pane()
        default_dir = default_data_directory(config=self._app_config)
        if pane and pane.path:
            start = str(pane.path)
        elif default_dir:
            start = str(Path(default_dir) / "sequence.py")
        else:
            start = "sequence.py"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Script",
            start,
            "Python Files (*.py);;All Files (*)",
        )
        if path:
            self._write_current_file(Path(path))

    def _write_current_file(self, path: Path | None = None) -> None:
        """Write the active script to *path* or its associated file."""
        pane = self._main_window.script_tab.current_pane()
        if pane is None:
            return
        path = path if path is not None else pane.path
        if path is None:
            return
        try:
            path.write_text(pane.editor.text(), encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            QMessageBox.critical(
                self, "Save Script", f"Could not save script to {path.name!r}:\n{exc}"
            )
            return
        pane.path = path
        pane.mark_clean()
        self._main_window.script_tab._update_tab_title(pane)  # noqa: SLF001
        self._update_window_title()
        self._show_status_message(f"Saved {path.name}")
        self._remember_recent_file(_RECENT_SCRIPTS_KEY, path)

    def _on_run(self) -> None:
        """Dispatch the Run action to the appropriate handler for the active tab.

        On the *Script Editor* tab the current script pane is executed as-is
        (existing behaviour).  On the *Measurement* tab the sequence tree is
        converted to a script first and executed without switching away from
        the Measurement tab.
        """
        self._main_window.config_panel.commit_pending_changes()
        if self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT:
            self._on_run_from_measurement()
        else:
            self._on_run_from_editor()

    def _on_run_from_editor(self) -> None:
        """Execute the current script in the editor pane."""
        pane = self._main_window.script_tab.current_pane()
        script = self._main_window.script_tab.text
        customised = pane.customised if pane is not None else True
        line_map = None
        if not customised:
            # Auto-generated script: build the line-number → plugin map so that
            # exceptions can be attributed to the responsible sequence step.
            dock = self._main_window.dock_panel
            generated = self._generate_sequence_code(dock.sequence_steps, validate=False)
            if generated is None:
                return
            _, line_map = generated
        self._main_window.tabs.setCurrentIndex(self._TAB_EDITOR)
        error_message = self._engine.validate_script_syntax(
            script, customised=customised, line_map=line_map
        )
        if error_message is not None:
            QMessageBox.warning(self, "Script Syntax Error", error_message)
            return
        self._engine.run_script(script, customised=customised, line_map=line_map)

    def _on_run_from_measurement(self) -> None:
        """Convert the sequence to a script and execute it without switching tabs."""
        generated = self._generate_to_script_tab(switch_to_editor=False)
        if generated is None:
            return
        code, line_map = generated
        self._engine.run_script(code, customised=False, line_map=line_map)

    def _on_run_selection(self) -> None:
        """Generate and run selected sequence roots as a one-off script."""
        if self._engine.is_running or self._selection_script_pane is not None:
            return
        self._main_window.config_panel.commit_pending_changes()
        steps = self._main_window.dock_panel.selected_sequence_steps
        if not steps:
            return
        generated = self._generate_sequence_code(steps)
        if generated is None:
            return
        code, line_map = generated
        script_tab = self._main_window.script_tab
        pane = script_tab.add_tab(code, customised=True)
        error_message = self._engine.validate_script_syntax(
            code, customised=False, line_map=line_map
        )
        if error_message is not None:
            self._main_window.tabs.setCurrentIndex(self._TAB_EDITOR)
            QMessageBox.warning(self, "Generated Script Syntax Error", error_message)
            return
        self._selection_script_pane = pane
        self._engine.run_script(code, customised=False, line_map=line_map)

    def _discard_selection_script(self) -> None:
        """Discard a successful one-off script unless the user edited or saved it."""
        pane = self._selection_script_pane
        self._selection_script_pane = None
        if pane is None:
            return
        script_tab = self._main_window.script_tab
        index = script_tab._find_pane_index(pane)  # noqa: SLF001
        if index >= 0 and not pane.dirty and pane.path is None:
            script_tab._on_close_tab(index)  # noqa: SLF001
            if script_tab._find_pane_index(pane) < 0:  # noqa: SLF001
                pane.deleteLater()

    def _on_pause(self) -> None:
        """Pause or resume the running sequence."""
        if self._engine.is_paused:
            self._engine.resume()
        else:
            self._engine.pause()

    def _on_stop(self) -> None:
        """Stop the running sequence."""
        self._engine.stop()

    def _on_load_to_editor(self) -> None:
        """Render the current sequence steps as executable Python code in the editor.

        Calls :meth:`~stoner_measurement.core.sequence_engine.SequenceEngine.generate_sequence_code`
        to convert the sequence tree into a runnable Python script, with nested
        ``try/finally`` blocks reflecting the sub-sequence structure.  The
        generated script is loaded into the sequence editor so the user can
        inspect, edit, and run it.

        Per-step plugin instances (which may differ from the shared plugin
        manager instances when multiple steps use the same plugin type) are
        injected into the engine namespace so that the generated script can
        reference them by their :attr:`instance_name`.

        When called from the *Measurement* tab the script tab is updated in the
        background without switching away from the Measurement tab.  When called
        from the *Script Editor* tab the editor tab is brought to the front.
        """
        self._main_window.config_panel.commit_pending_changes()
        on_measurement = self._main_window.tabs.currentIndex() == self._TAB_MEASUREMENT
        self._generate_to_script_tab(switch_to_editor=not on_measurement)

    def _generate_to_script_tab(self, *, switch_to_editor: bool) -> tuple[str, dict] | None:
        """Generate sequence code and place it in a script pane.

        Injects per-step plugin instances into the engine namespace, generates
        executable Python code from the current sequence tree, and places the
        result into the script editor — reusing the current pane when it has
        not been user-edited, otherwise opening a new tab.

        Keyword Parameters:
            switch_to_editor (bool):
                When ``True``, the *Script Editor* tab is brought to the front
                after the code is written.  Pass ``False`` to keep the current
                tab active (e.g. when called from the Measurement tab).

        Returns:
            (tuple):
                A two-element tuple containing:

                - ``str`` — the generated Python source code.
                - ``dict`` — the line-number → plugin mapping produced by
                  :meth:`~stoner_measurement.core.sequence_engine.SequenceEngine.generate_sequence_code`
                  with ``return_line_map=True``.
        """
        dock = self._main_window.dock_panel
        generated = self._generate_sequence_code(dock.sequence_steps)
        if generated is None:
            return None
        code, line_map = generated
        script_tab = self._main_window.script_tab
        pane = script_tab.current_pane()
        if pane is None or pane.customised:
            # No open tabs, or current tab has been user-edited: open a new tab.
            script_tab.add_tab(code)
        else:
            # Current tab is unmodified generated (or fresh): replace its content.
            pane.set_text(code)
        error_message = self._engine.validate_script_syntax(
            code, customised=False, line_map=line_map
        )
        if error_message is not None:
            self._main_window.tabs.setCurrentIndex(self._TAB_EDITOR)
            QMessageBox.warning(self, "Generated Script Syntax Error", error_message)
            return None
        if switch_to_editor:
            self._main_window.tabs.setCurrentIndex(self._TAB_EDITOR)
        return code, line_map

    def _generate_sequence_code(self, steps: list, *, validate: bool = True) -> tuple[str, dict] | None:
        """Prepare step instances and generate code using the normal engine path."""
        from stoner_measurement.core.validation import ValidationError
        from stoner_measurement.plugins.base_plugin import BasePlugin

        def inject_step(step: object) -> None:
            if isinstance(step, tuple):
                plugin, children = step
            else:
                plugin, children = step, []
            if isinstance(plugin, BasePlugin):
                self._engine._namespace[plugin.instance_name] = plugin  # noqa: SLF001
            for child in children:
                inject_step(child)

        try:
            self._sync_sequence_steps_to_engine()
            for step in steps:
                inject_step(step)
            generated = self._engine.generate_sequence_code(
                steps, self._plugin_manager.plugins, return_line_map=True
            )
            if validate:
                self._engine.validate_generated_sequence()
            return generated
        except ValidationError as exc:
            message = "\n".join([str(exc), *getattr(exc, "__notes__", ())])
            logger.error("%s", message)
            QMessageBox.warning(self, "Sequence Validation Error", message)
            return None
        except Exception as exc:  # noqa: BLE001 - report generation errors in the application
            message = "".join(format_exception_only(exc)).rstrip()
            logger.exception("Unable to generate sequence code\n%s", message)
            QMessageBox.warning(self, "Sequence Script Generation Error", message)
            return None

    def _on_show_temp_panel(self) -> None:
        """Show the temperature control panel, raising it if already open."""
        self._temp_panel.show_and_raise()

    def _on_stop_temp_engine(self) -> None:
        """Stop the temperature controller engine and disconnect the instrument."""
        from stoner_measurement.temperature_control.engine import (
            TemperatureControllerEngine,
        )

        TemperatureControllerEngine.instance().shutdown()

    def _on_show_magnet_panel(self) -> None:
        """Show the magnet control panel, raising it if already open."""
        self._magnet_panel.show_and_raise()

    def _on_stop_magnet_engine(self) -> None:
        """Stop the magnet controller engine and disconnect the instrument."""
        from stoner_measurement.magnet_control.engine import MagnetControllerEngine

        MagnetControllerEngine.instance().shutdown()

    def _on_show_motor_panel(self) -> None:
        """Show the motor control panel, raising it if already open."""
        self._motor_panel.show_and_raise()

    def _on_stop_motor_engine(self) -> None:
        """Stop the motor controller engine and disconnect the instrument."""
        from stoner_measurement.motor_control.engine import MotorControllerEngine

        MotorControllerEngine.instance().shutdown()

    def _on_show_pressure_panel(self) -> None:
        """Show the pressure control panel, raising it if already open."""
        self._pressure_panel.show_and_raise()

    def _on_stop_pressure_engine(self) -> None:
        """Stop the pressure controller engine and disconnect the instrument."""
        from stoner_measurement.pressure_control.engine import PressureControllerEngine

        PressureControllerEngine.instance().shutdown()

    def _on_show_xray_panel(self) -> None:
        """Show the X-ray control panel, raising it if already open."""
        self._xray_panel.show_and_raise()

    def _on_stop_xray_engine(self) -> None:
        """Stop the X-ray controller engine and disconnect the instrument."""
        from stoner_measurement.xray_control.engine import XrayControllerEngine

        XrayControllerEngine.instance().shutdown()

    def _on_user_guide(self) -> None:
        """Open the bundled offline manual in the Windows Help viewer."""
        try:
            open_user_guide()
        except OSError as exc:
            QMessageBox.warning(self, "User Guide", str(exc))

    def _on_about(self) -> None:
        """Display the About dialogue."""
        image = importlib.resources.files("stoner_measurement.ui").joinpath("about.png")
        with importlib.resources.as_file(image) as image_path:
            pixmap = QPixmap(str(image_path))

            dialog = QDialog(self)
            dialog.setWindowTitle("About Stoner Measurement")
            layout = QVBoxLayout(dialog)

            screen = dialog.screen()
            available_geometry = screen.availableGeometry()
            available_width = round(available_geometry.width() * 0.9)
            image_aspect_ratio = pixmap.width() / pixmap.height()
            height_limited_width = round(
                (available_geometry.height() * 0.9 - 150) * image_aspect_ratio
            )
            six_inch_width = round(pixmap.width() * screen.devicePixelRatio() * (6 / 4.75))
            image_width = min(
                six_inch_width,
                available_width,
                height_limited_width,
            )

            image_label = QLabel(dialog)
            scaled_pixmap = pixmap.scaledToWidth(
                image_width, Qt.TransformationMode.SmoothTransformation
            )
            # The requested dimensions are already device-independent Qt units.
            # Normalising the DPR prevents an 800-pixel pixmap being presented as
            # only 400 logical pixels on a display with a scale factor of two.
            scaled_pixmap.setDevicePixelRatio(1.0)
            image_label.setPixmap(scaled_pixmap)
            image_label.setFixedSize(scaled_pixmap.size())
            image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(image_label, alignment=Qt.AlignmentFlag.AlignHCenter)

            information = QLabel(
                "<b>Stoner Measurement</b><br/>"
                "A laboratory measurement application for communicating with "
                "scientific instruments via USB, Serial, GPIB and Ethernet.<br/><br/>"
                '<a href="https://github.com/gb119/stoner_measurement">'
                "View Stoner Measurement on GitHub</a><br/><br/>"
                "© University of Leeds",
                dialog,
            )
            information.setAlignment(Qt.AlignmentFlag.AlignCenter)
            information.setOpenExternalLinks(True)
            information.setWordWrap(True)
            information.setFixedWidth(image_width)
            layout.addWidget(information, alignment=Qt.AlignmentFlag.AlignHCenter)

            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok, parent=dialog)
            buttons.accepted.connect(dialog.accept)
            layout.addWidget(buttons)

            dialog.exec()

    def _on_settings(self) -> None:
        """Open the Preferences dialogue."""
        previous_theme = theme_name()
        previous_editor_font_size = editor_font_size_setting(config=self._app_config)
        previous_console_font_size = console_font_size_setting(config=self._app_config)
        dlg = SettingsDialog(
            parent=self,
            available_plugins=self._plugin_manager.plugins,
        )
        accepted = dlg.exec()
        if dlg.toolbar_saved:
            self._refresh_configured_toolbar_buttons()
        if dlg.plugin_catalogue_saved:
            self._main_window.dock_panel.refresh_plugins()
        if accepted:
            self._app_config = load_app_config()
            self._apply_app_config()
            self._main_window.dock_panel.refresh_selected_plugin()
            new_theme = theme_setting(config=self._app_config)
            specialist_font_changed = (
                editor_font_size_setting(config=self._app_config) != previous_editor_font_size
                or console_font_size_setting(config=self._app_config) != previous_console_font_size
            )
            if new_theme != previous_theme or specialist_font_changed:
                QMessageBox.information(
                    self,
                    "Restart Required",
                    "Theme and code editor/console font changes will take effect "
                    "after restarting Stoner Measurement.",
                )

    def _on_show_log(self) -> None:
        """Show the log viewer window, bringing it to the front if already open."""
        self._log_viewer.show_and_raise()

    def _on_show_value_watch(self) -> None:
        """Show the live value-watch window, bringing it to the front if open."""
        self._value_watch.show_and_raise()

    def _on_show_data_manager(self) -> None:
        """Show the trace Data Manager, bringing it to the front if open."""
        self._data_manager.show_and_raise()

    def _on_data_manager_trace_plotted(self, _title: str) -> None:
        """Show the measurement display while trace plot controls remain open."""
        self._main_window.tabs.setCurrentIndex(0)

    def _on_measurement_details_changed(self, user: str, project: str, sample: str) -> None:
        """Show the most recently executed measurement details in the title."""
        self._measurement_details = (user, project, sample)
        self._update_window_title()

    def _update_window_title(self) -> None:
        """Refresh the window title to reflect the active tab and file."""
        title = "Stoner Measurement"
        tab_idx = self._main_window.tabs.currentIndex()
        if tab_idx == self._TAB_MEASUREMENT:
            document = self._active_sequence_document
            if document is not None:
                dirty = self._measurement_digest() != document.clean_digest
                suffix = " *" if dirty else ""
                title += f" — {document.display_name}{suffix}"
        else:
            pane = self._main_window.script_tab.current_pane()
            if pane is not None and pane.path is not None:
                suffix = " *" if pane.dirty else ""
                title += f" — {pane.path.name}{suffix}"
        if self._measurement_details is not None:
            title += " — " + " / ".join(self._measurement_details)
        self.setWindowTitle(title)

    # ------------------------------------------------------------------
    # Settings persistence
    # ------------------------------------------------------------------

    def _restore_settings(self) -> None:
        """Restore window geometry from QSettings."""
        settings = QSettings()
        geometry = settings.value("mainWindow/geometry")
        if geometry:
            self.restoreGeometry(geometry)

    def shutdown(self) -> None:
        """Close auxiliary windows and stop all engines exactly once."""
        if self._shutdown_in_progress:
            logger.debug("Application shutdown already in progress; skipping duplicate request.")
            return
        self._shutdown_in_progress = True
        self._plot_service.shutdown()
        logger.info("Application shutdown starting.")

        settings = QSettings()
        settings.setValue("mainWindow/geometry", self.saveGeometry())

        for widget in (
            *self.findChildren(ScriptErrorDialog),
            self._main_window,
            self._data_manager,
            self._value_watch,
            self._log_viewer,
            self._temp_panel,
            self._magnet_panel,
            self._motor_panel,
            self._pressure_panel,
            self._xray_panel,
        ):
            widget_name = f"{type(widget).__name__}"
            try:
                if hasattr(widget, "_allow_exit_close"):
                    widget._allow_exit_close = True  # noqa: SLF001
                logger.debug("Closing auxiliary window: %s", widget_name)
                widget.close()
            except Exception:
                logger.exception("Failed while closing auxiliary window: %s", widget_name)

        for engine in (
            self._engine,
            self._temp_panel._engine,  # noqa: SLF001
            self._magnet_panel._engine,  # noqa: SLF001
            self._motor_panel._engine,  # noqa: SLF001
            self._pressure_panel._engine,  # noqa: SLF001
            self._xray_panel._engine,  # noqa: SLF001
        ):
            engine_name = f"{type(engine).__name__}"
            try:
                logger.debug("Shutting down engine: %s", engine_name)
                engine.shutdown()
            except Exception:
                logger.exception("Failed while shutting down engine: %s", engine_name)

        logger.info("Application shutdown complete.")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """Save window geometry and cleanly shut down engines on close."""
        if not self._confirm_close_all_sequences():
            event.ignore()
            return
        self.shutdown()
        super().closeEvent(event)
