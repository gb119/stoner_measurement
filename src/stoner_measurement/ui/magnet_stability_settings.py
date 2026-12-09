"""Editor for the magnet's ordered field stability bands."""

from __future__ import annotations

from dataclasses import replace

from qtpy.QtCore import Qt
from qtpy.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from stoner_measurement.magnet_control.types import (
    MagnetStabilityBand,
    MagnetStabilityConfig,
    MagnetStabilityDiagnostics,
)
from stoner_measurement.qt_compat import pyqtSignal
from stoner_measurement.ui.widgets import SISpinBox, WrappingLabel


class MagnetStabilitySettingsWidget(QWidget):
    """Edit stability bands and inspect live values in the Magnet Control panel."""

    apply_requested = pyqtSignal()

    def __init__(self, config: MagnetStabilityConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        priority = QLabel(
            "The first row whose upper limit covers the absolute target field applies. "
            "The last row also covers higher targets.",
            self,
        )
        priority.setWordWrap(True)
        layout.addWidget(priority)

        self._table = QTableWidget(0, 4, self)
        self._table.setObjectName("magnet_stability_table")
        self._table.setAccessibleName("Magnet stability bands")
        self._table.setHorizontalHeaderLabels(
            ["Max abs. field (T)", "Tolerance (T)", "Max drift (T/min)", "Window (s)"]
        )
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        layout.addWidget(self._table)

        self._holdoff = SISpinBox(
            self, value=config.unstable_holdoff_s, bounds=(0, None), suffix="s", siPrefix=True
        )
        self._holdoff.setObjectName("magnet_stability_holdoff")
        holdoff_form = QFormLayout()
        holdoff_form.addRow("Unstable holdoff:", self._holdoff)
        layout.addLayout(holdoff_form)

        actions = QHBoxLayout()
        for label, handler in (
            ("Add Band", self._add_band),
            ("Remove Band", self._remove_band),
            ("Move Up", lambda: self._move_band(-1)),
            ("Move Down", lambda: self._move_band(1)),
        ):
            button = QPushButton(label, self)
            button.clicked.connect(handler)
            actions.addWidget(button)
        actions.addStretch()
        apply_button = QPushButton("Apply Stability Table", self)
        apply_button.clicked.connect(self.apply_requested)
        actions.addWidget(apply_button)
        layout.addLayout(actions)

        diagnostics_check = QCheckBox("Show live stability diagnostics", self)
        diagnostics_check.setObjectName("magnet_stability_diagnostics_toggle")
        layout.addWidget(diagnostics_check)
        self._diagnostics_label = WrappingLabel("No stability data", self)
        self._diagnostics_label.setObjectName("magnet_stability_diagnostics")
        self._diagnostics_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._diagnostics_label.hide()
        diagnostics_check.toggled.connect(self._diagnostics_label.setVisible)
        layout.addWidget(self._diagnostics_label)
        layout.addStretch()

        for band in config.bands:
            self._append_row(
                tuple(map(str, (band.max_field_t, band.tolerance_t, band.min_rate, band.window_s)))
            )
        self._resize_table()

    def update_diagnostics(self, diagnostics: MagnetStabilityDiagnostics | None) -> None:
        """Show live stability criteria, values and time within tolerance."""
        if diagnostics is None:
            self._diagnostics_label.setText("No stability data")
            return

        band = diagnostics.band
        elapsed = diagnostics.within_tolerance_s
        field_result = "Within tolerance" if elapsed is not None else "Outside tolerance"
        drift_result = "Below limit" if diagnostics.drift_within_limit else "At or above limit"
        window_result = "Window met" if diagnostics.settling_window_met else "Window pending"
        self._diagnostics_label.setText(
            f"Field error {diagnostics.field_error_t:+.6g} T "
            f"(min {diagnostics.min_field_error_t:+.6g}, max {diagnostics.max_field_error_t:+.6g}, "
            f"limit ±{band.tolerance_t:g}) — {field_result}\n"
            f"Field drift {diagnostics.field_rate_t_per_min:+.6g} T/min "
            f"(min {diagnostics.min_field_rate_t_per_min:+.6g}, "
            f"max {diagnostics.max_field_rate_t_per_min:+.6g}, limit ±{band.min_rate:g}) — {drift_result}\n"
            f"Time within tolerance {elapsed or 0.0:.1f} s / {band.window_s:g} s — {window_result}"
        )

    def configuration(self, base: MagnetStabilityConfig) -> MagnetStabilityConfig:
        """Validate the table and return its settings with the legacy defaults retained."""
        bands = []
        for row in range(self._table.rowCount()):
            try:
                upper, tolerance, rate, window = map(float, self._row_text(row))
                bands.append(MagnetStabilityBand(upper, tolerance, rate, window))
            except ValueError as exc:
                raise ValueError(f"Band {row + 1}: {exc}") from exc
        return replace(base, bands=tuple(bands), unstable_holdoff_s=float(self._holdoff.value()))

    def _row_text(self, row: int) -> tuple[str, ...]:
        return tuple(
            self._table.item(row, column).text() for column in range(self._table.columnCount())
        )

    def _append_row(self, values: tuple[str, ...]) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)
        for column, value in enumerate(values):
            self._table.setItem(row, column, QTableWidgetItem(value))

    def _resize_table(self) -> None:
        # Keep the controls and table together. Long tables scroll internally.
        height = self._table.horizontalHeader().height() + 2 * self._table.frameWidth()
        height += sum(self._table.rowHeight(row) for row in range(min(self._table.rowCount(), 8)))
        self._table.setFixedHeight(height + 2)

    def _add_band(self) -> None:
        last_row = self._table.rowCount() - 1
        upper, *criteria = self._row_text(last_row)
        try:
            next_upper = str(float(upper) + 1.0)
        except ValueError:
            next_upper = upper
        self._append_row((next_upper, *criteria))
        self._resize_table()
        self._table.selectRow(last_row + 1)

    def _remove_band(self) -> None:
        if self._table.rowCount() > 1:
            row = self._table.currentRow()
            self._table.removeRow(row if row >= 0 else self._table.rowCount() - 1)
            self._resize_table()

    def _move_band(self, offset: int) -> None:
        row = self._table.currentRow()
        target = row + offset
        if row < 0 or not 0 <= target < self._table.rowCount():
            return
        for column in range(self._table.columnCount()):
            current = self._table.takeItem(row, column)
            self._table.setItem(row, column, self._table.takeItem(target, column))
            self._table.setItem(target, column, current)
        self._table.selectRow(target)
