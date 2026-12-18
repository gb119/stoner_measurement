"""Compose launcher controls from a configured controller provider."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from typing import Any

from qtpy.QtCore import QObject, Signal, Slot  # type: ignore[attr-defined]
from qtpy.QtGui import QAction, QIcon
from qtpy.QtWidgets import QMenu, QMessageBox, QWidget

from stoner_measurement.core.controller_providers import (
    ControllerInstance,
    ControllerProvider,
    ControllerRegistry,
    ControllerStatus,
    ControllerUnavailable,
)
from stoner_measurement.ui.engine_status_indicators import EngineActivityIndicator
from stoner_measurement.ui.widgets.make_safe_button import MakeSafeButton, start_make_safe
from stoner_measurement.ui.window_activation import show_window_in_front

logger = logging.getLogger(__name__)


class ControllerControls(QObject):
    """Host the menu, toolbar action, status and panel of one instance."""

    _status_changed = Signal(object)
    _activity = Signal()
    notice = Signal(str)

    def __init__(
        self,
        window: QWidget,
        registry: ControllerRegistry,
        instance: ControllerInstance,
        indicator: EngineActivityIndicator,
        *,
        icon: QIcon | None = None,
        show_text: str = "",
        stop_text: str = "Stop Engine",
        connection_label: str = "",
        save_settings: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> None:
        super().__init__(window)
        self._window = window
        self._registry = registry
        self._instance = instance
        self._panel_context = replace(registry.context, save_settings=save_settings)
        self._provider = registry.provider(instance.provider_id)
        self.indicator = indicator
        self.panel: QWidget | None = None
        self._subscriptions: list[Callable[[], None]] = []
        self._service = None
        self._closed = False
        self._state = ControllerStatus("unavailable")
        self.name = registry.label(instance)
        self._connection_label = connection_label or self.name
        self.open_action = QAction(icon or QIcon(), show_text or f"Show {self.name} Control", self)
        self._menu: QMenu | None = None
        self.refresh_provider_icon(32)
        self.open_action.setStatusTip(f"Open the {self.name.lower()} controller panel")
        self.open_action.triggered.connect(self._show_panel)
        self.stop_action = QAction(stop_text, self)
        self.stop_action.setStatusTip(
            f"Stop the {self.name.lower()} controller engine and disconnect hardware"
        )
        self.stop_action.triggered.connect(self._stop)
        self.make_safe_action = QAction("Make Safe", self)
        self.make_safe_action.setStatusTip("Run the controller's Make Safe action")
        self.make_safe_action.triggered.connect(self._make_safe)
        self._launcher_make_safe_action = self.make_safe_action
        self._status_changed.connect(self._update_status)
        self._activity.connect(self._blink)
        try:
            self._service = registry.require(instance.instance_id, object)
            if self._provider is not None:
                self._wire_status(self._provider)
        except ControllerUnavailable:
            pass  # The registry recorded the actionable diagnostic.
        except Exception:
            logger.exception("Could not subscribe to controller %s", instance.instance_id)
            self._state = ControllerStatus("error")
        self.indicator.set_status(self._state.text)
        self.open_action.setEnabled(self.has_panel)
        self.stop_action.setEnabled(self._supports("stop"))
        self.make_safe_action.setEnabled(self._supports("make_safe"))

    @property
    def has_panel(self) -> bool:
        """Return whether this instance can open a control panel."""
        return self._supports("create_panel")

    @property
    def show_on_toolbar(self) -> bool:
        """Return whether the provider requested its Open action on the toolbar."""
        return self._provider is not None and self._provider.toolbar and self.has_panel

    def _supports(self, action: str) -> bool:
        return self._service is not None and getattr(self._provider, action, None) is not None

    def _wire_status(self, provider: ControllerProvider) -> None:
        if provider.status is not None:
            self._state = provider.status(self._service)
        else:
            self._state = ControllerStatus(
                "ready", self._supports("connect"), self._supports("disconnect")
            )
        if provider.is_safe is not None:
            self.indicator.set_safe_state_reader(partial(provider.is_safe, self._service))
        if provider.subscribe is not None:
            self._subscriptions.append(
                provider.subscribe(self._service, self._status_changed.emit, self._activity.emit)
            )
        if provider.subscribe_notice is not None:
            self._subscriptions.append(provider.subscribe_notice(self._service, self.notice.emit))
        if self._supports("connect") or self._supports("disconnect"):
            self.indicator.set_context_menu_builder(self._connection_menu)

    @Slot(object)
    def _update_status(self, state: ControllerStatus) -> None:
        if not self._closed:
            self._state = state
            self.indicator.set_status(state.text)

    @Slot()
    def _blink(self) -> None:
        if not self._closed:
            self.indicator.blink()

    def _connection_menu(self) -> QMenu:
        menu = QMenu(self.indicator)
        for name, enabled in (
            ("connect", self._state.can_connect),
            ("disconnect", self._state.can_disconnect),
        ):
            if self._supports(name):
                action = menu.addAction(name.capitalize())
                action.setEnabled(enabled)
                action.triggered.connect(partial(self._invoke, name))
        return menu

    def share_make_safe_action(self, action: QAction) -> None:
        """Use the action shared with a control panel's Make Safe button."""
        if action is self.make_safe_action:
            return
        if self._menu is not None:
            if self.make_safe_action in self._menu.actions():
                self._menu.insertAction(self.make_safe_action, action)
                self._menu.removeAction(self.make_safe_action)
            elif self.stop_action in self._menu.actions():
                self._menu.insertAction(self.stop_action, action)
            else:
                self._menu.addAction(action)
        self.make_safe_action = action

    def add_menu(self, engines: QMenu, *, title: str = "") -> QMenu:
        """Add the actions supported by this controller in the Engines menu."""
        menu = engines.addMenu(self.open_action.icon(), title or self.name)
        self._menu = menu
        if self.has_panel:
            menu.addAction(self.open_action)
        if self._supports("make_safe"):
            menu.addAction(self.make_safe_action)
        if self._supports("stop"):
            if menu.actions():
                menu.addSeparator()
            menu.addAction(self.stop_action)
        if not menu.actions():
            menu.addAction(self.indicator.status_text.capitalize()).setEnabled(False)
        return menu

    def refresh_provider_icon(self, size: int) -> None:
        """Regenerate the provider's icon for the current toolbar size."""
        if self._provider is not None and self._provider.toolbar_icon is not None:
            try:
                icon = self._provider.toolbar_icon(size)
                self.open_action.setIcon(icon)
                if self._menu is not None:
                    self._menu.setIcon(icon)
            except Exception:
                logger.exception("Could not draw the %s controller icon", self._instance.instance_id)

    def get_panel(self) -> QWidget:
        """Construct the GUI view on demand, reusing it while it exists."""
        if self.panel is None:
            factory = self._provider.create_panel if self._provider is not None else None
            if self._closed or self._service is None or factory is None:
                raise ControllerUnavailable(f"No control panel for {self._instance.instance_id!r}.")
            panel = factory(self._service, self._panel_context)
            if not isinstance(panel, QWidget):
                raise TypeError("A controller panel must be a QWidget.")
            button = getattr(panel, "make_safe_button", None)
            if isinstance(button, MakeSafeButton) and self._supports("make_safe"):
                button.operation = partial(self._registry.make_safe, self._instance.instance_id)
                self.share_make_safe_action(button.action)
            self.panel = panel
            panel.destroyed.connect(self._forget_panel)
        return self.panel

    @Slot()
    def _forget_panel(self) -> None:
        self.panel = None
        if not self._closed:
            self.share_make_safe_action(self._launcher_make_safe_action)

    @Slot()
    def _show_panel(self) -> None:
        try:
            show_window_in_front(self.get_panel())
        except Exception as exc:
            self._show_error("Open Control Panel", exc)

    @Slot()
    def _stop(self) -> None:
        self._invoke("stop")

    def _invoke(self, name: str) -> None:
        if self._closed:
            return
        try:
            getattr(self._provider, name)(self._service)
        except Exception as exc:
            if name in {"connect", "disconnect"}:
                label = self._connection_label
                QMessageBox.warning(
                    self._window,
                    f"{label} {name.capitalize()}",
                    f"Could not {name} {label.lower()}.\n\n{exc}",
                )
            else:
                self._show_error(name.capitalize(), exc)

    @Slot()
    def _make_safe(self) -> None:
        if self._closed or not self._launcher_make_safe_action.isEnabled():
            return
        self._launcher_make_safe_action.setEnabled(False)
        start_make_safe(
            partial(self._registry.make_safe, self._instance.instance_id), self._make_safe_finished
        )

    @Slot(object)
    def _make_safe_finished(self, error: Exception | None) -> None:
        if not self._closed:
            self._launcher_make_safe_action.setEnabled(True)
            if error is not None:
                self._show_error("Make Safe", error)

    def _show_error(self, action: str, error: Exception) -> None:
        logger.error("%s failed for controller %s: %s", action, self._instance.instance_id, error)
        QMessageBox.warning(self._window, f"{self.name} {action}", str(error))

    def close(self) -> None:
        """Detach the UI from its service before the registry shuts it down."""
        self._closed = True
        self.open_action.setEnabled(False)
        self.stop_action.setEnabled(False)
        self.make_safe_action.setEnabled(False)
        self.indicator.set_context_menu_builder(None)
        self.indicator.set_safe_state_reader(lambda: False)
        for unsubscribe in reversed(self._subscriptions):
            try:
                unsubscribe()
            except Exception:
                logger.exception("Could not unsubscribe controller %s", self._instance.instance_id)
        self._subscriptions.clear()
        if self.panel is not None:
            self.panel.close()
