"""Abstract base class for all measurement plugins.

A plugin must:

1. Inherit from :class:`BasePlugin`.
2. Override :attr:`name` to provide a unique string identifier.
3. Optionally override :meth:`config_widget` to supply a configuration
   :class:`~PyQt6.QtWidgets.QWidget` that will appear as a tab in the
   right-hand panel.
4. Optionally override :meth:`config_tabs` to contribute multiple labelled
   tabs to the configuration panel.
5. Optionally override :meth:`monitor_widget` to contribute a live-status
   widget to the left dock panel.

Concrete plugin behaviour is added by subclassing one of the six specialised
sub-types: :class:`~stoner_measurement.plugins.trace.base.TracePlugin`,
:class:`~stoner_measurement.plugins.state_control.base.StateControlPlugin`,
:class:`~stoner_measurement.plugins.monitor.base.MonitorPlugin`,
:class:`~stoner_measurement.plugins.transform.base.TransformPlugin`,
:class:`~stoner_measurement.plugins.sequence.base.SequencePlugin`, or
:class:`~stoner_measurement.plugins.command.base.CommandPlugin`.
"""

from __future__ import annotations

import builtins
import html as _html_mod
import inspect
import keyword
import logging
import re
from abc import ABC, ABCMeta, abstractmethod
from collections.abc import Callable
from functools import wraps
from typing import TYPE_CHECKING, Any

import asteval
from qtpy.QtCore import QObject
from qtpy.QtWidgets import QFormLayout, QLineEdit, QTextBrowser, QWidget

from stoner_measurement.core.externalised_controllers import import_with_extension_hint
from stoner_measurement.core.plugin_outputs import (
    PluginOutputs,
    legacy_output_hook,
    output_view,
    project_outputs,
)
from stoner_measurement.plugins.plugin_config import load_plugin_config
from stoner_measurement.ui.theme import validation_error_lineedit_stylesheet
from stoner_measurement.ui.widgets.wrapping_label import WrappingLabel

if TYPE_CHECKING:
    from stoner_measurement.core.sequence_engine import SequenceEngine
    from stoner_measurement.core.trace_data import TraceData


_STRING_EXPR_RE = re.compile(r'^(?P<leading>\s*)(?P<prefix>[fFrRbBuU]*)(?P<quote>["\'])')

# Names owned by the sequence runtime or by the on-disk metadata schema. These
# must not be replaced by plugin instances even though they are valid Python
# identifiers and are not necessarily Python keywords or builtins.
_APPLICATION_RESERVED_INSTANCE_NAMES = frozenset(
    {
        "__builtins__",
        "__doc__",
        "__loader__",
        "__name__",
        "__package__",
        "__spec__",
        "_traces",
        "_trace_schemas",
        "_values",
        "log",
        "np",
        "numpy",
        "outputs",
        "display_plugin",
        "sequence",
        "wait_for_plot_ready",
        "select_display_plugin",
    }
)
RESERVED_INSTANCE_NAMES = (
    frozenset(keyword.kwlist) | frozenset(dir(builtins)) | _APPLICATION_RESERVED_INSTANCE_NAMES
)


class ReservedInstanceNameError(ValueError):
    """Raised when an instance name is reserved by Python or the application."""

    def __init__(self, instance_name: str) -> None:
        self.instance_name = instance_name
        super().__init__(
            f"instance_name {instance_name!r} is reserved by Python or the application"
        )


def instance_name_validation_error(value: object) -> str | None:
    """Return an explanation when *value* cannot be used as an instance name."""
    if not isinstance(value, str) or not value or not value.isidentifier():
        return f"instance_name must be a valid Python identifier, got {value!r}"
    if value in RESERVED_INSTANCE_NAMES:
        return f"instance_name {value!r} is reserved by Python or the application"
    return None


def is_reserved_instance_name(value: str) -> bool:
    """Return whether *value* is reserved by Python or the application."""
    return value in RESERVED_INSTANCE_NAMES


def _replace_editor_sync(
    plugin: BasePlugin,
    signal_name: str,
    callback_name: str,
    callback: Callable[..., None],
) -> None:
    """Replace the stored callback that keeps one plugin editor in sync."""
    signal = getattr(plugin, signal_name, None)
    if signal is None:
        return

    previous_callback = getattr(plugin, callback_name, None)
    if previous_callback is not None:
        try:
            signal.disconnect(previous_callback)
        except (TypeError, RuntimeError):
            pass

    signal.connect(callback)
    setattr(plugin, callback_name, callback)


def _bind_instance_name_editor(plugin: BasePlugin, editor: QLineEdit) -> None:
    """Bind *editor* to the validated instance name of *plugin*."""

    def apply_editor_value() -> None:
        new_name = editor.text().strip()
        error = instance_name_validation_error(new_name)
        if error is None:
            editor.setStyleSheet("")
            plugin.instance_name = new_name
            return

        editor.setStyleSheet(validation_error_lineedit_stylesheet())
        editor.setToolTip(error)
        editor.setText(plugin.instance_name)

    def refresh_editor(_old: str, _new: str) -> None:  # noqa: ARG001
        # A collision can cause a nested signal that restores the old name, so
        # always read the authoritative property instead of trusting ``_new``.
        try:
            editor.setText(plugin.instance_name)
            editor.setStyleSheet("")
        except RuntimeError:
            signal = getattr(plugin, "instance_name_changed", None)
            if signal is not None:
                try:
                    signal.disconnect(refresh_editor)
                except (TypeError, RuntimeError):
                    pass

    editor.editingFinished.connect(apply_editor_value)
    _replace_editor_sync(
        plugin,
        "instance_name_changed",
        "_name_edit_sync",
        refresh_editor,
    )


def _bind_comment_editor(plugin: BasePlugin, editor: QLineEdit) -> None:
    """Bind *editor* to the stripped comment of *plugin*."""

    def apply_editor_value() -> None:
        plugin.comment = editor.text().strip()
        editor.setText(plugin.comment)

    def refresh_editor(_old: str, _new: str) -> None:  # noqa: ARG001
        try:
            editor.setText(plugin.comment)
        except RuntimeError:
            signal = getattr(plugin, "comment_changed", None)
            if signal is not None:
                try:
                    signal.disconnect(refresh_editor)
                except (TypeError, RuntimeError):
                    pass

    editor.editingFinished.connect(apply_editor_value)
    _replace_editor_sync(
        plugin,
        "comment_changed",
        "_comment_edit_sync",
        refresh_editor,
    )


def _populate_plugin_identity_form(
    plugin: BasePlugin,
    form: QFormLayout,
    parent: QWidget,
) -> None:
    """Add the standard instance-name and comment editors to *form*."""
    name_editor = QLineEdit(plugin.instance_name, parent)
    name_editor.setToolTip("Python variable name used to access this plugin in the sequence engine")
    _bind_instance_name_editor(plugin, name_editor)

    comment_editor = QLineEdit(plugin.comment, parent)
    comment_editor.setToolTip("Optional short note shown in the sequence list")
    _bind_comment_editor(plugin, comment_editor)

    form.addRow("Instance name:", name_editor)
    form.addRow("Comment:", comment_editor)


