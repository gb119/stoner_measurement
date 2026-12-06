"""Integration tests for the main UI window."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from qtpy.QtCore import Qt
from qtpy.QtWidgets import QDialog

from stoner_measurement import app as app_module
from stoner_measurement.ui.main_window import MainWindow


class TestMainWindow:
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
