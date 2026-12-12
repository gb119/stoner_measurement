"""TracePlugin — abstract base class for plugins that collect (x, y) traces.

Trace plugins acquire a complete sequence of data points from one or more
instrument channels.  Examples include current-voltage characteristics,
frequency sweeps, and time-series captures.

Each measurement trace is represented by a :class:`TraceData` object that is
backed by a :class:`pandas.DataFrame`. The DataFrame index is an ordinary row
index. The independent coordinate and dependent variables are columns, each
annotated with a role identifying x, primary y data, auxiliary data or errors.
Unified output declarations publish access expressions and optional empty
configured schemas independently of the acquired tables.

All TracePlugin subclasses share a standard lifecycle API used by the sequence
engine:

1. :meth:`~TracePlugin.connect` — open instrument connections and verify the
   instrument identity.
2. :meth:`~TracePlugin.configure` — push plugin settings to the instrument.
3. :meth:`~TracePlugin.measure` — trigger and collect the complete multipoint
   acquisition as a mapping of trace names to complete :class:`TraceData`
   tables.
4. :meth:`~TracePlugin.disconnect` — cleanly release all reserved resources.

For hardware-backed trace plugins, the expected lifecycle is slightly more
specific:

* :meth:`~TracePlugin.connect` should establish transport sessions and confirm
  that the expected instruments are present, but should avoid enabling outputs
  or starting sweeps.
* :meth:`~TracePlugin.configure` should fully program the instrument state
  needed for acquisition. When the hardware uses a persistent source or output,
  configuration should leave that output enabled so repeated
  :meth:`~TracePlugin.measure` calls can reuse the configured state without
  reconfiguration.
* :meth:`~TracePlugin.measure` should acquire a fresh trace using the existing
  configured state. On the success path it should not tear down the output or
  reset the configuration needed for the next measurement.
* :meth:`~TracePlugin.disconnect` should be responsible for returning hardware
  to a safe idle state, including disabling persistent outputs before closing
  transports.

This convention keeps repeated trace acquisition fast and predictable while
making shutdown ownership explicit.

Status during these operations is reported via the :attr:`~TracePlugin.status`
property and the :attr:`~TracePlugin.status_changed` signal using the
:class:`TraceStatus` enum.
"""

from __future__ import annotations

import enum
from abc import abstractmethod
from collections.abc import Callable
from typing import Any, ClassVar

import numpy as np
from qtpy.QtCore import QObject, Qt
from qtpy.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QVBoxLayout,
    QWidget,
)

from stoner_measurement.core.plugin_outputs import (
    PluginOutputs,
    ScalarOutput,
    TraceOutput,
    output_view,
    project_outputs,
    trace_outputs,
)
from stoner_measurement.core.trace_data import COLUMN_ROLE_X, COLUMN_ROLE_Y, TraceData
from stoner_measurement.plugins.base_plugin import (
    BasePlugin,
    _ABCQObjectMeta,
    _populate_plugin_identity_form,
    lifecycle_noop,
)
from stoner_measurement.qt_compat import pyqtSignal
from stoner_measurement.scan import (
    ArbitraryFunctionScanGenerator,
    BaseScanGenerator,
    FunctionScanGenerator,
    ListScanGenerator,
    RampScanGenerator,
    SteppedScanGenerator,
)