def _runtime_string_expr(expression: str) -> str:
    """Promote a templated string literal to an f-string for runtime evaluation.

    Plain and raw string literals containing replacement fields are promoted
    immediately before evaluation. Existing f-strings, non-string expressions,
    and incompatible byte/Unicode-prefixed literals are returned unchanged.
    """
    if "{" not in expression:
        return expression

    match = _STRING_EXPR_RE.match(expression)
    if match is None:
        return expression

    prefix = match.group("prefix")
    if "f" in prefix.lower() or prefix.lower() not in {"", "r"}:
        return expression

    prefix_start = match.start("prefix")
    return f"{expression[:prefix_start]}f{expression[prefix_start:]}"


# ---------------------------------------------------------------------------
# Docstring-to-HTML helper
# ---------------------------------------------------------------------------

#: Section names (lower-cased) that are omitted from the About-tab HTML because
#: they are developer-facing rather than user-facing.
_DEVELOPER_SECTIONS: frozenset[str] = frozenset(
    {
        "args",
        "arguments",
        "keyword parameters",
        "keyword args",
        "parameters",
        "returns",
        "return",
        "raises",
        "raise",
        "examples",
        "example",
    }
)

#: All recognised Google-style section names (both developer and user-facing).
#: Only lines matching one of these names are treated as section headers, which
#: avoids false positives such as "The class provides:".
_ALL_KNOWN_SECTIONS: frozenset[str] = _DEVELOPER_SECTIONS | frozenset(
    {
        "attributes",
        "notes",
        "note",
        "todo",
        "see also",
        "yields",
        "yield",
        "warning",
        "warnings",
    }
)

#: Compiled regex for RST cross-reference roles such as ``:meth:`foo```.
_RST_ROLE_RE = re.compile(r":[a-z]+:`([^`]*)`")

#: Compiled regex that matches all RST inline markup tokens in one pass.
_INLINE_RE = re.compile(
    r"(?P<dbl>``(?P<dbl_text>[^`]*)``)"
    r"|(?P<bold>\*\*(?P<bold_text>[^*]+)\*\*)"
    r"|(?P<italic>\*(?P<italic_text>[^*]+)\*)"
    r"|(?P<sgl>`(?P<sgl_text>[^`]+)`)"
)


def _rst_role_to_short(match: re.Match) -> str:
    """Return the short display name for an RST cross-reference role match."""
    ref = match.group(1).lstrip("~")
    return ref.split(".")[-1]


def _inline_format(raw: str) -> str:
    """Convert RST inline markup in *raw* to HTML, escaping plain text.

    Handles:

    * RST cross-reference roles (``:meth:`...```, ``:class:`...```, etc.)
    * Double-backtick literals (````code```` → ``<code>code</code>``)
    * ``**bold**`` → ``<b>bold</b>``
    * ``*italic*`` → ``<em>italic</em>``
    * Single-backtick code (`` `code` ``) → ``<code>code</code>``
    """
    # Strip RST roles first (replacing with their short display name), working
    # on the raw string so that subsequent markup is still intact.
    raw = _RST_ROLE_RE.sub(_rst_role_to_short, raw)

    parts: list[str] = []
    last_end = 0
    for m in _INLINE_RE.finditer(raw):
        parts.append(_html_mod.escape(raw[last_end : m.start()]))
        if m.group("dbl") is not None:
            parts.append(f"<code>{_html_mod.escape(m.group('dbl_text'))}</code>")
        elif m.group("bold") is not None:
            parts.append(f"<b>{_html_mod.escape(m.group('bold_text'))}</b>")
        elif m.group("italic") is not None:
            parts.append(f"<em>{_html_mod.escape(m.group('italic_text'))}</em>")
        elif m.group("sgl") is not None:
            parts.append(f"<code>{_html_mod.escape(m.group('sgl_text'))}</code>")
        last_end = m.end()
    parts.append(_html_mod.escape(raw[last_end:]))
    return "".join(parts)


#: Pattern matching a Google-style section header: a capitalised word or phrase
#: followed immediately by a colon and optional trailing whitespace.
_SECTION_HEADER_RE = re.compile(r"^([A-Z][A-Za-z ]+):\s*$")


def _render_section_items(lines: list[str]) -> str:
    """Render indented Google-style section items as an HTML definition list.

    Each item starts with a line indented by four spaces whose content ends
    with a colon (the *term*).  Subsequent lines indented by eight or more
    spaces form the *definition*.
    """
    items: list[tuple[str, list[str]]] = []
    for line in lines:
        if not line.strip():
            continue
        stripped4 = line[4:] if line.startswith("    ") else line
        if stripped4 and not stripped4.startswith(" "):
            # New item header — strip trailing colon if present
            term = stripped4.rstrip(":").rstrip()
            items.append((term, []))
        elif items:
            items[-1][1].append(stripped4.lstrip())
    if not items:
        return ""
    parts = ["<dl>"]
    for term, desc_lines in items:
        desc = " ".join(desc_lines).strip()
        parts.append(f"  <dt><code>{_html_mod.escape(term)}</code></dt>")
        if desc:
            parts.append(f"  <dd>{_inline_format(desc)}</dd>")
    parts.append("</dl>")
    return "\n".join(parts)


def _render_code_block_html(lines: list[str], strip_indent: int = 4) -> str:
    """Render *lines* as an HTML ``<pre><code>`` block, stripping *strip_indent* spaces."""
    stripped = [
        line[strip_indent:] if line.startswith(" " * strip_indent) else line for line in lines
    ]
    return f"<pre><code>{_html_mod.escape(chr(10).join(stripped).strip())}</code></pre>"


def _render_bullet_block_html(lines: list[str]) -> str:
    """Render *lines* containing bullet-list items as an HTML ``<ul>`` block."""
    items_text: list[str] = []
    for line in lines:
        bullet_m = re.match(r"^\s*[*\-]\s+(.*)", line)
        if bullet_m:
            items_text.append(bullet_m.group(1).strip())
        elif items_text:
            items_text[-1] += " " + line.strip()
    li_tags = "".join(f"<li>{_inline_format(item)}</li>" for item in items_text if item)
    return f"<ul>{li_tags}</ul>"


def _render_content_block(lines: list[str], next_is_code: bool) -> tuple[str, bool]:
    """Render one non-section paragraph block to HTML.

    Args:
        lines (list[str]):
            The non-empty lines of the block.
        next_is_code (bool):
            Whether the previous block ended with ``::`` signalling a code block.

    Returns:
        (tuple[str, bool]):
            ``(html_fragment, new_next_is_code)`` where *html_fragment* is the
            rendered HTML string and *new_next_is_code* indicates whether the
            *following* block should be treated as a code block.
    """
    if next_is_code:
        return _render_code_block_html(lines, strip_indent=4), False
    if all(line.startswith("    ") or not line.strip() for line in lines):
        return _render_code_block_html(lines, strip_indent=4), False
    if any(re.match(r"^\s*[*\-]\s", line) for line in lines):
        return _render_bullet_block_html(lines), False
    full_text = " ".join(line.strip() for line in lines if line.strip())
    if full_text.endswith("::"):
        prose = full_text[:-2].rstrip()
        return (f"<p>{_inline_format(prose)}:</p>" if prose else ""), True
    return f"<p>{_inline_format(full_text)}</p>", False


