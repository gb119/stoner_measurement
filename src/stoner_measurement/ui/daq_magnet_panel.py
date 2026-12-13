"""Manual control and readback for one configured DAQ magnet."""

from __future__ import annotations

import math
from time import monotonic

from qtpy.QtCore import Qt, Slot
from qtpy.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from stoner_measurement.daq_magnet_control.engine import DaqMagnetService
from stoner_measurement.instruments.daq_magnet_profile import FieldSegment
from stoner_measurement.ui.widgets import SISpinBox
from stoner_measurement.ui.widgets.make_safe_button import MakeSafeButton


class DaqMagnetPanel(QWidget):
    """Operate a DAQ magnet while retaining the service when the window closes."""

    def __init__(self, service: DaqMagnetService) -> None:
        super().__init__()
        self._service = service
        self._subscribed = False
        profile = service.profile
        self.setWindowTitle(f"DAQ Magnet Control · {profile.output}")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.reading = QLabel(self)
        self.supply = QLabel(self)
        self.demand = QLabel(self)
        self.target = SISpinBox(self, value=profile.safe_field, suffix="T", siPrefix=True)
        self.target.setMinimum(profile.field_limits[0])
        self.target.setMaximum(profile.field_limits[1])
        self.rate = SISpinBox(self, value=profile.maximum_rate, suffix="T/s", siPrefix=True)
        self.rate.setMinimum(profile.maximum_rate / profile.max_samples)
        self.rate.setMaximum(profile.maximum_rate)
        form.addRow("Connection and operation", self.status)
        form.addRow(
            "Calibration",
            QLabel(f"{profile.calibration} · {profile.command_kind} programming", self),
        )
        form.addRow("Field readback", self.reading)
        form.addRow("Supply readback", self.supply)
        form.addRow("Active field demand", self.demand)
        form.addRow("Target field", self.target)
        form.addRow("Maximum ramp rate", self.rate)
        layout.addLayout(form)
        actions = QHBoxLayout()
        self.connection_button = QPushButton("Connect", self)
        self.ramp_button = QPushButton("Ramp and Hold", self)
        self.stop_button = QPushButton("Stop Ramp", self)
        self.recover_button = QPushButton("Verify Output", self)
        self.safe_button = MakeSafeButton(service, self)
        self.connection_button.clicked.connect(self._connect_or_disconnect)
        self.ramp_button.clicked.connect(self._ramp)
        self.stop_button.clicked.connect(service.stop)
        self.recover_button.clicked.connect(lambda: service.recover())
        for button in (
            self.connection_button,
            self.ramp_button,
            self.stop_button,
            self.recover_button,
            self.safe_button,
        ):
            actions.addWidget(button)
        layout.addLayout(actions)
        layout.addStretch(1)
        self._refresh(service.state)

    @Slot()
    def _connect_or_disconnect(self) -> None:
        if self._service.state.connection == "connected":
            self._service.disconnect()
        else:
            self._service.connect()

    @Slot()
    def _ramp(self) -> None:
        try:
            self._service.begin(
                (FieldSegment(float(self.target.value()), float(self.rate.value())),)
            )
        except (ValueError, RuntimeError) as error:
            self.status.setText(str(error))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._subscribed:
            self._service.publisher.updated.connect(
                self._refresh, Qt.ConnectionType.QueuedConnection
            )
            self._subscribed = True
        self._refresh(self._service.state)

    def closeEvent(self, event) -> None:
        if self._subscribed:
            self._service.publisher.updated.disconnect(self._refresh)
            self._subscribed = False
        super().closeEvent(event)

    @Slot(object)
    def _refresh(self, state) -> None:
        details = [state.connection]
        if state.phase is not None:
            details.append(state.phase.value)
        if state.owner is not None:
            details.append("Manual" if state.owner == "Manual" else "Owned by operation")
        if state.output_confirmed:
            details.append("Output verified")
        if state.message:
            details.append(state.message)
        self.status.setText(" · ".join(details))
        sample = state.sample
        if sample is None:
            self.reading.setText("Unavailable")
            self.supply.setText("Unavailable")
            self.demand.setText("Unavailable")
        else:
            stale = (
                state.connection != "connected"
                or monotonic() - sample.monotonic_time > self._service.profile.max_sample_age
            )
            provenance = f"last valid {sample.source}" if stale else sample.source
            self.reading.setText(f"{sample.field:.6g} T ({provenance})")
            supply = [
                f"{value:.6g} {unit}"
                for value, unit in ((sample.supply_current, "A"), (sample.supply_voltage, "V"))
                if math.isfinite(value)
            ]
            self.supply.setText(", ".join(supply) or "Unavailable")
            self.demand.setText(f"{sample.demand:.6g} T · {sample.output_voltage:.6g} V feedback")
        connected = state.connection == "connected"
        active = state.owner is not None
        self.connection_button.setText("Disconnect" if connected else "Connect")
        self.connection_button.setEnabled(
            not active and state.connection in {"connected", "disconnected"}
        )
        self.ramp_button.setEnabled(connected and not active)
        self.target.setEnabled(not active)
        self.rate.setEnabled(not active)
        self.stop_button.setEnabled(active)
        self.recover_button.setEnabled(not active and state.connection == "error")
        self.safe_button._refresh_button()
