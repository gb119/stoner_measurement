"""Retired controls must not open as top-level windows during Qt event delivery."""

import pytest
from qtpy.QtCore import QCoreApplication, QEvent, QObject, QSettings
from qtpy.QtWidgets import QCheckBox, QComboBox, QLabel

from stoner_measurement.core.plugin_manager import PluginManager
from stoner_measurement.plugins.command import PlotPointsCommand
from stoner_measurement.ui.config_panel import ConfigPanel
from stoner_measurement.ui.dock_panel import DockPanel
from stoner_measurement.ui.value_watch import ValueSelectionWidget, ValueWatchWindow


class _WidgetRetirement(QObject):
    """Capture transient show events that may precede deferred deletion."""

    def __init__(self, widget):
        super().__init__()
        self.opened_as_window = False
        self.deleted = False
        widget.installEventFilter(self)
        widget.destroyed.connect(self._mark_deleted)

    def eventFilter(self, widget, event):  # noqa: N802
        if event.type() == QEvent.Type.Show and widget.isWindow():
            self.opened_as_window = True
        return False

    def _mark_deleted(self):
        self.deleted = True

    def assert_retired(self, widget):
        # Deliver a queued layout show even when deletion is already pending.
        QCoreApplication.sendPostedEvents(widget, QEvent.Type.MetaCall)
        QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
        assert not self.opened_as_window
        assert self.deleted


def test_plot_points_catalog_refresh_retires_y_controls(
    qapp, engine, managed_qt_widget, managed_plugin_config_tabs
):
    panel = managed_qt_widget(ConfigPanel(PluginManager()))
    command = PlotPointsCommand()
    engine.add_plugin("points", command)
    catalog = {"p:x": "1.0", "p:y": "2.0"}
    command.engine_namespace["_values"] = catalog
    command.x_key = "p:x"
    command.y_entries = [{"key": "p:y"}]
    settings = dict(managed_plugin_config_tabs(command))["General"]
    panel.show_plugin(command)
    panel.tabs.setCurrentWidget(settings)
    panel.show()
    qapp.processEvents()

    engine.values_catalog_changed.emit(catalog)
    retired = managed_qt_widget(settings.findChild(QComboBox, "plot_points_y_value_p:y"))
    events = _WidgetRetirement(retired)
    engine.values_catalog_changed.emit(catalog)

    events.assert_retired(retired)
    assert settings.findChild(QComboBox, "plot_points_y_value_p:y").currentText() == "p:y"


def test_value_watch_catalog_refresh_retires_checkboxes(qapp, managed_qt_widget):
    selector = managed_qt_widget(ValueSelectionWidget())
    selector.show()
    qapp.processEvents()

    selector.set_catalog({"A": "1", "B": "2", "C": "3"})
    retired = managed_qt_widget(next(box for box in selector.findChildren(QCheckBox) if box.text() == "A"))
    events = _WidgetRetirement(retired)
    selector.set_catalog({"New": "4"})

    events.assert_retired(retired)


def test_value_watch_removing_selection_retires_readout(qapp, engine, monkeypatch, tmp_path, managed_qt_widget):
    monkeypatch.setattr(
        "stoner_measurement.ui.value_watch.QSettings",
        lambda: QSettings(str(tmp_path / "watch.ini"), QSettings.Format.IniFormat),
    )
    window = managed_qt_widget(ValueWatchWindow(engine))
    window.show()
    qapp.processEvents()
    catalog = {"Signal": "1.0"}
    window._apply_values_catalog(catalog)

    window._selector.set_catalog(catalog, {"Signal"})
    retired = managed_qt_widget(window._displays["Signal"])
    events = _WidgetRetirement(retired)
    window._selector.set_catalog(catalog, set())

    events.assert_retired(retired)
    assert window._displays == {}


def test_removing_dock_monitor_retires_widget(qapp, managed_qt_widget):
    dock = managed_qt_widget(DockPanel(plugin_manager=PluginManager()))
    persistent = QLabel("Permanent monitor")
    dock.add_monitor_widget("persistent", persistent)
    dock.show()
    qapp.processEvents()

    retired = managed_qt_widget(QLabel("Temporary monitor"))
    dock.add_monitor_widget("temporary", retired)
    events = _WidgetRetirement(retired)
    dock.remove_monitor_widget("temporary")

    events.assert_retired(retired)
    assert dock.monitor_widgets == {"persistent": persistent}
    assert persistent.isVisible()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