def _docstring_to_html(plugin_name: str, doc: str) -> str:
    """Convert a cleaned Google-style class docstring to HTML for the *About* tab.

    Paragraphs are separated by blank lines.  Section headers matching
    ``Word(s):`` control rendering:

    * Developer-only sections (``Args``, ``Returns``, ``Raises``,
      ``Examples``, ``Keyword Parameters``) are omitted entirely.
    * ``Attributes`` and ``Notes`` sections are rendered with an ``<h4>``
      heading followed by a definition list or paragraph.

    RST inline markup (roles, backticks, bold, italic) is converted to the
    equivalent HTML.  Code blocks introduced by ``::`` at the end of a
    paragraph are rendered inside ``<pre><code>``.
    """
    # Split into raw paragraph blocks (separated by one or more blank lines).
    blocks = re.split(r"\n{2,}", doc.strip())

    html_parts: list[str] = [f"<h3>{_html_mod.escape(plugin_name)}</h3>"]
    skip_section = False
    next_is_code = False

    for block in blocks:
        block = block.rstrip()
        if not block.strip():
            continue

        lines = block.split("\n")
        first_line = lines[0].rstrip()

        # ---- Section header detection ----------------------------------------
        section_m = _SECTION_HEADER_RE.match(first_line)
        if section_m and section_m.group(1).lower() in _ALL_KNOWN_SECTIONS:
            next_is_code = False
            section_key = section_m.group(1).lower()
            skip_section = section_key in _DEVELOPER_SECTIONS
            if not skip_section:
                html_parts.append(f"<h4>{_html_mod.escape(section_m.group(1))}</h4>")
                if len(lines) > 1:
                    rendered = _render_section_items(lines[1:])
                    if rendered:
                        html_parts.append(rendered)
            continue

        if skip_section:
            continue

        # ---- Delegate content-block rendering to helper ----------------------
        fragment, next_is_code = _render_content_block(lines, next_is_code)
        if fragment:
            html_parts.append(fragment)

    return "\n".join(html_parts)


class _ABCQObjectMeta(type(QObject), ABCMeta):
    """Combined metaclass that resolves the conflict between QObject and ABCMeta."""


def lifecycle_noop(method: Callable) -> Callable:
    """Mark a default lifecycle operation that requires no hardware setup."""
    method._lifecycle_noop = True
    return method


def _tracked_lifecycle(method: Callable, phase: str) -> Callable:
    """Record successful setup and invalidate readiness when setup fails."""

    @wraps(method)
    def tracked(self, *args, **kwargs):
        outermost = not self._lifecycle_depth
        if phase == "connect" and outermost:
            if self._lifecycle_connection_attempted:
                self.disconnect()
            self._lifecycle_connection_attempted = True
        if phase in {"connect", "disconnect"}:
            self._lifecycle_connected = False
        self._lifecycle_configured = False
        self._lifecycle_depth += 1
        try:
            result = method(self, *args, **kwargs)
        except BaseException:
            if phase == "connect":
                self._lifecycle_connected = False
            self._lifecycle_configured = False
            raise
        finally:
            self._lifecycle_depth -= 1
        if phase == "connect":
            self._lifecycle_connected = True
        elif phase == "configure":
            self._lifecycle_configured = True
        elif phase == "disconnect" and outermost:
            self._lifecycle_connection_attempted = False
        return result

    tracked._lifecycle_tracked = True
    return tracked


def _guarded_plugin_action(method: Callable) -> Callable:
    """Check deferred or sequence-managed setup before a public action."""

    @wraps(method)
    def guarded(self, *args, **kwargs):
        if not self._lifecycle_depth and (self.delay_configuration or self._lifecycle_managed):
            self.require_ready()
        return method(self, *args, **kwargs)

    return guarded