class TraceStatus(enum.Enum):
    """Operational status of a :class:`TracePlugin`.

    Used by the :attr:`~TracePlugin.status` property and the
    :attr:`~TracePlugin.status_changed` signal to communicate the current
    lifecycle phase to the sequence engine and the user interface.

    Attributes:
        IDLE:
            No operation is in progress; the plugin is ready to accept the
            next lifecycle call.
        CONNECTING:
            :meth:`~TracePlugin.connect` is executing; instrument connections
            are being opened and/or verified.
        CONFIGURING:
            :meth:`~TracePlugin.configure` is executing; instrument settings
            are being applied.
        MEASURING:
            :meth:`~TracePlugin.measure` is active and data points are being
            acquired.
        DATA_AVAILABLE:
            A :meth:`~TracePlugin.measure` call has completed successfully;
            the most-recently acquired trace is ready for use.
        DISCONNECTING:
            :meth:`~TracePlugin.disconnect` is executing; resources are being
            released.
        ERROR:
            An unrecoverable error occurred during a lifecycle call.

    Examples:
        >>> TraceStatus.IDLE.value
        'idle'
        >>> TraceStatus("measuring") is TraceStatus.MEASURING
        True
    """

    IDLE = "idle"
    CONNECTING = "connecting"
    CONFIGURING = "configuring"
    MEASURING = "measuring"
    DATA_AVAILABLE = "data_available"
    DISCONNECTING = "disconnecting"
    ERROR = "error"


class _ScanTabContainer(QWidget):
    """Container that hosts the active scan generator's config widget.

    The content is replaced automatically whenever the owning
    :class:`TracePlugin` emits :attr:`~TracePlugin.scan_generator_changed`.
    """

    def __init__(self, plugin: TracePlugin, parent: QWidget | None = None) -> None:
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
            self._content.setParent(None)
            self._content.close()
            self._content.hide()
            self._content.deleteLater()
            self._content = None
        self._content = self._plugin.scan_generator.config_widget(parent=self)
        self.layout().addWidget(self._content)
        self._content.show()


class _ScanPage(QWidget):
    """Combined scan configuration page.

    Displays the instance-name editor, an optional scan-generator type
    selector, a horizontal rule, and the active generator's configuration
    widget — all on a single page.  The generator widget auto-refreshes when
    the active generator changes; the type combo box stays in sync with the
    current generator class.
    """

    def __init__(self, plugin: TracePlugin, parent: QWidget | None = None) -> None:
        """Initialise the scan page and bind it to *plugin*."""
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self._build_header(plugin))
        layout.addWidget(self._build_separator())
        layout.addWidget(self._build_output_options(plugin))
        layout.addWidget(_ScanTabContainer(plugin, parent=self))

    def _build_header(self, plugin: TracePlugin) -> QWidget:
        """Build the plugin identity and scan-generator controls."""
        header = QWidget(self)
        form = QFormLayout(header)
        _populate_plugin_identity_form(plugin, form, header)

        generator_selector = self._build_generator_selector(plugin, header)
        if generator_selector is not None:
            form.addRow("Generator type:", generator_selector)
        return header

    @staticmethod
    def _build_generator_selector(
        plugin: TracePlugin,
        parent: QWidget,
    ) -> QComboBox | None:
        """Return a selector when the plugin offers multiple scan generators."""
        if len(plugin._scan_generator_classes) <= 1:
            return None

        combo = QComboBox(parent)
        for generator_class in plugin._scan_generator_classes:
            combo.addItem(generator_class.display_name(), generator_class)
        current_index = combo.findData(type(plugin.scan_generator))
        if current_index >= 0:
            combo.setCurrentIndex(current_index)

        def apply_selected_generator(index: int) -> None:
            generator_class = combo.itemData(index)
            if generator_class is not None and not isinstance(
                plugin.scan_generator,
                generator_class,
            ):
                plugin.set_scan_generator_class(generator_class)

        def refresh_selector() -> None:
            index = combo.findData(type(plugin.scan_generator))
            if index < 0 or combo.currentIndex() == index:
                return
            combo.blockSignals(True)
            combo.setCurrentIndex(index)
            combo.blockSignals(False)

        combo.currentIndexChanged.connect(apply_selected_generator)
        plugin.scan_generator_changed.connect(refresh_selector)
        return combo

    @staticmethod
    def _build_separator() -> QFrame:
        """Return the separator between scan identity and output controls."""
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        return separator

    def _build_output_options(self, plugin: TracePlugin) -> QWidget:
        """Build the common trace-output options."""
        output_widget = QWidget(self)
        output_widget.setObjectName("trace_statistics_options")
        output_form = QFormLayout(output_widget)
        stats_check = QCheckBox(plugin._channel_statistics_label)
        stats_check.setChecked(plugin._report_channel_statistics)
        stats_check.toggled.connect(plugin._set_report_channel_statistics)
        output_form.addRow(stats_check)
        transpose_check = QCheckBox("Transpose X and primary Y channels")
        transpose_check.setChecked(plugin._transpose)
        transpose_check.toggled.connect(plugin._set_transpose)
        output_form.addRow(transpose_check)
        return output_widget


