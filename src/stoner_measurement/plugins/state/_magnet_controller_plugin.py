"""Shared support for magnet-controller state plugins."""

from __future__ import annotations

import math
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from threading import Event
from typing import TYPE_CHECKING

from qtpy.QtCore import QEventLoop, QObject, Qt, QThread, QTimer
from qtpy.QtWidgets import (
    QApplication,
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from stoner_measurement.builtin_controllers import MAGNET_INSTANCE_ID
from stoner_measurement.core.builtin_controller_adapter import legacy_controller
from stoner_measurement.core.plugin_outputs import PluginOutputs, ScalarOutput
from stoner_measurement.instruments.magnet_controller import HeaterState
from stoner_measurement.magnet_control.engine import MagnetControllerEngine, SwitchHeaterNotReady
from stoner_measurement.qt_compat import pyqtSignal, pyqtSlot
from stoner_measurement.ui.widgets import SISpinBox

if TYPE_CHECKING:
    from stoner_measurement.instruments.magnet_controller import MagnetController
    from stoner_measurement.magnet_control.types import MagnetEngineState

_OUTPUT_OPTIONS = ("field", "current", "voltage")
_HEATER_TRANSITION_TIMEOUT_SECONDS = 120.0


@dataclass
class _HeaterConfirmation:
    stop_event: Event | None
    done: Event = field(default_factory=Event)
    confirmed: bool = False
    error: Exception | None = None

    def cancelled(self) -> bool:
        return self.done.is_set() or (self.stop_event is not None and self.stop_event.is_set())


class _HeaterConfirmationDialog(QObject):
    """Ask for consent on the GUI thread while the sequence worker waits."""

    requested = pyqtSignal(object)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.requested.connect(self._show, Qt.ConnectionType.QueuedConnection)

    def confirm(self, stop_event: Event | None) -> bool:
        app = QApplication.instance()
        if not isinstance(app, QApplication):
            raise RuntimeError("Switch heater activation requires an operator confirmation dialog.")
        if self.thread() != app.thread():
            raise RuntimeError("The switch heater dialog requires a magnet plugin owned by the GUI thread.")
        request = _HeaterConfirmation(stop_event)
        if QThread.currentThread() == app.thread():
            self._show(request)
        else:
            try:
                self.requested.emit(request)
                while not request.done.wait(0.05):
                    if request.cancelled():
                        return False
            finally:
                request.done.set()
        if request.error is not None:
            raise request.error
        return request.confirmed and (stop_event is None or not stop_event.is_set())

    @pyqtSlot(object)
    def _show(self, request: _HeaterConfirmation) -> None:
        try:
            if request.cancelled():
                return
            box = QMessageBox(QApplication.activeWindow())
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Magnet Switch Heater")
            box.setText("The switch heater is off. Turn it on and continue the sequence?")
            activate = box.addButton("Turn On Heater", QMessageBox.ButtonRole.AcceptRole)
            abort = box.addButton("Abort Script", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(abort)
            box.setEscapeButton(abort)
            timer = QTimer(box)
            if request.stop_event is not None:
                timer.timeout.connect(lambda: box.reject() if request.cancelled() else None)
                timer.start(50)
            try:
                box.exec()
                request.confirmed = box.clickedButton() is activate
            finally:
                timer.stop()
                box.deleteLater()
        except Exception as exc:
            request.error = exc
        finally:
            request.done.set()


def _normalise_outputs(values: Iterable[str] | None) -> list[str] | None:
    """Normalise selected output names.

    Returns ``None`` when all supported outputs are selected so the plugin can
    preserve the existing "all outputs" sentinel used by state plugins.
    """
    if values is None:
        return None
    selected: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = str(value).strip().lower()
        if key in _OUTPUT_OPTIONS and key not in seen:
            selected.append(key)
            seen.add(key)
    return None if len(selected) == len(_OUTPUT_OPTIONS) else selected


class MagnetControllerPluginMixin:
    """Shared engine-backed behaviour for magnet state scan/sweep plugins."""

    @property
    def controller_features(self) -> frozenset[str]:
        return frozenset({"magnetic_field"})

    def _init_magnet_controller_plugin(self) -> None:
        self.ramp_rate: float | str = 0.1
        self.use_plugin_ramp_rate: bool = True
        self.report_outputs: list[str] | None = None
        self._heater_confirmation = _HeaterConfirmationDialog(self)

    def _refresh_catalogs(self) -> None:
        if self.sequence_engine is not None:
            self.sequence_engine._rebuild_data_catalogs()  # noqa: SLF001

    def _engine(self) -> MagnetControllerEngine:
        return legacy_controller(self.sequence_engine, MAGNET_INSTANCE_ID, MagnetControllerEngine)

    def _ensure_connected(self) -> MagnetControllerEngine:
        engine = self._engine()
        if engine.connected_driver is None:
            engine.connect_preferred_driver()
        return engine

    def _engine_state(
        self,
        *,
        refresh: bool = False,
        max_age_seconds: float | None = None,
    ) -> MagnetEngineState:
        engine = self._engine()
        state = engine.get_engine_state()
        stale = max_age_seconds is not None and engine.state_cache_age_seconds > max_age_seconds
        if (refresh or stale) and engine.connected_driver is not None:
            state = engine.read_controller_state() or engine.get_engine_state()
        return state

    def _magnet_limits(self) -> tuple[float, float]:
        self._raise_if_quenched(self._engine_state())
        limits = self._engine().get_limits()
        max_field = None if limits is None else limits.max_field
        return (float("-inf"), float("inf") if max_field is None else float(max_field))

    def _raise_if_quenched(self, state: MagnetEngineState) -> None:
        """Raise to stop scripts when the magnet controller reports a quench."""
        if state.reading is not None and state.reading.quench_detected:
            raise RuntimeError("Magnet controller reported a quench condition.")

    @property
    def limits(self) -> tuple[float, float]:
        return self._magnet_limits()

    def connect(self) -> None:
        self._ensure_connected()
        self._raise_if_quenched(self._engine_state(refresh=True))

    def configure(self) -> None:
        super().configure()
        self._raise_if_quenched(self._engine_state())
        if self.use_plugin_ramp_rate:
            self._engine().set_ramp_rate_field(self.eval_float(self.ramp_rate))

    def disconnect(self) -> None:
        """Leave the shared engine running."""

    def set_state(self, value: float) -> None:
        engine = self._ensure_connected()
        self._raise_if_quenched(self._engine_state(refresh=True))
        if self.use_plugin_ramp_rate:
            engine.set_ramp_rate_field(self.eval_float(self.ramp_rate))
        self._start_field_ramp(engine, float(value))

    def set_target(self, value: float) -> None:
        engine = self._ensure_connected()
        self._raise_if_quenched(self._engine_state(refresh=True))
        self._start_field_ramp(engine, float(value))

    def _start_field_ramp(self, engine: MagnetControllerEngine, value: float) -> None:
        try:
            engine.ramp_to_field(value, require_heater_on=True)
        except SwitchHeaterNotReady as exc:
            self._prepare_switch_heater(engine, exc)
            engine.ramp_to_field(value, require_heater_on=True, expected_driver=exc.driver)

    def _prepare_switch_heater(
        self, engine: MagnetControllerEngine, pending: SwitchHeaterNotReady
    ) -> None:
        """Obtain approval when needed and wait for the switch to open."""
        thread = getattr(self.sequence_engine, "_thread", None)
        stop_event = getattr(thread, "_stop_event", None)
        driver = pending.driver
        state = pending.state
        if state in {HeaterState.WARMING, HeaterState.COOLING}:
            state = self._wait_for_switch_heater(
                engine, driver, {HeaterState.ON, HeaterState.OFF}, stop_event
            )
        if state is HeaterState.OFF:
            if not self._heater_confirmation.confirm(stop_event):
                raise KeyboardInterrupt("Magnet switch heater activation declined.")
            engine.confirm_heater_on(driver)
        self._wait_for_switch_heater(engine, driver, {HeaterState.ON}, stop_event)

    @staticmethod
    def _wait_for_switch_heater(
        engine: MagnetControllerEngine,
        driver: MagnetController,
        ready_states: set[HeaterState],
        stop_event: Event | None,
    ) -> HeaterState:
        started = time.monotonic()
        while time.monotonic() - started < _HEATER_TRANSITION_TIMEOUT_SECONDS:
            if stop_event is not None and stop_event.is_set():
                raise KeyboardInterrupt("Sequence stopped while waiting for the magnet switch heater.")
            state = engine.read_switch_heater_state(driver)
            if state in ready_states:
                return state
            if state not in {HeaterState.ON, HeaterState.OFF, HeaterState.WARMING, HeaterState.COOLING}:
                raise RuntimeError("Cannot verify magnet switch heater readiness.")
            app = QApplication.instance()
            if app is not None and QThread.currentThread() == app.thread():
                loop = QEventLoop()
                QTimer.singleShot(500, loop.quit)
                loop.exec()
            elif stop_event is not None:
                stop_event.wait(0.5)
            else:
                time.sleep(0.5)
        raise TimeoutError("Timed out waiting for the magnet switch heater.")

    def set_rate(self, value: float) -> None:
        self.ramp_rate = max(0.0, float(value))
        if self.use_plugin_ramp_rate:
            self._apply_field_rate(self.ramp_rate, self._engine())

    def _apply_field_rate(self, rate: float, engine: MagnetControllerEngine) -> None:
        """Set the field rate on the connected, healthy magnet engine."""
        self._raise_if_quenched(self._engine_state())
        if engine.connected_driver is not None:
            engine.set_ramp_rate_field(rate)

    def get_state(self) -> float:
        state = self._engine_state()
        if state.reading is None:
            state = self._engine_state(refresh=True)
        self._raise_if_quenched(state)
        if state.reading is not None and state.reading.field is not None:
            return float(state.reading.field)
        if state.target_field is not None:
            return float(state.target_field)
        return float(self._state_output_value)

    def is_at_target(self) -> bool:
        state = self._engine_state(max_age_seconds=self._controller_readback_max_age)
        self._raise_if_quenched(state)
        return bool(state.at_target)

    @property
    def field(self) -> float:
        state = self._engine_state()
        self._raise_if_quenched(state)
        if state.reading is None or state.reading.field is None:
            return math.nan
        return float(state.reading.field)

    @property
    def current(self) -> float:
        state = self._engine_state()
        self._raise_if_quenched(state)
        if state.reading is None:
            return math.nan
        return float(state.reading.current)

    @property
    def voltage(self) -> float:
        state = self._engine_state()
        self._raise_if_quenched(state)
        if state.reading is None or state.reading.voltage is None:
            return math.nan
        return float(state.reading.voltage)

    def declared_outputs(self) -> PluginOutputs:
        """Declare configured outputs and their physical units together."""
        outputs = super().declared_outputs()
        selected = _OUTPUT_OPTIONS if self.report_outputs is None else tuple(self.report_outputs)
        var = self.instance_name
        for option, label, attribute, unit in [
            ("field", "Field", "field", "T"),
            ("current", "Current", "current", "A"),
            ("voltage", "Voltage", "voltage", "V"),
        ]:
            if option in selected:
                outputs.values[f"{var}:{label}"] = ScalarOutput(f"{var}.{attribute}", unit)
        return outputs

    def _magnet_settings_to_json(self) -> dict[str, object]:
        return {
            "ramp_rate": self.ramp_rate,
            "report_outputs": None if self.report_outputs is None else list(self.report_outputs),
        }

    def _restore_magnet_settings(self, data: dict[str, object]) -> None:
        if "ramp_rate" in data:
            self.ramp_rate = data["ramp_rate"]  # type: ignore[assignment]
        if "report_outputs" in data:
            raw = data["report_outputs"]
            self.report_outputs = _normalise_outputs(raw if isinstance(raw, list) else None)

    def _plugin_config_tabs(self) -> QWidget | None:
        return _MagnetControllerSettingsWidget(self)


class _MagnetControllerSettingsWidget(QWidget):
    """Configuration widget shared by magnet controller scan/sweep plugins."""

    def __init__(self, plugin: MagnetControllerPluginMixin, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._plugin = plugin
        self._output_checks: dict[str, QCheckBox] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        form = QFormLayout()

        self._ramp_rate_spin = SISpinBox(allow_expressions=True)
        self._ramp_rate_spin.setOpts(bounds=(0.0, 1e9), decimals=6)
        self._ramp_rate_spin.setValue(self._plugin.ramp_rate)
        self._ramp_rate_spin.sigValueChanged.connect(
            lambda spin: setattr(self._plugin, "ramp_rate", spin.value())
        )
        form.addRow("Ramp rate:", self._ramp_rate_spin)
        outputs_row = QHBoxLayout()
        selected = set(
            _OUTPUT_OPTIONS if self._plugin.report_outputs is None else self._plugin.report_outputs
        )
        for name in _OUTPUT_OPTIONS:
            check = QCheckBox(name.title(), self)
            check.setChecked(name in selected)
            check.stateChanged.connect(self._on_outputs_changed)
            self._output_checks[name] = check
            outputs_row.addWidget(check)
        outputs_row.addStretch(1)
        outputs_widget = QWidget(self)
        outputs_widget.setLayout(outputs_row)
        form.addRow("Reported outputs:", outputs_widget)

        root.addLayout(form)
        root.addStretch(1)

    def _on_outputs_changed(self) -> None:
        selected = [name for name, check in self._output_checks.items() if check.isChecked()]
        self._plugin.report_outputs = _normalise_outputs(selected)
        self._plugin._refresh_catalogs()