class BasePlugin(ABC):
    """Abstract root class shared by all measurement plugins.

    Subclasses must implement :attr:`name`.  Subclasses may optionally
    override :meth:`config_widget`, :meth:`config_tabs`, and
    :meth:`monitor_widget` to provide richer UI integration.

    Implement :meth:`declared_outputs` to publish trace expressions, configured
    schemas and scalar units together. Legacy publication hooks remain supported
    and are compatibility views for migrated plugins.

    Rather than subclassing :class:`BasePlugin` directly, prefer one of the
    six specialised sub-types:

    * :class:`~stoner_measurement.plugins.trace.TracePlugin` — collects (x, y)
      traces from instruments.
    * :class:`~stoner_measurement.plugins.state_control.StateControlPlugin` —
      controls experimental state (field, temperature, etc.).
    * :class:`~stoner_measurement.plugins.monitor.MonitorPlugin` — passively
      records auxiliary quantities.
    * :class:`~stoner_measurement.plugins.transform.TransformPlugin` — performs
      pure-computation transforms on collected data.
    * :class:`~stoner_measurement.plugins.sequence.base.SequencePlugin` —
      acts as a branch node in the sequence tree, containing nested sub-steps.
    * :class:`~stoner_measurement.plugins.command.CommandPlugin` — executes a
      single action in the sequence without instrument lifecycle steps.

    Attributes:
        plugin_type (str):
            Short tag identifying the sub-type.  Overridden by each
            specialised base class.
        has_lifecycle (bool):
            ``True`` for plugins that participate in the connect/configure/
            disconnect lifecycle emitted by the sequence engine.  Returns
            ``False`` for :class:`~stoner_measurement.plugins.command.CommandPlugin`
            subclasses, which only contribute an action call.
        instance_name (str):
            Per-instance variable name used in the sequence engine namespace.
            Defaults to a sanitised form of :attr:`name` (lowercase, spaces
            and hyphens replaced with underscores).  Must be a valid Python
            identifier.  Setting this attribute emits
            ``instance_name_changed(old_name, new_name)`` in QObject
            sub-types.
        sequence_engine (SequenceEngine | None):
            Reference to the :class:`~stoner_measurement.core.sequence_engine.SequenceEngine`
            that owns this plugin, or ``None`` if the plugin is not currently
            loaded into an engine.  Set automatically by
            :meth:`~stoner_measurement.core.sequence_engine.SequenceEngine.add_plugin`
            and cleared by
            :meth:`~stoner_measurement.core.sequence_engine.SequenceEngine.remove_plugin`.
            Plugin lifecycle methods (``connect``, ``configure``, ``measure``,
            etc.) can read values set by other parts of the measurement sequence
            via :attr:`engine_namespace`.
        comment (str):
            Optional short note shown in the sequence list after the plugin
            label when non-empty.
    """

    #: Reference to the owning SequenceEngine; set by add_plugin / remove_plugin.
    sequence_engine: SequenceEngine | None = None
    #: Sync callback connecting instance_name_changed to the config widget name field.
    _name_edit_sync: Callable | None = None
    #: When ``True`` this plugin is disabled and will not contribute generated code.
    disabled: bool = False
    #: Derived by the sequence's Reconfigure selections; no direct UI control.
    delay_configuration: bool = False
    _lifecycle_connected: bool = False
    _lifecycle_configured: bool = False
    _lifecycle_managed: bool = False
    _lifecycle_depth: int = 0
    _lifecycle_connection_attempted: bool = False

    def __init_subclass__(cls, **kwargs) -> None:
        """Preserve lifecycle and legacy-output contracts on subclasses."""
        super().__init_subclass__(**kwargs)
        for name in ("reported_traces", "reported_values", "reported_value_units", "configured_trace_data"):
            method = cls.__dict__.get(name)
            if callable(method) and not getattr(method, "_output_view", False):
                setattr(cls, name, legacy_output_hook(method, cls))
        for phase in ("connect", "configure", "disconnect"):
            method = getattr(cls, phase, None)
            if (
                callable(method)
                and not getattr(method, "_lifecycle_noop", False)
                and not getattr(method, "_lifecycle_tracked", False)
            ):
                setattr(cls, phase, _tracked_lifecycle(method, phase))
        for action in ("execute", "measure", "execute_sequence", "scan_points", "read"):
            method = cls.__dict__.get(action)
            if callable(method):
                setattr(cls, action, _guarded_plugin_action(method))

    @lifecycle_noop
    def connect(self) -> None:
        """Open owned resources; repeated calls must first release existing ones.

        The shared lifecycle wrapper calls ``disconnect()`` before retrying a
        previous connection attempt, including a partially failed attempt.
        Resource-owning plugins must implement idempotent ``disconnect()`` that
        also closes partially opened resources and clears their references.
        The default is a no-op for plugins without hardware resources.
        """

    @lifecycle_noop
    def configure(self) -> None:
        """Default configuration phase for plugins without setup work."""

    @lifecycle_noop
    def disconnect(self) -> None:
        """Default cleanup phase for plugins without hardware resources."""
        self._lifecycle_connected = False
        self._lifecycle_configured = False
        self._lifecycle_connection_attempted = False

    def start(self) -> None:
        """Reset per-run lifecycle state before a generated sequence starts."""
        self._lifecycle_managed = True
        self._lifecycle_connected = False
        self._lifecycle_configured = False
        self.delay_configuration = False

    def require_ready(self) -> None:
        """Reject execution until every meaningful lifecycle phase has succeeded."""
        if not self.has_lifecycle:
            return
        missing = []
        for phase, complete in (
            ("connect", self._lifecycle_connected),
            ("configure", self._lifecycle_configured),
        ):
            if not complete and not getattr(getattr(type(self), phase), "_lifecycle_noop", False):
                missing.append(f"{phase}()")
        if missing:
            raise RuntimeError(
                f"Plugin {self.instance_name!r} cannot execute before {' and '.join(missing)} succeeds. "
                "Place a Reconfigure step selecting this instance before it runs."
            )

    def reconfigure(self) -> None:
        """Reconnect safely, then apply this instance's settings at the current step."""
        if not self.has_lifecycle:
            return
        self.connect()
        self.configure()

    @property
    def is_loop_container(self) -> bool:
        """Return whether nested steps execute inside a generated Python loop.

        The default is ``False``. Sequence container plugins that generate a
        loop override this marker so placement-sensitive commands can validate
        their position without depending on particular scan implementations.
        """
        return False

    def validate(self) -> bool:
        """Check configuration before connection without evaluating expressions.

        Override to check literal settings and expression syntax. Do not access
        hardware, evaluate runtime expressions or modify configuration.

        Returns:
            (bool): True when configuration passes preflight checks.

        Raises:
            ValidationError: If configuration is invalid.
        """
        return True

    def validate_sequence_position(self, sequence_steps: list) -> None:
        """Validate this plugin's position in *sequence_steps*.

        The base implementation accepts every position. Plugins with placement
        constraints may inspect the complete nested step list and raise an
        exception with a user-facing message. The sequence editor calls this
        hook before inserting or moving a step, and code generation repeats the
        validation as a final safeguard.

        Args:
            sequence_steps (list):
                Nested sequence descriptors containing the proposed plugin
                position.

        Raises:
            Exception:
                Subclasses may raise when the proposed position is invalid.
        """

    @property
    def controller_features(self) -> frozenset[str]:
        """Return controller feature flags required by this plugin."""
        return frozenset()

    @property
    def engine_namespace(self) -> dict:
        """Live view of the sequence engine's interpreter namespace.

        Returns the *live* ``globals`` dict used by the sequence engine so that
        plugin lifecycle methods (``connect``, ``configure``, ``measure``, etc.)
        can read or write variables that were set by other parts of the
        measurement sequence.

        Because this is the live dict (not a copy), reads always reflect the
        current state of the namespace even during a running script.  Writes
        are also immediately visible to the executing script.

        When the plugin is not attached to an engine (i.e.
        :attr:`sequence_engine` is ``None``) an empty dict is returned so that
        callers do not need to guard against ``None``.

        Returns:
            (dict):
                The live interpreter namespace dict, or ``{}`` when detached.

        Examples:
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> plugin.engine_namespace   # detached — returns empty dict
            {}
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.core.sequence_engine import SequenceEngine
            >>> engine = SequenceEngine()
            >>> engine.add_plugin("dummy", plugin)
            >>> engine._namespace["sweep_start"] = 0.5
            >>> plugin.engine_namespace["sweep_start"]
            0.5
            >>> engine.shutdown()
        """
        if self.sequence_engine is None:
            return {}
        return self.sequence_engine._namespace  # noqa: SLF001

    @property
    def log(self) -> logging.Logger:
        """Logger for this plugin.

        When the plugin is attached to a sequence engine, returns the shared
        ``log`` :class:`logging.Logger` from the engine namespace so that all
        plugin code and user scripts share a single logger whose records are
        routed through the engine's Qt log handler.

        When the plugin is not attached (i.e. :attr:`sequence_engine` is
        ``None``), returns a module-level logger named after the plugin's class
        so that standalone plugin code still has a functional logger.

        Returns:
            (logging.Logger):
                A :class:`logging.Logger` instance.

        Examples:
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> import logging
            >>> isinstance(plugin.log, logging.Logger)
            True
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.core.sequence_engine import SequenceEngine
            >>> engine = SequenceEngine()
            >>> engine.add_plugin("dummy", plugin)
            >>> plugin.log is engine._namespace["log"]
            True
            >>> engine.shutdown()
        """
        ns_log = self.engine_namespace.get("log")
        if isinstance(ns_log, logging.Logger):
            return ns_log
        return logging.getLogger(f"{type(self).__module__}.{type(self).__qualname__}")

    def eval(self, expr: str) -> Any:
        """Evaluate a Python expression using the sequence engine namespace.

        The expression is evaluated via :class:`asteval.Interpreter` — a safe,
        restricted evaluator that supports the full mathematical subset of
        Python syntax.  The live engine namespace (including all numpy functions
        seeded at startup and any variables set by earlier sequence steps) is
        used as the interpreter symbol table, so expressions like ``"sqrt(x)"``
        or ``"linspace(0, field_max, 100)"`` work without any additional imports.

        Plain and raw string literals containing replacement fields are
        promoted to f-strings immediately before evaluation. For example,
        ``'Run {index}'`` interpolates without an explicit ``f`` prefix while
        leaving the stored expression unchanged. If the initial text is not
        syntactically valid Python, it is retried as a quoted string and the
        same template promotion is applied. Errors from syntactically valid
        expressions are not converted into strings.

        This method must only be called while the plugin is attached to a
        sequence engine (i.e. :attr:`sequence_engine` is not ``None``).

        Args:
            expr (str):
                A single Python expression to evaluate.

        Returns:
            (Any):
                The value produced by evaluating *expr*.

        Raises:
            RuntimeError:
                If the plugin is not currently attached to a sequence engine.
            Exception:
                Any runtime error raised by a valid expression, or an error
                raised while evaluating the quoted-string fallback.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> from stoner_measurement.core.sequence_engine import SequenceEngine
            >>> engine = SequenceEngine()
            >>> plugin = DummyPlugin()
            >>> engine.add_plugin("dummy", plugin)
            >>> plugin.eval("1 + 1")
            2
            >>> plugin.eval("sqrt(9.0)")
            3.0
            >>> engine.shutdown()
        """
        if self.sequence_engine is None:
            raise RuntimeError(
                f"{type(self).__name__}.eval() called while not attached to a "
                "sequence engine.  Attach the plugin via "
                "SequenceEngine.add_plugin() before calling eval()."
            )
        # A fresh Interpreter is created on each call so that its internal
        # error list starts empty and any state from a previous evaluation
        # cannot leak into subsequent calls.  The engine namespace dict is
        # passed by reference, so the Interpreter always sees the current live
        # variable state without copying.
        #
        # asteval.Interpreter.__init__ unconditionally injects its own
        # ``_printer`` method into the symtable under the key ``'print'``.
        # If the engine namespace is passed directly, this permanently
        # overwrites the built-in ``print``, causing subsequent ``print()``
        # calls in scripts and REPL commands to bypass the redirected
        # ``sys.stdout`` and write to the terminal instead of the console
        # widget.  Save and restore the ``'print'`` entry so that the
        # engine namespace is not polluted by asteval's injection.
        ns = self.engine_namespace
        _sentinel = object()
        saved_print = ns.get("print", _sentinel)
        try:
            interp = asteval.Interpreter(symtable=ns, use_numpy=False)
            try:
                return interp.eval(_runtime_string_expr(expr), raise_errors=True)
            except SyntaxError:
                # Free-form string settings may be entered without Python
                # quotes. Only syntax failures take this path: valid Python
                # expressions that fail at runtime must retain their error.
                fallback_expr = _runtime_string_expr(repr(expr))
                return interp.eval(fallback_expr, raise_errors=True)
        finally:
            if saved_print is _sentinel:
                ns.pop("print", None)
            else:
                ns["print"] = saved_print

    def eval_float(self, expr: str | float | int) -> float:
        """Resolve a numeric literal or expression to a floating-point value.

        When attached to a sequence engine, string values are evaluated in the
        live engine namespace via :meth:`eval`.  Numeric values are converted
        directly, so callers can use one path for settings loaded from either
        older numeric JSON or newer expression strings.

        Args:
            expr (str | float | int):
                Numeric value or Python expression producing one.

        Returns:
            (float): The resolved floating-point value.

        Raises:
            RuntimeError:
                If the plugin is not attached to a sequence engine.
            Exception:
                Any expression-evaluation or conversion error raised while
                attached to an engine.
        """
        if not isinstance(expr, str):
            return float(expr)
        return float(self.eval(expr))

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique human-readable name for this plugin."""

    # ------------------------------------------------------------------
    # Per-instance name
    # ------------------------------------------------------------------

    @property
    def instance_name(self) -> str:
        """Variable name for this instance in the sequence engine namespace.

        Defaults to a sanitised form of :attr:`name` (lowercase, spaces and
        hyphens replaced with underscores).  May be changed at runtime to
        support multiple instances of the same plugin type.

        Use a class attribute _DEFAULT_INSTANCE followed by fallback to the
        class's *name* attribute.

        Returns:
            (str):
                A valid Python identifier.

        Examples:
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> plugin.instance_name
            'dummy'
        """
        try:
            return self._instance_name
        except AttributeError:
            instance = getattr(self, "_DEFAULT_INSTANCE", self.name)
            return instance.lower().replace(" ", "_").replace("-", "_")

    @instance_name.setter
    def instance_name(self, value: str) -> None:
        """Set the instance name, notifying listeners if it changed.

        Args:
            value (str):
                New variable name.  Must be a valid Python identifier.

        Raises:
            ValueError:
                If *value* is not a valid Python identifier or is reserved by
                Python or the application runtime.
        """
        error = instance_name_validation_error(value)
        if error is not None:
            if isinstance(value, str) and is_reserved_instance_name(value):
                raise ReservedInstanceNameError(value)
            raise ValueError(error)
        old = self.instance_name
        if value == old:
            return
        self._instance_name = value
        self._on_instance_name_changed(old, value)

    @property
    def comment(self) -> str:
        """Optional short note associated with this plugin instance."""
        try:
            return self._comment
        except AttributeError:
            return ""

    @comment.setter
    def comment(self, value: str) -> None:
        """Set the optional short note, notifying listeners if it changed."""
        new_value = str(value).strip()
        old = self.comment
        if new_value == old:
            return
        self._comment = new_value
        self._on_comment_changed(old, new_value)

    def _on_instance_name_changed(self, old_name: str, new_name: str) -> None:
        """Hook called after :attr:`instance_name` changes.

        The default implementation is a no-op.  QObject sub-types override
        this to emit the ``instance_name_changed`` signal.

        Args:
            old_name (str):
                Previous instance name.
            new_name (str):
                New instance name.
        """

    def _on_comment_changed(self, old_comment: str, new_comment: str) -> None:
        """Hook called after :attr:`comment` changes."""

    def _load_config(self) -> dict[str, Any]:
        """Load the merged YAML configuration for this plugin.

        Returns:
            (dict[str, Any]):
                The merged bundled and per-machine configuration mapping.
                Returns ``{}`` when the plugin name is not available.
        """
        try:
            plugin_name = self.name
        except (AttributeError, NotImplementedError):
            return {}
        return load_plugin_config(plugin_name)

    def _apply_initial_config(self) -> None:
        """Apply the bundled and per-machine YAML configuration for this plugin.

        Calls :meth:`_restore_from_json` with the merged YAML configuration
        when any settings are available.  If the merged config is empty, no
        restoration is performed and the constructor defaults are left intact.
        """
        self._apply_config_data(self._load_config())

    def _apply_config_data(self, data: dict[str, Any]) -> None:
        """Restore plugin state from *data* when configuration keys are present."""
        if data:
            self._restore_from_json(data)

    # ------------------------------------------------------------------
    # JSON serialisation
    # ------------------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        """Serialise this plugin's configuration to a JSON-compatible dict.

        The returned dict contains at minimum:

        * ``"type"`` — the plugin sub-type tag (e.g. ``"trace"``, ``"state"``).
        * ``"class"`` — the fully qualified class path
          ``"module:ClassName"`` used by :meth:`from_json` to reconstruct the
          exact subclass.
        * ``"instance_name"`` — the current :attr:`instance_name`.

        Subclasses should call ``super().to_json()`` and then add their own
        configuration keys to the returned dict.

        Returns:
            (dict[str, Any]):
                A JSON-serialisable dictionary representing this plugin's
                current configuration.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> d = plugin.to_json()
            >>> d["type"]
            'trace'
            >>> d["instance_name"]
            'dummy'
            >>> "class" in d
            True
        """
        cls = type(self)
        d: dict[str, Any] = {
            "type": self.plugin_type,
            "class": f"{cls.__module__}:{cls.__qualname__}",
            "instance_name": self.instance_name,
        }
        if self.comment:
            d["comment"] = self.comment
        if self.disabled:
            d["disabled"] = True
        return d

    @classmethod
    def from_json(cls, data: dict[str, Any], parent: QObject | None = None) -> BasePlugin:
        """Reconstruct a plugin from a serialised dict produced by :meth:`to_json`.

        Uses the ``"class"`` field to import the concrete plugin class, creates
        a new instance, restores :attr:`instance_name`, and calls
        :meth:`_restore_from_json` so that subclasses can restore additional
        state such as the active scan generator.

        Args:
            data (dict[str, Any]):
                Serialised plugin dict as produced by :meth:`to_json`.

        Keyword Parameters:
            parent (QObject | None):
                Optional Qt parent for QObject-based plugin subclasses.

        Returns:
            (BasePlugin):
                A fully configured plugin instance of the correct concrete type.

        Raises:
            KeyError:
                If ``data`` does not contain a ``"class"`` key.
            ImportError:
                If the module specified in ``"class"`` cannot be imported.
            AttributeError:
                If the class name specified in ``"class"`` is not found in the
                module.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> original = DummyPlugin()
            >>> original.instance_name = "my_dummy"
            >>> restored = BasePlugin.from_json(original.to_json())
            >>> restored.instance_name
            'my_dummy'
            >>> type(restored).__name__
            'DummyPlugin'
        """
        class_path = data["class"]
        module_name, class_name = class_path.rsplit(":", 1)
        module = import_with_extension_hint(module_name)
        plugin_cls = getattr(module, class_name)
        try:
            instance: BasePlugin = plugin_cls(parent=parent)
        except TypeError:
            instance = plugin_cls()
        if "instance_name" in data:
            instance.instance_name = data["instance_name"]
        if "comment" in data:
            instance.comment = str(data["comment"])
        instance.disabled = bool(data.get("disabled", False))
        instance._apply_config_data(data)  # noqa: SLF001
        instance._apply_config_data(  # noqa: SLF001
            load_plugin_config(instance.name, machine_only=True)
        )
        return instance

    def _restore_from_json(self, data: dict[str, Any]) -> None:
        """Restore additional plugin state from *data* after construction.

        Called by :meth:`from_json` after the instance is created and
        :attr:`instance_name` is set.  The default implementation is a no-op.
        Subclasses with extra persistent state (e.g. a scan generator)
        should override this method.

        Args:
            data (dict[str, Any]):
                Serialised plugin dict as produced by :meth:`to_json`.
        """

    # ------------------------------------------------------------------
    # General config widget (instance name editor)
    # ------------------------------------------------------------------

    def _general_config_widget(self, parent: QWidget | None = None) -> QWidget:
        """Return a widget containing the instance-name and comment editors.

        This widget is included as a *General* tab in :meth:`config_tabs` so
        that users can rename the sequence-engine variable for this plugin
        instance.

        Keyword Parameters:
            parent (QWidget | None):
                Optional Qt parent widget.

        Returns:
            (QWidget):
                A :class:`~PyQt6.QtWidgets.QWidget` with a
                :class:`~PyQt6.QtWidgets.QLineEdit` for editing
                :attr:`instance_name` and :attr:`comment`.
        """
        widget = QWidget(parent)
        layout = QFormLayout(widget)
        _populate_plugin_identity_form(self, layout, widget)
        return widget

    @property
    def plugin_type(self) -> str:
        """Short tag identifying the plugin sub-type.

        Returns:
            (str):
                ``"base"`` for direct :class:`BasePlugin` subclasses.
                Overridden to ``"trace"``, ``"state"``, ``"monitor"``,
                ``"transform"``, or ``"command"`` by the respective
                specialised sub-types.
        """
        return "base"

    @property
    def has_lifecycle(self) -> bool:
        """Whether this plugin participates in the connect/configure/disconnect lifecycle.

        The sequence engine checks this flag when generating code so that
        :class:`~stoner_measurement.plugins.command.CommandPlugin` subclasses
        (which execute a single action without hardware lifecycle steps) are
        omitted from the connect, configure, and disconnect phases.

        Returns:
            (bool):
                ``True`` for all plugin types except
                :class:`~stoner_measurement.plugins.command.CommandPlugin`,
                which overrides this to return ``False``.

        Examples:
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> DummyPlugin().has_lifecycle
            True
        """
        return True

    def config_widget(self, parent: QWidget | None = None) -> QWidget:
        """Return a :class:`QWidget` for configuring this plugin.

        The default implementation returns a simple label.  Override this
        method to provide a richer configuration interface.  This method is
        called by the default :meth:`config_tabs` implementation to supply the
        single tab widget.

        Keyword Parameters:
            parent (QWidget | None):
                Optional Qt parent widget.

        Returns:
            (QWidget):
                The configuration widget for this plugin.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> widget = plugin.config_widget()
            >>> widget is not None
            True
        """
        return WrappingLabel(f"<i>No configuration available for <b>{self.name}</b></i>", parent)

    def _about_html(self) -> str | None:
        """Return HTML generated from the concrete class docstring for the *About* tab.

        The default implementation uses the docstring defined directly on the
        concrete class (i.e. the class's own ``__doc__``, not an inherited one).
        The docstring is cleaned with :func:`inspect.cleandoc` and converted to
        HTML by :func:`_docstring_to_html`.

        If the concrete class does not define its own docstring, ``None`` is
        returned and no *About* tab is shown.

        Override in a subclass to provide fully custom HTML instead of the
        auto-generated version.  Return ``None`` explicitly to suppress the
        *About* tab entirely.

        Returns:
            (str | None):
                HTML-formatted documentation string, or ``None`` to omit the
                *About* tab entirely.

        Examples:
            >>> from stoner_measurement.plugins.base_plugin import BasePlugin
            >>> class _Minimal(BasePlugin):
            ...     @property
            ...     def name(self): return "Minimal"
            >>> _Minimal()._about_html() is None
            True
            >>> class _Documented(BasePlugin):
            ...     '''A well-documented plugin.'''
            ...     @property
            ...     def name(self): return "Documented"
            >>> html = _Documented()._about_html()
            >>> html is not None
            True
            >>> "Documented" in html
            True
        """
        raw = type(self).__dict__.get("__doc__")
        if not raw:
            return None
        doc = inspect.cleandoc(raw)
        if not doc:
            return None
        return _docstring_to_html(self.name, doc)

    def _make_about_tab(self) -> tuple[str, QWidget] | None:
        """Return an *About* tab tuple if :meth:`_about_html` returns content, else ``None``.

        Builds a ``(title, widget)`` pair for the *About* tab using the HTML
        returned by :meth:`_about_html`.  The widget is a
        :class:`~PyQt6.QtWidgets.QTextBrowser` pre-loaded with the HTML.

        Returns:
            (tuple[str, QWidget] | None):
                ``(tab_title, QTextBrowser)`` when :meth:`_about_html` returns
                a non-``None`` string; ``None`` when there is no About content.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.base_plugin import BasePlugin
            >>> class _Minimal(BasePlugin):
            ...     @property
            ...     def name(self): return "Minimal"
            >>> _Minimal()._make_about_tab() is None
            True
        """
        about_html = self._about_html()
        if about_html is None:
            return None
        about_widget = QTextBrowser()
        about_widget.setHtml(about_html)
        return ("About", about_widget)

    def _get_cached_config_tabs(
        self,
        builder: Callable[[], list[tuple[str, QWidget]]],
    ) -> list[tuple[str, QWidget]]:
        """Return cached config tabs, building them once when needed.

        Args:
            builder (Callable[[], list[tuple[str, QWidget]]]):
                Zero-argument callable that builds the config-tab widget list.

        Returns:
            (list[tuple[str, QWidget]]):
                Cached list of ``(tab_title, widget)`` pairs for this plugin
                instance.
        """
        cached = getattr(self, "_cached_config_tabs", None)
        if cached is not None:
            return cached
        tabs = builder()
        self._cached_config_tabs = tabs
        return tabs

    def config_tabs(self, parent: QWidget | None = None) -> list[tuple[str, QWidget]]:
        """Return a list of ``(tab_title, widget)`` pairs for the config panel.

        Each pair contributes one tab to the right-hand configuration panel.
        The default implementation wraps :meth:`config_widget` in a *Settings*
        tab, appends a *General* tab containing
        the instance-name editor, and optionally appends an *About* tab whose
        HTML content is provided by :meth:`_about_html`.

        Override this method when a plugin needs to contribute more than one
        tab, or when a custom tab title is desired.

        Keyword Parameters:
            parent (QWidget | None):
                Optional Qt parent widget passed to each tab widget.

        Returns:
            (list[tuple[str, QWidget]]):
                List of ``(tab_title, widget)`` pairs.

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.base_plugin import BasePlugin
            >>> class _Minimal(BasePlugin):
            ...     @property
            ...     def name(self): return "Minimal"
            >>> plugin = _Minimal()
            >>> tabs = plugin.config_tabs()
            >>> len(tabs)
            2
            >>> tabs[0][0]
            'Settings'
            >>> tabs[1][0]
            'General'
        """

        def _build_tabs() -> list[tuple[str, QWidget]]:
            tabs = [
                ("Settings", self.config_widget(parent=parent)),
                ("General", self._general_config_widget(parent=parent)),
            ]
            about_tab = self._make_about_tab()
            if about_tab is not None:
                tabs.append(about_tab)
            return tabs

        return self._get_cached_config_tabs(_build_tabs)

    def tooltip(self) -> str:
        """Return a short tooltip description for this plugin.

        The default implementation extracts the first non-empty line of the
        class docstring and returns it (stripped of leading/trailing whitespace).
        Subclasses may override this to provide alternative tooltip text.

        Returns:
            (str):
                A one-line description of the plugin, or an empty string if no
                docstring is available.

        Examples:
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> tooltip = plugin.tooltip()
            >>> isinstance(tooltip, str)
            True
            >>> len(tooltip) > 0
            True
        """
        doc = type(self).__doc__
        if not doc:
            return ""
        for line in doc.splitlines():
            stripped = line.strip()
            if stripped:
                return stripped
        return ""

    def monitor_widget(self, parent: QWidget | None = None) -> QWidget | None:  # pylint: disable=unused-argument
        """Return an optional live-status widget for the left dock panel.

        The widget will be displayed in the monitoring section of the
        :class:`~stoner_measurement.ui.dock_panel.DockPanel` while the plugin
        is registered.  The default implementation returns ``None``, meaning
        the plugin contributes no monitoring widget.

        Keyword Parameters:
            parent (QWidget | None):
                Optional Qt parent widget.

        Returns:
            (QWidget | None):
                A monitoring widget, or ``None`` if the plugin provides none.

        Examples:
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> plugin.monitor_widget() is None
            True
        """
        return None

    def generate_action_code(
        self,
        indent: int,
        sub_steps: list,  # pylint: disable=unused-argument
        render_sub_step: Callable,  # pylint: disable=unused-argument
    ) -> list[str]:
        """Return the action code lines for this plugin at the given indentation level.

        The sequence engine calls this method when building the action body of
        the generated script.  The default implementation emits a comment
        indicating an unknown plugin type.  Specialised sub-types
        (:class:`~stoner_measurement.plugins.trace.TracePlugin`,
        :class:`~stoner_measurement.plugins.state_control.StateControlPlugin`,
        etc.) override this method to produce the appropriate code.

        Args:
            indent (int):
                Number of four-space indentation levels for the emitted lines.
            sub_steps (list):
                Raw sub-step descriptors from the sequence tree (strings or
                ``(plugin_or_name, [sub-steps…])`` tuples).  Leaf plugins
                (e.g. :class:`~stoner_measurement.plugins.trace.TracePlugin`)
                can ignore this; container plugins should call *render_sub_step*
                for each entry.
            render_sub_step (Callable):
                Callback with signature ``(step, indent) -> list[str]`` provided
                by the sequence engine.  Container plugins call this to render
                each nested step at the appropriate indentation level.

        Returns:
            (list[str]):
                Lines of Python source code (without trailing newlines) that
                implement this plugin's action phase.

        Examples:
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> lines = plugin.generate_action_code(1, [], lambda s, i: [])
            >>> "dummy.measure" in "\\n".join(lines)
            True
        """
        prefix = "    " * indent
        return [
            f"{prefix}# {self.instance_name}: unknown plugin type",
            "",
        ]

    def generate_finally_code(self, indent: int) -> list[str]:
        """Return optional lines to run before lifecycle disconnects in ``finally``."""
        return []

    def generate_instantiation_code(self) -> list[str]:
        """Return Python code lines that conditionally instantiate this plugin from its config.

        The generated code checks whether the plugin's
        :attr:`instance_name` variable already exists in ``globals()`` (i.e. was
        injected into the namespace by the sequence engine) and, only if it does
        not, recreates the plugin from its serialised configuration using
        :meth:`from_json`.

        This ensures that a saved script is self-contained: when run outside
        the app (e.g. loaded from a file into a fresh Python session), the plugin
        is reconstructed from the configuration that was current at the time the
        script was generated.  When the script is run by the app with the
        plugin already registered in the engine namespace, the existing instance
        is kept unchanged so that live engine state (such as the
        :attr:`sequence_engine` back-reference) is preserved.

        The caller (:meth:`~stoner_measurement.core.sequence_engine.SequenceEngine.generate_sequence_code`)
        is responsible for emitting the following one-time import before calling
        this method for any plugin::

            from stoner_measurement.plugins.base_plugin import BasePlugin as _BasePlugin

        Returns:
            (list[str]):
                Lines of Python source code (without trailing newlines).

        Examples:
            >>> from qtpy.QtWidgets import QApplication
            >>> _ = QApplication.instance() or QApplication([])
            >>> from stoner_measurement.plugins.trace import DummyPlugin
            >>> plugin = DummyPlugin()
            >>> lines = plugin.generate_instantiation_code()
            >>> lines[0]
            'if "dummy" not in globals():'
            >>> '_BasePlugin.from_json' in lines[1]
            True
            >>> '_json.loads' in lines[1]
            False
        """
        var_name = self.instance_name
        config_dict_repr = repr(self.to_json())
        return [
            f'if "{var_name}" not in globals():',
            f"    {var_name} = _BasePlugin.from_json({config_dict_repr})",
            "",
        ]

    def declared_outputs(self) -> PluginOutputs | None:
        """Declare configured trace and scalar outputs in one place.

        Return ordered, fully qualified catalogue identifiers with typed
        expressions, units and optional empty schemas. Declarations must not
        access hardware or evaluate runtime expressions. None selects legacy
        adaptation; an empty PluginOutputs explicitly declares no outputs.

        For mapping-backed outputs, set each descriptor's ``result_key`` to
        its local data key, independently of the catalogue identifier. Defer
        schemas that depend on scalar catalogues with ``schema_factory``.
        Keep the legacy publication hooks as inherited compatibility views;
        extend a migrated parent's ``super().declared_outputs()`` instead.

        Returns:
            (PluginOutputs | None): Unified declarations or legacy adaptation.
        """
        return None

    @output_view
    def configured_trace_data(self) -> dict[str, TraceData]:
        """Return the compatibility view of configured trace schemas.

        Return empty tables with columns, roles, names and units, keyed exactly
        as in :meth:`reported_traces`. Omit outputs whose schema is unknown.
        New plugins supply schemas through :meth:`declared_outputs`; existing
        overrides remain supported. Schema construction must not access
        hardware, evaluate runtime expressions or modify acquired results.
        Refresh the engine's catalogues after configuration changes.

        Returns:
            (dict[str, TraceData]):
                Independent empty schemas keyed by catalogue identifier.
                Outputs with unknown schemas are omitted.
        """
        return project_outputs(self, "configured_trace_data")

    @output_view
    def reported_traces(self) -> dict[str, str]:
        """Return trace access expressions from resolved output declarations.

        Returns:
            (dict[str, str]): Catalogue identifiers mapped to expressions that
                retrieve acquired TraceData tables from the live namespace.

        Notes:
            This is a compatibility view. New publication implementations use
            :meth:`declared_outputs`; declaration does not acquire data.
        """
        return project_outputs(self, "reported_traces")

    def remap_trace_reference(
        self,
        old_key: str,
        new_key: str,
        old_expression: str,
        new_expression: str,
    ) -> None:
        """Update common configuration references after a trace output is renamed."""
        if getattr(self, "trace_key", None) == old_key:
            self.trace_key = new_key  # type: ignore[attr-defined]

        trace_selection = getattr(self, "trace_selection", None)
        if isinstance(trace_selection, dict) and old_key in trace_selection:
            selected = trace_selection.pop(old_key)
            trace_selection.setdefault(new_key, selected)

        for attribute in ("x_expr", "y_expr"):
            expression = getattr(self, attribute, None)
            if isinstance(expression, str) and old_expression in expression:
                setattr(self, attribute, expression.replace(old_expression, new_expression))

    @output_view
    def reported_values(self) -> dict[str, str]:
        """Return scalar access expressions from resolved output declarations.

        Returns:
            (dict[str, str]): Scalar catalogue identifiers mapped to runtime
                expressions. Presence does not imply a result is available.
        """
        return project_outputs(self, "reported_values")

    @output_view
    def reported_value_units(self) -> dict[str, str]:
        """Return scalar units from resolved output declarations.

        Returns:
            (dict[str, str]): Physical units keyed by scalar catalogue identity,
                matching :meth:`reported_values`. Empty units mean unspecified
                or dimensionless. New plugins set units on ScalarOutput.
        """
        return project_outputs(self, "reported_value_units")

    def member_plugins(self) -> list[BasePlugin]:
        """Return any :class:`BasePlugin` instances owned directly by this plugin.

        This hook is used by
        :meth:`~stoner_measurement.core.sequence_engine.SequenceEngine.sequence_plugins`
        to discover plugins nested inside container plugins.  The engine calls
        this method recursively so that deeply nested plugin hierarchies are
        fully enumerated.

        The default implementation returns an empty list.  Plugins that own
        other plugin instances as attributes (e.g. a combined plugin that
        wraps a :class:`~stoner_measurement.plugins.trace.TracePlugin` and a
        :class:`~stoner_measurement.plugins.monitor.MonitorPlugin`) should
        override this method to expose those instances.

        Returns:
            (list[BasePlugin]):
                Ordered list of directly owned plugin instances.  Must not
                include ``self``.

        Examples:
            >>> from stoner_measurement.plugins.base_plugin import BasePlugin
            >>> class _Minimal(BasePlugin):
            ...     @property
            ...     def name(self): return "Minimal"
            >>> _Minimal().member_plugins()
            []
        """
        return []

    @property
    def scan(self):
        """Alias for a plugin's ``scan_generator`` attribute.

        This convenience property exists primarily for interactive console
        use, allowing ``plugin.scan`` instead of
        ``plugin.scan_generator``.

        Raises:
            AttributeError:
                If the plugin does not define a ``scan_generator``
                attribute.
        """
        return getattr(self, "scan_generator")

    def refresh(self) -> None:
        """Refresh this plugin and any cached configuration widgets.

        This method is intended for programmatic use (for example from the
        console) after mutating plugin attributes directly. It refreshes
        this plugin's derived state, the active scan generator (when present),
        the attached engine's output catalogues, and cached configuration
        widgets that expose a ``refresh()`` method. It does not connect to or
        configure instruments.
        """
        scan_generator = getattr(self, "scan_generator", None)
        if scan_generator is not None:
            refresh = getattr(scan_generator, "refresh", None)
            if callable(refresh):
                refresh()

        if self.sequence_engine is not None:
            self.sequence_engine.refresh_data_catalogs()

        tabs = getattr(self, "_cached_config_tabs", None)
        if tabs:
            for _, widget in tabs:
                refresh = getattr(widget, "refresh", None)
                if callable(refresh):
                    refresh()
                widget.update()

    def full_refresh(self) -> None:
        """Recursively refresh this plugin and all member plugins.

        The default implementation performs a local :meth:`refresh` and then
        calls :meth:`full_refresh` on every plugin returned by
        :meth:`member_plugins`.
        """
        self.refresh()

        for plugin in self.member_plugins():
            refresh = getattr(plugin, "full_refresh", None)
            if callable(refresh):
                refresh()