class TracePlugin(QObject, BasePlugin, metaclass=_ABCQObjectMeta):
    """Abstract base class for plugins that collect (x, y) data traces.

    A :class:`TracePlugin` acquires one or more complete shared-x datasets
    from instruments.  Subclasses must implement :attr:`name` (inherited from
    :class:`~stoner_measurement.plugins.base_plugin.BasePlugin`) and
    :meth:`_measure`.

    The class provides:

    * **Lifecycle API** — :meth:`connect`, :meth:`configure`, :meth:`measure`,
      and :meth:`disconnect` form the standard sequence-engine interface.
      :meth:`measure` owns acquisition status, result storage, and statistics;
      subclasses only implement the protected :meth:`_measure` hook.
    * **Status reporting** — :attr:`status` (a :class:`TraceStatus` value) and
      :attr:`status_changed` signal communicate the current lifecycle phase.
    * **Complete-trace acquisition** — :meth:`measure` returns a mapping of
      trace names to complete :class:`TraceData` tables.
    * **Scan generator** — :attr:`scan_generator` holds the active
      :class:`~stoner_measurement.scan.BaseScanGenerator` instance.  The
      default class used is given by :attr:`_scan_generator_class` and can be
      changed at runtime via :meth:`set_scan_generator_class`.
    * **Trace details** — :attr:`trace_names`, :attr:`x_label`,
      :attr:`y_label`, :attr:`x_units`, and :attr:`y_units` describe the
      datasets available before acquisition.

    Attributes:
        _scan_generator_class (type[BaseScanGenerator]):
            Default scan generator class instantiated in :meth:`__init__`.
            Override at class level in a subclass to change the default for
            that plugin type.
        _scan_generator_classes (list[type[BaseScanGenerator]]):
            Ordered list of scan generator classes offered to the user in the
            *Scan Type* configuration tab.  The tab is only shown when this
            list contains more than one entry.  Override at class level to
            restrict or extend the available choices.
        scan_generator (BaseScanGenerator):
            Active scan generator instance.  Replaced (and
            :attr:`scan_generator_changed` emitted) when
            :meth:`set_scan_generator_class` is called.
        data (dict[str, TraceData]):
            Most recently acquired trace data, populated by :meth:`measure`.
            Maps each trace name to one complete :class:`TraceData` table.
            Empty until the first successful call to :meth:`measure`.
        status_changed (pyqtSignal[object]):
            Emitted with the new :class:`TraceStatus` value whenever
            :attr:`status` changes.
        scan_generator_changed (pyqtSignal):
            Emitted after :attr:`scan_generator` is replaced with a new
            instance.  The first configuration tab and the *Scan Type*
            selector both connect to this signal to update their content.

    Keyword Parameters:
        parent (QObject | None):
            Optional Qt parent object.

    Examples:
        >>> from qtpy.QtWidgets import QApplication
        >>> _ = QApplication.instance() or QApplication([])
        >>> from stoner_measurement.plugins.trace import DummyPlugin
        >>> plugin = DummyPlugin()
        >>> plugin.plugin_type
        'trace'
        >>> plugin.x_label
        'x'
        >>> plugin.y_label
        'y'
        >>> plugin.trace_names == [plugin.name]
        True
        >>> plugin.status is TraceStatus.IDLE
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
    _channel_statistics_label: ClassVar[str] = (
        "Report channel average and standard deviation outputs"
    )

    scan_generator_changed = pyqtSignal()
    instance_name_changed = pyqtSignal(str, str)
    comment_changed = pyqtSignal(str, str)
    status_changed = pyqtSignal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        """Initialise the Qt object hierarchy and create the built-in scan generator."""
        super().__init__(parent)
        self.scan_generator: BaseScanGenerator = self._scan_generator_class(parent=self)
        self._status: TraceStatus = TraceStatus.IDLE
        self.data: dict[str, TraceData] = {}
        self._report_channel_statistics: bool = False
        self._transpose: bool = False
        self.channel_statistics: dict[str, dict[str, float]] = {}
        self._cached_config_tabs: list | None = None

    def _on_instance_name_changed(self, old_name: str, new_name: str) -> None:
        """Emit :attr:`instance_name_changed` when the instance name changes."""
        self.instance_name_changed.emit(old_name, new_name)

    def _on_comment_changed(self, old_comment: str, new_comment: str) -> None:
        """Emit :attr:`comment_changed` when the comment changes."""
        self.comment_changed.emit(old_comment, new_comment)

    # ------------------------------------------------------------------
    # Scan generator management
    # ------------------------------------------------------------------

    def set_scan_generator_class(self, cls: type[BaseScanGenerator]) -> None:
        """Replace the active scan generator with a new instance of *cls*.

        If the current generator is already an instance of *cls* this method
        does nothing.  Otherwise a new instance is created (with this plugin
        as Qt parent), assigned to :attr:`scan_generator`, and
        :attr:`scan_generator_changed` is emitted so that connected widgets
        can refresh their content.

        Args:
            cls (type[BaseScanGenerator]):
                The scan generator class to instantiate.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> from stoner_measurement.scan import FunctionScanGenerator
            >>> plugin = DummyPlugin()
            >>> plugin.set_scan_generator_class(FunctionScanGenerator)
            >>> isinstance(plugin.scan_generator, FunctionScanGenerator)
            True
        """
        if isinstance(self.scan_generator, cls):
            return
        self.scan_generator = cls(parent=self)
        self.scan_generator_changed.emit()

    # ------------------------------------------------------------------
    # Plugin type tag
    # ------------------------------------------------------------------

    @property
    def plugin_type(self) -> str:
        """Short tag identifying this plugin as a trace collector.

        Returns:
            (str):
                Always ``"trace"``.
        """
        return "trace"

    # ------------------------------------------------------------------
    # JSON serialisation
    # ------------------------------------------------------------------

    def to_json(self) -> dict:
        """Serialise this plugin's configuration, including the scan generator.

        Extends the base :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.to_json`
        dict with a ``"scan_generator"`` key containing the serialised
        :attr:`scan_generator` state.

        Returns:
            (dict):
                A JSON-serialisable dictionary with at least the keys produced
                by :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.to_json`
                plus ``"scan_generator"``.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> d = plugin.to_json()
            >>> d["type"]
            'trace'
            >>> "scan_generator" in d
            True
            >>> d["scan_generator"]["type"]
            'SteppedScanGenerator'
        """
        data = super().to_json()
        data["scan_generator"] = self.scan_generator.to_json()
        data["report_channel_statistics"] = self._report_channel_statistics
        data["transpose"] = self._transpose
        return data

    def _restore_from_json(self, data: dict) -> None:
        """Restore the scan generator from *data*.

        Called by :meth:`~stoner_measurement.plugins.base_plugin.BasePlugin.from_json`
        after construction.  Reconstructs the :attr:`scan_generator` and emits
        :attr:`scan_generator_changed` so that any already-connected widgets
        can update their content.

        Args:
            data (dict):
                Serialised plugin dict as produced by :meth:`to_json`.
        """
        if "scan_generator" in data:
            gen = BaseScanGenerator.from_json(data["scan_generator"], parent=self)
            self.scan_generator = gen
            self.scan_generator_changed.emit()
        if "report_channel_statistics" in data:
            self._report_channel_statistics = bool(data["report_channel_statistics"])
        if "transpose" in data:
            self._transpose = bool(data["transpose"])

    @property
    def status(self) -> TraceStatus:
        """Current operational status of this plugin.

        Returns:
            (TraceStatus):
                The current :class:`TraceStatus` value.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> plugin.status is TraceStatus.IDLE
            True
        """
        return self._status

    def _set_status(self, status: TraceStatus) -> None:
        """Update :attr:`status` and emit :attr:`status_changed` if the value changed."""
        if self._status != status:
            self._status = status
            self.status_changed.emit(status)

    # ------------------------------------------------------------------
    # Lifecycle API
    # ------------------------------------------------------------------

    @lifecycle_noop
    def connect(self) -> None:
        """Open instrument connections and verify the instrument identity.

        Called once at the start of a measurement sequence to reserve hardware
        resources.  Subclasses should override this method to open serial,
        USB, GPIB, or Ethernet connections and to confirm that the connected
        instrument is the expected type.

        The default implementation is a no-op and leaves the status unchanged
        (``IDLE``).  Override and call ``self._set_status(TraceStatus.IDLE)``
        after a successful connection to signal readiness.

        Raises:
            RuntimeError:
                If the instrument cannot be reached or is not the expected
                type.  Subclasses should raise (or emit :attr:`status_changed`
                with :attr:`TraceStatus.ERROR`) on failure.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> plugin.connect()   # no-op for the dummy plugin
            >>> plugin.status is TraceStatus.IDLE
            True
        """

    @lifecycle_noop
    def configure(self) -> None:
        """Apply plugin settings to the instrument.

        Called after :meth:`connect` and before :meth:`measure` to push
        configuration (range, integration time, averaging, etc.) to the
        hardware.  May also be called mid-sequence to reconfigure without
        reconnecting.

        The default implementation is a no-op.  Override to send the
        appropriate commands to the instrument.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> plugin.configure()   # reads widget values for the dummy plugin
        """

    def measure(self, parameters: dict[str, Any]) -> dict[str, TraceData]:
        """Acquire and return all trace datasets.

        This is the sole public acquisition entry point.  It owns status
        transitions, stores the result in :attr:`data`, and updates optional
        statistics.  Subclasses implement :meth:`_measure` to perform the
        instrument-specific acquisition.

        The result is also stored as :attr:`data` so that downstream code can
        access it without holding on to the return value.

        Args:
            parameters (dict[str, Any]):
                Step-specific configuration forwarded to :meth:`_measure`.

        Returns:
            (dict[str, TraceData]):
                Mapping of trace name to a complete :class:`TraceData`
                dataset.  The same dict is stored as :attr:`data`.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> from stoner_measurement.scan import SteppedScanGenerator
            >>> plugin = DummyPlugin()
            >>> plugin.scan_generator = SteppedScanGenerator(
            ...     start=0.0, stages=[(0.4, 0.1, True)], parent=plugin
            ... )
            >>> result = plugin.measure({})
            >>> list(result.keys())
            ['Dummy']
            >>> import numpy as np
            >>> isinstance(result['Dummy'].x, np.ndarray)
            True
            >>> len(result['Dummy'].x)
            5
            >>> result['Dummy'].names['x']
            'I'
            >>> result['Dummy'].units['y']
            'V'
            >>> plugin.status is TraceStatus.DATA_AVAILABLE
            True
            >>> plugin.data is result
            True
        """
        self._set_status(TraceStatus.MEASURING)
        try:
            data = self._measure(parameters)
        except Exception:
            self.data = {}
            self.channel_statistics = {}
            self._set_status(TraceStatus.ERROR)
            raise
        self.data = self._transpose_trace_roles(data) if self._transpose else data
        self._update_channel_statistics()
        self._set_status(TraceStatus.DATA_AVAILABLE)
        return self.data

    @staticmethod
    def _transpose_trace_roles(data: dict[str, TraceData]) -> dict[str, TraceData]:
        """Swap the X and first Y role in every measured trace."""
        for trace_data in data.values():
            x_columns = trace_data.get_columns_by_role(COLUMN_ROLE_X)
            y_columns = trace_data.get_columns_by_role(COLUMN_ROLE_Y)
            if x_columns and y_columns:
                trace_data.column_roles[x_columns[0]] = COLUMN_ROLE_Y
                trace_data.column_roles[y_columns[0]] = COLUMN_ROLE_X
                trace_data.set_expected_schema(trace_data)
        return data

    def _configured_trace_outputs(self, data: dict[str, TraceData]) -> dict[str, TraceData]:
        """Apply configured transpose and qualify local trace names for publication.

        Args:
            data (dict[str, TraceData]): Empty schemas keyed by local trace name.

        Returns:
            (dict[str, TraceData]): Schemas keyed identically to reported traces.
        """
        if self._transpose:
            data = self._transpose_trace_roles(data)
        return {f"{self.instance_name}:{name}": trace for name, trace in data.items()}

    def disconnect(self) -> None:
        """Release all reserved instrument resources.

        Called at the end of a measurement sequence (or after an error) to
        cleanly close connections and free hardware resources.  The default
        implementation is a no-op and resets :attr:`status` to
        :attr:`TraceStatus.IDLE`.  Override to close serial/USB/GPIB/Ethernet
        connections.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> plugin.disconnect()
            >>> plugin.status is TraceStatus.IDLE
            True
        """
        self._set_status(TraceStatus.IDLE)

    # ------------------------------------------------------------------
    # Trace details
    # ------------------------------------------------------------------

    @property
    def x_units(self) -> str:
        """Physical units for the x (independent) axis.

        The default implementation returns an empty string (dimensionless).
        Override to specify units such as ``"V"``, ``"Hz"``, or ``"s"``.

        Returns:
            (str):
                Unit string; empty string if dimensionless.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> DummyPlugin().x_units
            ''
        """
        return ""

    @property
    def y_units(self) -> str:
        """Physical units for the y (dependent) axis.

        The default implementation returns an empty string (dimensionless).
        Override to specify units such as ``"A"``, ``"Ω"``, or ``"dB"``.

        Returns:
            (str):
                Unit string; empty string if dimensionless.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> DummyPlugin().y_units
            ''
        """
        return ""

    # ------------------------------------------------------------------
    # Configuration tabs
    # ------------------------------------------------------------------

    def config_tabs(self, parent: QWidget | None = None) -> list[tuple[str, QWidget]]:
        """Return a fixed set of configuration tabs for this plugin.

        Returns a *Scan* tab (instance name, comment, optional generator
        selector, and the generator's own config widget), a *Settings* tab populated by
        :meth:`_plugin_config_tabs`, and an optional *About* tab whose HTML
        content is provided by :meth:`_about_html`.

        Tab widgets are created once and cached on the plugin instance so that
        user-edited state is preserved when tabs are hidden and re-shown (e.g.
        when the user selects a different sequence step and then re-selects this
        one).

        Keyword Parameters:
            parent (QWidget | None):
                Ignored after the first call; widgets are cached without a
                parent and are re-parented automatically by
                :class:`~PyQt6.QtWidgets.QTabWidget` when added.

        Returns:
            (list[tuple[str, QWidget]]):
                List of ``(tab_title, widget)`` pairs; the *Scan* tab is
                always first.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> tabs = plugin.config_tabs()
            >>> tabs[0][0]
            'Scan'
            >>> tabs[1][0]
            'Settings'
        """
        if self._cached_config_tabs is not None:
            return self._cached_config_tabs

        tabs: list[tuple[str, QWidget]] = [
            ("Scan", _ScanPage(self)),
        ]

        settings_widget: QWidget = self._plugin_config_tabs() or QWidget()
        tabs.append(("Settings", settings_widget))

        about_tab = self._make_about_tab()
        if about_tab is not None:
            tabs.append(about_tab)

        self._cached_config_tabs = tabs
        return self._cached_config_tabs

    def _plugin_config_tabs(self) -> QWidget | None:
        """Return the settings widget for the *Settings* tab, or ``None`` for a blank tab.

        The default implementation returns ``None``, which causes
        :meth:`config_tabs` to display an empty :class:`~PyQt6.QtWidgets.QWidget`
        as the *Settings* tab.

        Override this method in a subclass to return a configured
        :class:`~PyQt6.QtWidgets.QWidget` for the *Settings* tab.  Do
        **not** override :meth:`config_tabs` directly; that would bypass the
        scan-related tab structure managed by this class.

        Returns:
            (QWidget | None):
                The settings widget, or ``None`` for a blank tab.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> plugin._plugin_config_tabs() is None
            True
        """
        return None

    # ------------------------------------------------------------------
    # Abstract acquisition interface
    # ------------------------------------------------------------------

    @abstractmethod
    def _measure(self, parameters: dict[str, Any]) -> dict[str, TraceData]:
        """Perform one acquisition and return complete trace datasets.

        Implementations should acquire each instrument only once and should
        not update :attr:`status`, :attr:`data`, or channel statistics; those
        lifecycle responsibilities belong to :meth:`measure`.
        """

    @property
    @output_view
    def trace_names(self) -> list[str]:
        """Return the compatibility view of unified output declarations."""
        return project_outputs(self, "trace_names")

    @property
    def x_label(self) -> str:
        """Axis label for the independent variable.

        Returns:
            (str):
                Human-readable label string; default ``"x"``.
        """
        return "x"

    @property
    def y_label(self) -> str:
        """Axis label for the dependent variable.

        Returns:
            (str):
                Human-readable label string; default ``"y"``.
        """
        return "y"

    def generate_action_code(
        self,
        indent: int,
        sub_steps: list,
        render_sub_step: Any,
    ) -> list[str]:
        """Return action code lines that acquire a trace via :meth:`measure`.

        Args:
            indent (int):
                Number of four-space indentation levels for the emitted lines.
            sub_steps (list):
                Ignored for :class:`TracePlugin` (leaf node in the sequence tree).
            render_sub_step (Any):
                Ignored for :class:`TracePlugin`.

        Returns:
            (list[str]):
                A single line that calls ``measure({})`` and assigns the
                result to the plugin's :attr:`data` attribute.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> lines = plugin.generate_action_code(1, [], lambda s, i: [])
            >>> "    dummy.data = dummy.measure({})" in lines
            True
            >>> any("for" in line for line in lines)
            False
        """
        prefix = "    " * indent
        var_name = self.instance_name
        return [
            f"{prefix}{var_name}.data = {var_name}.measure({{}})",
            "",
        ]

    def declared_outputs(self) -> PluginOutputs:
        """Declare trace results and optional statistics from one definition."""
        return self._declare_trace_outputs([self.name])

    def _declare_trace_outputs(self, names: list[str]) -> PluginOutputs:
        """Declare named traces and their optional primary-channel statistics."""
        outputs = trace_outputs(self, names)
        if self._report_channel_statistics:
            for item in outputs.traces.values():
                name = item.result_key
                unit = self.y_units
                data = self.data.get(name)
                if data is not None:
                    columns = data.get_columns_by_role(COLUMN_ROLE_Y)
                    if columns:
                        unit = data.units[columns[0]]
                self._declare_statistics(outputs, name, unit)
        return outputs

    def _declare_statistics(
        self,
        outputs: PluginOutputs,
        channel: str,
        unit: str,
        *,
        statistics: tuple[str, ...] = ("mean", "std"),
    ) -> None:
        """Add statistic expressions and units together for one configured channel."""
        var = self.instance_name
        for statistic in statistics:
            outputs.values[f"{var}:{channel} {statistic}"] = ScalarOutput(
                f"{var}.get_channel_statistic({channel!r}, {statistic!r})", unit
            )

    def _declare_column_trace_outputs(
        self, name: str, builder: Callable[[], TraceData]
    ) -> PluginOutputs:
        """Declare a table and derive optional statistic units from its schema."""
        outputs = trace_outputs(self, [name])
        key = f"{self.instance_name}:{name}"
        if key in outputs.traces:
            outputs.traces[key] = TraceOutput(
                outputs.traces[key].expression,
                result_key=name,
                schema_factory=lambda: self._configured_output_schema(name, builder),
            )
        if self._report_channel_statistics:
            schema = builder()
            for column in schema.columns:
                if column != "x":
                    self._declare_statistics(outputs, f"{name} {column}", schema.units[column])
        return outputs

    def _configured_output_schema(self, name: str, builder: Callable[[], TraceData]) -> TraceData:
        """Apply configured roles to a freshly built schema."""
        return self._configured_trace_outputs({name: builder()})[f"{self.instance_name}:{name}"]

    def _set_report_channel_statistics(self, enabled: bool) -> None:
        """Enable/disable reporting of per-channel statistics."""
        self._report_channel_statistics = bool(enabled)
        if not self._report_channel_statistics:
            self.channel_statistics = {}
        else:
            self._update_channel_statistics()
        self._refresh_trace_catalog()

    def _set_transpose(self, enabled: bool) -> None:
        """Enable or disable X/primary-Y role transposition."""
        self._transpose = bool(enabled)
        self._refresh_trace_catalog()

    def _refresh_trace_catalog(self) -> None:
        """Refresh configured output metadata after a schema-changing edit."""
        if self.sequence_engine is not None:
            self.sequence_engine.refresh_data_catalogs()

    def _update_channel_statistics(self) -> None:
        """Recalculate per-channel summary statistics from :attr:`data`."""
        if not self._report_channel_statistics:
            self.channel_statistics = {}
            return

        stats: dict[str, dict[str, float]] = {}
        for channel, trace_data in self.data.items():
            y_values = np.asarray(trace_data.y, dtype=float)
            if y_values.size == 0:
                mean_val = float("nan")
                std_val = float("nan")
            else:
                mean_val = float(np.mean(y_values))
                std_val = float(np.std(y_values))
            stats[channel] = {"mean": mean_val, "std": std_val}

            for column in trace_data.df.columns:
                stats[f"{channel} {column}"] = self._column_statistics(trace_data, column)
        self.channel_statistics = stats

    def _column_statistics(self, trace_data: TraceData, column: str) -> dict[str, float]:
        """Calculate the statistics for one acquired trace column.

        Args:
            trace_data (TraceData):
                Most recently acquired trace table.
            column (str):
                Column key in the table.

        Returns:
            (dict[str, float]):
                Mean and standard deviation of the column. Subclasses may
                calculate additional statistics or use derived samples.
        """
        values = np.asarray(trace_data.df[column], dtype=float)
        if np.isnan(values).all():
            return {"mean": float("nan"), "std": float("nan")}
        return {"mean": float(np.nanmean(values)), "std": float(np.nanstd(values))}

    def get_channel_statistic(self, channel: str, statistic: str) -> float:
        """Return a cached per-channel statistic, defaulting to ``nan``.

        Args:
            channel (str):
                Channel name key in :attr:`channel_statistics`.
            statistic (str):
                Statistic key for the channel (for example ``"mean"`` or ``"std"``).

        Returns:
            (float):
                Cached statistic value, or ``nan`` if unavailable.
        """
        return float(self.channel_statistics.get(channel, {}).get(statistic, float("nan")))
