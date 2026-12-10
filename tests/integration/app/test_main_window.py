"""Integration tests for the main UI window."""

from __future__ import annotations

from copy import deepcopy
from threading import Thread, get_ident
from types import SimpleNamespace
from unittest.mock import Mock

from qtpy.QtCore import Qt
from qtpy.QtWidgets import QDialog, QFrame, QLabel, QMessageBox

from stoner_measurement import app as app_module
from stoner_measurement.instruments.simulated import (
    SimulatedMotorController,
    SimulatedTemperatureController,
)
from stoner_measurement.plugins.command import make_safe as make_safe_module
from stoner_measurement.ui.main_window import MainWindow
from stoner_measurement.ui.theme import colour
from stoner_measurement.ui.widgets.make_safe_button import MakeSafeButton


class TestMainWindow:
    def test_make_all_safe_dispatches_only_enabled_controllers(self, managed_measurement_app, monkeypatch, qtbot):
        app = managed_measurement_app()
        operations = {}
        for feature, panel in (
            ("temperature", app._temp_panel),
            ("magnetic_field", app._magnet_panel),
            ("motor_position", app._motor_panel),
            ("pressure", app._pressure_panel),
            ("xray", app._xray_panel),
        ):
            operations[feature] = Mock()
            monkeypatch.setattr(panel._engine, "make_safe", operations[feature])

        action = next(action for action in app._engines_menu.actions() if action.text() == "Make All Safe")
        for enabled in ({"temperature", "motor_position"}, set(operations)):
            app._app_config["features"] = {feature: feature in enabled for feature in operations}
            app._apply_app_config()
            action.trigger()

            for feature, operation in operations.items():
                if feature in enabled:
                    child_action = app._feature_ui[feature]["make_safe_action"]
                    qtbot.waitUntil(child_action.isEnabled)
                    operation.assert_called_once_with()
                else:
                    operation.assert_not_called()
                operation.reset_mock()

    def test_controller_buttons_and_engine_menu_actions_share_make_safe(self, managed_measurement_app, monkeypatch, qtbot):
        app = managed_measurement_app()
        gui_thread = get_ident()
        for panel, menu in (
            (app._temp_panel, app._temperature_menu),
            (app._magnet_panel, app._magnet_menu),
            (app._motor_panel, app._motor_menu),
            (app._pressure_panel, app._pressure_menu),
            (app._xray_panel, app._xray_menu),
        ):
            tabs = panel._tabs
            control = next(tabs.widget(i) for i in range(tabs.count()) if tabs.tabText(i) == "Control")
            button = control.findChild(MakeSafeButton, "makeSafeButton")
            assert button is not None
            assert colour("make_safe_button") in button.styleSheet()
            action = next(action for action in menu.actions() if action.text() == "Make Safe")

            worker_threads = []
            monkeypatch.setattr(panel._engine, "make_safe", lambda: worker_threads.append(get_ident()))
            for activate in (button.click, action.trigger):
                activate()
                assert not button.isEnabled()
                assert not action.isEnabled()
                qtbot.waitUntil(button.isEnabled)
            assert len(worker_threads) == 2
            assert all(worker != gui_thread for worker in worker_threads)

    def test_motor_indicator_pulses_yellow_after_make_safe_and_resets(self, managed_measurement_app, qtbot):
        app = managed_measurement_app()
        panel = app._motor_panel
        engine = panel._engine
        engine.set_polling_rate(0)
        engine.connect_instrument(SimulatedMotorController())
        panel.make_safe_button.click()
        qtbot.waitUntil(panel.make_safe_button.isEnabled)
        engine.read_controller_state()
        qtbot.waitUntil(lambda: not panel.make_safe_button.isEnabled())

        indicator = app._engine_activity_status.motor_indicator
        dot = indicator.findChild(QFrame, "motorEngineActivityDot")
        assert colour("status_safe_poll") in dot.styleSheet()
        assert "Make Safe complete" in indicator.toolTip()

        engine.set_acceleration(5.0)
        qtbot.waitUntil(panel.make_safe_button.isEnabled)
        engine.read_controller_state()
        assert colour("highlight") in dot.styleSheet()
        assert "Make Safe complete" not in indicator.toolTip()

    def test_temperature_button_tracks_safe_state_without_polling(self, managed_measurement_app, qtbot):
        panel = managed_measurement_app()._temp_panel
        engine = panel._engine
        engine.set_polling_rate(0)
        engine.connect_instrument(SimulatedTemperatureController())
        engine.connect_instrument(SimulatedTemperatureController(), controller_id="secondary")
        button = panel.make_safe_button

        button.action.trigger()
        qtbot.waitUntil(lambda: engine.is_safe and button.action.isEnabled())
        assert not button.isEnabled()
        assert button.toolTip() == "Make Safe complete"

        engine.controller("secondary").set_setpoint(1, 275.0)
        qtbot.waitUntil(button.isEnabled)
        assert not engine.is_safe

    def test_saving_preferences_refreshes_selected_make_safe_step(self, managed_measurement_app, monkeypatch):
        app = managed_measurement_app()
        app_config = deepcopy(app._app_config)
        app_config["features"]["magnetic_field"] = True
        monkeypatch.setattr(app_module, "load_app_config", lambda: app_config)
        monkeypatch.setattr(make_safe_module, "load_app_config", lambda: app_config)
        monkeypatch.setattr(QMessageBox, "information", Mock())
        dialog = SimpleNamespace(exec=lambda: QDialog.DialogCode.Accepted, toolbar_saved=False,
                                 plugin_catalogue_saved=False)
        monkeypatch.setattr(app_module, "SettingsDialog", lambda **_kwargs: dialog)

        command = make_safe_module.MakeSafeCommand()
        dock = app._main_window.dock_panel
        dock.load_sequence([command])
        tree = dock._sequence_tree
        tree.setCurrentItem(tree.topLevelItem(0))
        tabs = app._main_window.config_panel.tabs
        general = tabs.widget(0)
        magnet_label = next(label for label in general.findChildren(QLabel) if label.text() == "Magnet:")
        assert not magnet_label.isHidden()

        app_config["features"]["magnetic_field"] = False
        app._on_settings()

        assert tabs.widget(0) is general
        assert magnet_label.isHidden()
        assert command.magnet

    def test_make_safe_placeholders_show_reminders_from_worker(self, managed_measurement_app, qtbot):
        app = managed_measurement_app()

        def run_placeholders():
            app._pressure_panel._engine.make_safe()
            app._xray_panel._engine.make_safe()

        worker = Thread(target=run_placeholders)
        worker.start()
        qtbot.waitUntil(lambda: not worker.is_alive())
        worker.join()

        def reminders():
            return [box for box in app.findChildren(QMessageBox) if box.windowTitle() == "Make Safe"]

        qtbot.waitUntil(lambda: len(reminders()) == 2)
        assert {box.text().split(" Make Safe")[0] for box in reminders()} == {"Pressure/power", "X-ray"}
        for dialog in reminders():
            assert not dialog.isModal()
            assert dialog.isVisible()
            dialog.close()

    def test_toolbar_activates_open_and_minimised_windows(
        self, managed_measurement_app, monkeypatch, qapp, qtbot
    ):
        app = managed_measurement_app()
        app.resize(1480, 800)
        app.show()
        qapp.processEvents()
        windows = (
            (app._act_show_value_watch, app._value_watch),
            (app._act_show_log, app._log_viewer),
            (app._act_show_data_manager, app._data_manager),
            (app._act_show_temp_panel, app._temp_panel),
            (app._act_show_magnet_panel, app._magnet_panel),
            (app._act_show_motor_panel, app._motor_panel),
            (app._act_show_pressure_panel, app._pressure_panel),
            (app._act_show_xray_panel, app._xray_panel),
        )

        for action, window in windows:
            button = app._toolbar.widgetForAction(action)
            assert button is not None, action.text()
            raise_states = []
            raise_window = window.raise_
            activate_window = Mock(wraps=window.activateWindow)

            def record_raise():
                raise_states.append((window.isVisible(), window.isMinimized()))
                raise_window()

            with monkeypatch.context() as patch:
                patch.setattr(window, "raise_", record_raise)
                patch.setattr(window, "activateWindow", activate_window)
                qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
                assert window.isVisible(), action.text()

                app.raise_()
                qtbot.mouseClick(button, Qt.MouseButton.LeftButton)

                window.showMinimized()
                assert window.isMinimized(), action.text()
                qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
                assert not window.isMinimized(), action.text()

            assert raise_states == [(True, False)] * 3, action.text()
            assert activate_window.call_count == 3, action.text()
            window.hide()

    def test_refreshes_saved_preference_lists_after_cancel(self, managed_measurement_app, monkeypatch):
        app = managed_measurement_app()
        refreshed = []
        dialog = SimpleNamespace(
            exec=lambda: QDialog.DialogCode.Rejected,
            toolbar_saved=True,
            plugin_catalogue_saved=True,
        )
        monkeypatch.setattr(app_module, "SettingsDialog", lambda **_kwargs: dialog)
        monkeypatch.setattr(app, "_refresh_configured_toolbar_buttons", lambda: refreshed.append("toolbar"))
        monkeypatch.setattr(app._main_window.dock_panel, "refresh_plugins", lambda: refreshed.append("plugins"))
        monkeypatch.setattr(app, "_apply_app_config", lambda: refreshed.append("application"))

        app._on_settings()

        assert refreshed == ["toolbar", "plugins"]

    def test_creates_window(self, plugin_manager, managed_qt_widget):
        window = managed_qt_widget(MainWindow(plugin_manager=plugin_manager))
        assert window is not None

    def test_has_three_panels(self, plugin_manager, managed_qt_widget):
        window = managed_qt_widget(MainWindow(plugin_manager=plugin_manager))
        assert window.dock_panel is not None
        assert window.plot_widget is not None

    def test_collapsing_config_panel_gives_width_to_plot_and_restores_it(
        self, plugin_manager, managed_qt_widget, qapp
    ):
        window = managed_qt_widget(MainWindow(plugin_manager=plugin_manager))
        window.resize(1200, 700)
        window.show()
        qapp.processEvents()
        expanded_sizes = window._splitter.sizes()

        window.config_panel.set_collapsed(True)
        qapp.processEvents()
        collapsed_sizes = window._splitter.sizes()

        assert collapsed_sizes[2] < expanded_sizes[2]
        assert collapsed_sizes[1] > expanded_sizes[1]

        window.config_panel.set_collapsed(False)
        qapp.processEvents()
        restored_sizes = window._splitter.sizes()

        assert abs(restored_sizes[2] - expanded_sizes[2]) <= 1

    def test_plugin_and_sequence_lists_use_adjustable_vertical_splitter(
        self, plugin_manager, managed_qt_widget
    ):
        from qtpy.QtCore import Qt

        window = managed_qt_widget(MainWindow(plugin_manager=plugin_manager))
        dock = window.dock_panel
        splitter = dock._list_splitter

        assert splitter.orientation() == Qt.Orientation.Vertical
        assert splitter.widget(0) is dock._plugin_section
        assert splitter.widget(1) is dock._sequence_section
        sequence_layout = dock._sequence_section.layout()
        tab_index = next(
            index
            for index in range(sequence_layout.count())
            if sequence_layout.itemAt(index).layout() is dock._sequence_tab_layout
        )
        assert tab_index < sequence_layout.indexOf(dock._sequence_tree)

    def test_close_closes_lifecycle_sensitive_children(
        self, plugin_manager, managed_qt_widget, monkeypatch
    ):
        window = managed_qt_widget(MainWindow(plugin_manager=plugin_manager))
        plot_closed = []
        script_tab_closed = []
        original_close = window.plot_widget.close
        original_script_tab_close = window.script_tab.close

        def close_plot():
            plot_closed.append(True)
            return original_close()

        def close_script_tab():
            script_tab_closed.append(True)
            return original_script_tab_close()

        monkeypatch.setattr(window.plot_widget, "close", close_plot)
        monkeypatch.setattr(window.script_tab, "close", close_script_tab)
        window.close()

        assert plot_closed == [True]
        assert script_tab_closed == [True]
