Writing sequence plugins
=========================

This is the implementation contract for an external Python package that adds
measurement steps to Stoner Measurement. It covers discovery, execution,
resource ownership, published data, configuration widgets and persistence.
It is also a checklist for coding assistants implementing those integrations.
Use :doc:`usage` and :doc:`data_workflows` for operating existing plugins.

Sequence plugins inherit ``BasePlugin``. Plot display factories have a
separate entry-point group and contract: see :doc:`plot_display_plugins` and
:doc:`plotting_contracts`. Instrument drivers implement device protocols;
sequence plugins orchestrate them or borrow application controller services.

.. contents:: On this page
   :local:
   :depth: 2

Discovery and identity
-----------------------

Install the external package into the same Python environment as the
application. Register no-argument plugin classes in your package's
``pyproject.toml``:

.. code-block:: toml

   [project.entry-points."stoner_measurement.plugins"]
   my_lab_record_value = "my_measurement_extras.record_value:RecordValueCommand"

``PluginManager.discover()`` loads each entry point and constructs its class.
The sequence editor creates separate instances for individual steps. Therefore:

* Modules and constructors must be inexpensive and work without connected
  hardware. Create widgets in UI hooks and open devices in lifecycle hooks.
* Accept ``parent=None`` and call ``super().__init__(parent)`` when the chosen
  base class supports Qt ownership.
* Use a distinctive entry-point name. Duplicate registry names can replace
  each other; discovery is not a collision-resolution service.
* Implement ``name`` as a human-readable plugin-type label. Use
  ``instance_name`` for the identity of a particular step and its namespace
  variable. Let the shared setter/editor validate identifiers and reserved
  names; do not assign the private backing attribute.
* Keep saved module/class identifiers stable or register an alias when moving
  a class. Saved sequences store those identifiers independently of the plugin
  entry-point name.

Restart the application after installing or changing entry-point metadata.
Editable installs expose source edits, but an already running process retains
its imported classes. Discovery failures are logged and isolated from other
entry points.

.. _legacy-plugin-identifiers:

Moving saved plugin classes
~~~~~~~~~~~~~~~~~~~~~~~~~~~

When a plugin moves into an extension or changes its module or class name, add
an entry in the extension's ``pyproject.toml`` for each old saved identifier.
The entry-point name is the old fully qualified class name with dots. Its
value is the current ``module:ClassName``.

.. code-block:: toml

   [project.entry-points."stoner_measurement.plugin_aliases"]
   "stoner_measurement.plugins.command.old_module.OldCommand" = "my_measurement_extras.record_value:RecordValueCommand"

``BasePlugin.from_json()`` consults the installed aliases before importing
the class. This applies when opening a sequence and when a generated script
reconstructs a step. Save the restored sequence to write the current class
identifier. Keep aliases pointing directly at the current class if it moves
again. Aliases apply to saved step identifiers. Handwritten Python imports use
the current module path.

With the extension absent, the sequence loader reports the affected step and
the unresolved identifier. Test this case as well as successful loading and
execution with the extension installed.

Offline extension guides
------------------------

To list a guide under **Help > Extension Guides**, install it alongside your
extension and register it in ``pyproject.toml``.

.. code-block:: toml

   [project.entry-points."stoner_measurement.user_guides"]
   "my_lab.microscope" = "my_measurement_extras:GUIDE_TITLE"

Use a stable, namespaced entry-point name. The value points to a non-empty
string, such as ``GUIDE_TITLE = "Microscope Control"``, in a lightweight
package. Bundle ``guide.chm`` in that package for the Windows HTML Help viewer.
Use the operator guide as the opening topic and include the extension's sequence
command reference in the contents. Bundle a self-contained UTF-8 ``guide.html``
for browser viewing on other platforms and for builds without compiled help.
Embed the styles and images needed by that HTML page. Stoner Measurement caches
the selected file locally before opening it.

Guide discovery imports that package to read the title. Keep its imports
independent of controller and driver setup. The menu includes the guide
regardless of whether the user has configured or enabled the controller.

.. _controller-provider-api:

Controller providers
--------------------

Use ``stoner_measurement.controller_providers`` when a sequence step, a control
panel or a plot display needs to share a service for the life of the application.
Publish a :class:`~stoner_measurement.core.controller_providers.ControllerProvider`
descriptor, or a zero-argument factory returning one, in your package metadata.
Use a namespaced provider ID that matches its entry-point name. The descriptor
uses ``api_version=1`` by default.

.. code-block:: toml

   [project.entry-points."stoner_measurement.controller_providers"]
   "my_lab.microscope" = "my_measurement_extras.microscope:PROVIDER"

Configure instances in the user's ``application.yaml``. Changes to the selected
profile or its instances take effect on the next launch. The provider ID names
the implementation. The instance ID names a configured device or service and
is the stable name that steps store and use for lookup. A provider can support
several instances or set ``multiple_instances=False``. The service factory
gets a separate copy of each instance's settings.

Configured instances of registered providers also appear in **Preferences →
Features**. A step can declare ``required_controller_providers`` as a set of
provider IDs to show it in the launcher catalogue only when those providers
have enabled profile instances.

A provider can offer an opt-in controller by
setting ``configuration`` to a
:class:`~stoner_measurement.core.controller_providers.ControllerConfiguration`.
Specify the default ``instance_id`` and ``default_settings``. To add a
**Configure…** button in Preferences, provide an editor. The callback
``edit(label, settings, parent)`` runs on the GUI thread and returns the new
label and settings, or ``None`` when cancelled. An optional
``enablement(settings)`` callback returns whether the instance can be enabled
and its checkbox tooltip. Preferences saves the instance when the user
configures or enables it. Restart Stoner to apply enablement changes. Use
``fixed_label=True`` to derive the launcher label from the provider name and
default instance ID.

The built-in controller instance IDs are ``temperature`` and ``magnetic_field``.
Temperature keeps both sessions under one instance. The optional
:doc:`motor_controllers` extension uses ``motor_position``.
The optional :doc:`pressure_controllers`, :doc:`xray_diffractometer` and
:doc:`daq_magnet` use the established instance IDs ``pressure``, ``xray`` and
``daq_magnet``.

.. code-block:: yaml

   controller_profiles:
     version: 1
     active: microscope_rig
     profiles:
       microscope_rig:
         instances:
           microscope:
             provider_id: my_lab.microscope
             label: Kerr microscope
             enabled: true
             settings:
               camera: replay

``create_service(settings)`` runs on the launcher thread and returns a
disconnected service that implements ``shutdown()``. The factory owns resources
it allocates until it returns successfully. The launcher owns each returned
service and calls ``shutdown()`` after closing controller panels and the
measurement display. Implement shutdown to release partial connections and
stop any service workers. The optional ``create_panel(service, context)`` runs
on the GUI thread. Opening and closing the panel leaves the service running.
When a panel edits its own configuration, ``context.save_settings(settings)``
persists settings for the panel's instance in the active profile. The callback
is available for profile-backed panels in the launcher. Call it on the GUI
thread after validating the edits. The panel and service manage when those
settings take effect.

Steps resolve an instance with
``self.sequence_engine.require_controller(instance_id, MyService)``. A display
can implement ``bind_controller_context(context)`` and call
``context.require(instance_id, MyService)`` before subscribing. Its existing
``close()`` method releases those subscriptions. The display factory still takes
only a parent widget. Lookup raises ``ControllerUnavailable`` for absent,
failed or incompatible instances. Steps, panels and displays borrow the
service from the registry. Their cleanup releases only their own subscriptions
and run-owned work.

Set `toolbar=True` to expose the panel's Engines menu action on the toolbar.
An optional ``toolbar_icon(size)`` returns a Qt icon for the panel action.
Set ``background_panel=True`` when a panel has to record chart samples before
it is first shown. The launcher creates it at startup and binds its
``ChartTraceControls`` to the sequence engine.
The optional ``status(service)`` callback returns a cached ``ControllerStatus``.
Its ``can_connect`` and ``can_disconnect`` flags enable the corresponding
actions. ``subscribe(service, report_status, report_activity)`` reports status
and polling activity. ``subscribe_notice(service, report_notice)`` reports
operator messages. Both subscriptions return an unsubscribe function. The
callbacks may arrive on a worker thread.

``connect(service)``, ``disconnect(service)`` and ``stop(service)`` back the
controller's GUI actions. Keep them prompt by delegating long operations to
the service's worker. An optional ``is_safe(service)`` lets the indicator read
the cached safe state. ``make_safe(service)`` can run off the GUI thread, and
the registry serialises Make Safe calls for each instance. Keep the operation
bounded and independent of Qt GUI event delivery. For descriptor signatures
and registry methods see :doc:`api/core`.

Run-owned controller operations
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A provider which starts work for a step can use
``stoner_measurement.core.run_operations.operation_run()``. The context
reuses the active run in generated scripts, edited scripts and parallel
children. It supplies a local scope for direct calls. Register an operation
before arming hardware. Its cancellation request must return promptly and
wake bounded I/O or acquisition waits. The worker owns abort and verifies
its terminal state. Retire the handle once the result is terminal or the
service has taken ownership of fault recovery.

.. code-block:: python

   with operation_run() as run:
       capture = camera.prepare_capture()
       run.register(capture, pausable=False)
       camera.enqueue_capture(capture)
       frame = capture.result()

This assumes that ``prepare_capture()`` constructs a handle only, and that the
worker retires it from ``run`` after publishing the result. Implement
``request_cancel()`` and ``wait_terminal(timeout)`` on the handle. The
camera's passive live view stays under its own service ownership. A provider
can use ``run.run_id`` to correlate per-run capture, field and trigger records.
``pausable=False`` disables sequence Pause for the lifetime of the operation.

The independent test wheel under ``tests/data/external_controller_provider``
illustrates provider, step and display registration from a separate package.

Choose the execution contract
-------------------------------

Use the narrowest suitable base. These are the current interfaces, not the
older generator-based trace API or the compatibility ``state_control`` alias.

.. list-table:: Plugin families
   :header-rows: 1
   :widths: 25 40 35

   * - Import
     - Implement
     - Execution responsibility
   * - ``plugins.command.CommandPlugin``
     - ``name`` and ``execute()``
     - One action. Generated code calls ``instance()``; its callable delegates
       to ``execute()``. Lifecycle is off by default, but resource-owning
       commands can override ``has_lifecycle``.
   * - ``plugins.trace.TracePlugin``
     - ``name`` and ``_measure(parameters)``
     - Acquire complete trace tables. The public ``measure()`` wrapper owns
       status, result storage and optional channel statistics.
   * - ``plugins.state_scan.StateScanPlugin``
     - ``name``, ``state_name``, ``units``, ``set_state(value)``,
       ``get_state()`` and ``is_at_target()``
     - Move through discrete points and execute nested steps at those points.
   * - ``plugins.state_sweep.StateSweepPlugin``
     - ``name``, ``state_name`` and ``units``; override the relevant hardware
       hooks ``set_state``, ``get_state``, ``set_target``, ``set_rate`` and
       ``is_at_target``
     - Integrate a sweep generator with actual state/rate control. Default
       hardware hooks are no-ops and do not drive an instrument.
   * - ``plugins.monitor.MonitorPlugin``
     - ``name``, ``quantity_names``, ``units`` and ``read()``
     - Return a mapping of quantity names to scalar readings. ``units`` maps
       those names to unit strings. Use the base monitoring machinery.
   * - ``plugins.transform.TransformPlugin``
     - ``name``, ``required_inputs``, ``declared_outputs()`` and ``transform(data)``
     - Compute named outputs from existing data. The public ``run(data)``
       wrapper validates required inputs and stores results.
   * - ``plugins.sequence.SequencePlugin``
     - ``name`` and ``execute_sequence(sub_steps)``; define appropriate
       ``generate_action_code`` when execution changes child control flow
     - Own orchestration, not the sequence editor. Direct execution and
       generated-script execution must agree.

All imports in the table are relative to ``stoner_measurement``. See the
corresponding classes in :doc:`api/plugins` for detailed signatures. Use
``state_scan`` in new code; ``StateControlPlugin`` remains a compatibility alias.
The :ref:`example package <minimal-sequence-plugin-package>` has a runnable
example for each family.

These execution hooks and output declarations have separate responsibilities.
``declared_outputs()`` describes identities and metadata; ``execute()``,
``measure()``, ``run()`` and ``read()`` obtain or compute results. Inherit a
family's default declarations when they already describe the plugin correctly,
otherwise override the unified hook. Do not introduce additional publication
methods for individual channels.

Lifecycle and resource ownership
---------------------------------

``has_lifecycle`` determines participation in generated connection,
configuration and cleanup phases. It is a resource/setup decision, not a
synonym for the plugin family: some leaf commands need a lifecycle.

``validate()``
   Return ``True`` or raise
   ``stoner_measurement.core.validation.ValidationError`` with an actionable
   message. Generated scripts validate all enabled steps, including nested
   steps, after construction and before any connection. The default passes.
   The application's script-generation action also validates the prepared
   step instances before replacing editor content. Validation errors appear
   in a dialog and the log; the current script is preserved. Engine clients
   can call ``validate_generated_sequence()`` after generating source to run
   these checks without executing the generated script.
   Check numeric literals and relationships only when all operands are
   literals. Never evaluate expressions, access hardware or mutate settings.
   Use ``validate_expression(expression, namespace, label=...)`` from the same
   module to check syntax and warn about unknown names without execution.
   Missing names are warnings because earlier runtime scripts may define them;
   syntax errors block execution. Runtime type and range checks remain required.
   The engine also calls a scan generator's optional
   ``validate(namespace, label=...)`` hook. List scans implement this hook.

``connect()``
   Open or borrow the resources needed by this instance. Repeated calls must
   release this instance's previous resources before replacing them. The base
   wrapper invokes ``disconnect()`` before a repeated or partially failed
   connection attempt. Calls through ``super().connect()`` belong to the same
   attempt. Do not duplicate that tracking or clear its private state.

``configure()``
   Apply this instance's settings. Evaluate runtime setup expressions here,
   rather than while constructing the plugin or its configuration widgets.
   Propagate failed setup so the instance is not considered ready.

``disconnect()``
   Be idempotent after both successful and partial connection. Release owned
   handles, return owned outputs to the appropriate safe state, and clear
   references. Propagate cleanup failures. Never close another instance's
   resources or a borrowed shared controller service.

Generated sequences reset per-run state with ``start()`` and check meaningful
setup phases at runtime. Disconnection and failed setup invalidate readiness.
The checks also apply inside conditional branches and loops; do not substitute
static reachability assumptions or bypass ``require_ready()``.

An instance may be configured again during execution. Reconfigure derives
``delay_configuration`` from its sequence selections: do not add an editor
for that flag or persist it independently. A plugin must tolerate deferred
setup and reconnect through the same lifecycle hooks. User instructions for
placing Reconfigure belong in :ref:`sequence-reconfiguration`.

Keep transport commands and protocol details in instrument drivers. Plugins
using the shared temperature, magnet, motor, pressure or X-ray engines borrow
their sessions. For temperature selections, preserve controller-qualified
``LoopRef``/``ChannelRef`` identities; a loop's input choices belong to its
own controller. See :doc:`temperature_controllers` for the user-visible model.

Namespace, expressions and logging
-----------------------------------

Use the attached ``sequence_engine`` and its public services. Access current
runtime state through ``self.engine_namespace``; it is an empty mapping while
detached. Do not retain a private copy of the engine namespace or inspect
sequence-tree widgets from execution code.

``engine.namespace`` and ``engine.namespace_snapshot()`` return copies for
inspection. Assigning a value to either snapshot does not define a runtime
variable. A plugin uses ``self.engine_namespace`` for live namespace access.

``self.eval(expression)`` and ``self.eval_float(expression)`` evaluate settings
against the live namespace. Keep expression text in configuration and evaluate
at the documented phase, so expressions can use the current loop value or an
upstream result. The namespace includes ``np``/``numpy``, exported NumPy names,
plugin instance variables, ``log``, and trace/value catalogue expressions.
The application also exposes a live ``sequence`` view; see :doc:`console_api`.

Use ``self.log`` for diagnostics. Let errors that prevent a valid action
propagate to the engine. When intentionally recovering, log the problem and
publish a defined invalid/empty result rather than leaving an earlier success
as though it were current. Do not catch ``KeyboardInterrupt`` or cancellation
indiscriminately. Bound hardware I/O and waits: stopping Python execution
cannot reliably interrupt an indefinitely blocked device call.

Built-in controller target commands, scans and sweeps abort on an error,
disconnection or shutdown snapshot instead of treating controller failure as
ordinary settling. Plugins implementing their own waits should apply
``core.controller_polling.raise_for_controller_failure`` before accepting a
target snapshot. Pass the selected temperature ``controller_id`` when using
the combined temperature service so that a failed peer does not mask the
selected controller's health. This status check cannot interrupt a native
driver call that has not returned; transports must also enforce I/O deadlines.

Sequence actions run on the engine worker. Create and update Qt widgets on the
GUI thread, using queued Qt signals or the application's service boundaries
for cross-thread requests. Import Qt through ``qtpy`` and signals through
``stoner_measurement.qt_compat``; do not force a particular Qt binding.

Publishing data for other steps
--------------------------------

The detailed reference is :doc:`plugin_outputs`, including all declaration
fields, schema timing, output ordering, inheritance rules and migration steps.

Implement ``declared_outputs()`` to describe trace identities, runtime access
expressions, configured channels and scalar units together. Return a fresh
``PluginOutputs`` containing two ordered mappings. Both mappings use the
existing fully qualified catalogue identifiers:

.. code-block:: python

   from stoner_measurement.plugins import (
       PluginOutputs, ScalarOutput, TraceOutput,
   )

   def declared_outputs(self):
       var = self.instance_name
       return PluginOutputs(
           traces={
               f"{var}:IV": TraceOutput(
                   f"{var}.data['IV']",
                   result_key="IV",
                   schema_factory=self._iv_schema,
               ),
           },
           values={
               f"{var}:Resistance": ScalarOutput(
                   f"{var}.resistance", units="Ω",
               ),
           },
       )

This example assumes the plugin produces ``data['IV']`` and a ``resistance``
attribute. Expressions are evaluated by consumers at runtime, not during
declaration. ``result_key`` identifies an entry in a plugin's result dictionary;
omit it for attribute access, monitor readings and calculated projections.
The trace and scalar mappings may independently use the same catalogue key.
Trace units belong to individual schema columns; scalar units live on each
``ScalarOutput``. Empty scalar units mean unspecified or dimensionless.

Common identities are ``instance:channel`` for acquired/transformed traces and
scalar quantities, and ``instance.data`` for a state scan/sweep's collected
table. Keep output keys stable for a configuration and ensure their expressions
resolve after execution. Do not infer local result keys by parsing identifiers.

Supply ``schema=empty_trace`` or a zero-argument ``schema_factory`` to advertise
complete channels before acquisition. Factories are resolved after the scalar
catalogue has been built, allowing collected scan/sweep tables to describe
selected scalar outputs. For example::

   def _iv_schema(self):
       frame = pd.DataFrame({
           "x": pd.Series(dtype=float),
           "V": pd.Series(dtype=float),
           "R": pd.Series(dtype=float),
       })
       return TraceData(
           frame,
           column_roles={"x": "x", "V": "y", "R": "z"},
           names={"x": "Current", "V": "Voltage", "R": "Resistance"},
           units={"x": "A", "V": "V", "R": "Ω"},
       )

This example assumes ``import pandas as pd`` and
``from stoner_measurement.core.trace_data import TraceData``. Declarations
must use configuration state without hardware access, runtime expression
evaluation or changes to acquired results. Include optional channels only
when enabled. Keep declarations consistent with acquisition metadata and
configured transpose. State scan and sweep bases supply the single collected
table automatically when collection is enabled.

Configuration selectors prefer these schemas to previous results, then fall
back to acquired metadata and finally configured x/y labels. Omit both schema
fields when the columns cannot yet be determined. Configured schemas must be
empty; consumers receive independent metadata snapshots. The
engine publishes the schemas separately as ``_trace_schemas``; ``_traces``
continues to contain runtime access expressions. Schemas are derived rather
than serialised.

Existing plugins remain supported through the legacy methods:

* ``reported_traces()`` returns trace identifiers mapped to access expressions.
* ``configured_trace_data()`` returns configured empty tables by trace identifier.
* ``reported_values()`` returns scalar identifiers mapped to access expressions.
* ``reported_value_units()`` returns scalar units by identifier.

For migrated plugins these methods are derived compatibility views. The trace
``trace_names`` property and transform ``output_names``, ``output_trace_names``
and ``output_value_names`` properties derive from declared result keys.
``PluginOutputs.result_order`` optionally preserves an interleaved result order.
New transforms need not implement the old naming properties.

``BasePlugin.declared_outputs()`` returns ``None`` to select legacy adaptation.
An explicitly empty ``PluginOutputs`` declares no outputs. More-specific legacy
subclass overrides, including calls to ``super().reported_*()``, remain effective.
When one class defines both a unified declaration and a legacy method, the
unified declaration takes precedence during catalogue resolution and a warning
identifies the conflict. Avoid mixing both declaration styles on the same class.
Old transform classification defaults remain unchanged for legacy plugins.

Extend a migrated parent's ``super().declared_outputs()`` and update its typed
mappings. Do not build declarations by calling their own compatibility views.
Catalogue consumers should use ``resolve_outputs(plugin)`` from
``stoner_measurement.core.plugin_outputs`` to apply the shared compatibility
rules, rather than combining hooks independently. The engine resolves each
plugin once per catalogue rebuild, then materialises schemas and emits updates.

The ``_traces`` and ``_values`` catalogues describe steps in the current
sequence, not all installed plugin templates. ``engine.traces_catalog`` and
``engine.values_catalog`` and their change-signal arguments are snapshots.
Use snapshots to populate controls and evaluate the selected expression when
an action needs current data.

If a setting changes reported outputs, configured channels or units, call
``self.sequence_engine.refresh_data_catalogs()`` when attached. Consumers
should use ``bind_trace_catalog_updates`` or ``bind_value_catalog_updates``
from ``stoner_measurement.plugins.trace_catalog_ui`` to scope updates to a
widget's lifetime. Preserve valid selections, handle empty catalogues, and
refresh when a producer changes or is removed. The base
``remap_trace_reference`` handles common trace-key/expression attributes;
override it, calling ``super()``, when storing additional trace references.

Trace and transform result shapes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A trace plugin's ``_measure(parameters)`` returns
``dict[str, TraceData]`` with keys matching ``trace_names``. Acquire each
instrument once per requested acquisition. Do not update ``status``, ``data``
or channel statistics inside ``_measure``: ``measure`` handles those duties.

Each ``TraceData`` is one shared-row table with an ordinary integer DataFrame
index. Independent coordinates are columns carrying the ``x`` role; multiple
simultaneously acquired channels sharing that coordinate belong in columns of
one table. Return separate tables for genuinely different coordinates.
Preserve column roles, names and units through transforms. See
:doc:`trace_data` for constructors and the full data contract.

A transform's ``transform(data)`` returns a mapping with its declared output
names. Classify each stored output through a ``TraceOutput`` or ``ScalarOutput``
with its ``result_key``. Returning a table alone does not publish it as a trace.
Legacy plugins may still declare ``output_trace_names`` and
``output_value_names``. Use the base
``run`` path so input validation, result storage and completion signals remain
consistent. Trace selection can evaluate catalogue expressions inside a
transform with ``required_inputs=[]``; inputs declared there must instead be
supplied in the mapping passed to ``run``.

State scan/sweep bases already collect configured scalar outputs after their
child actions and publish their table as ``instance.data``. Reuse those hooks;
do not build a second collection table or assume a Save child sees the row
that will be collected after it. The execution-order example is in
:doc:`data_workflows`.

Direct ``execute_sequence()`` calls and generated state loops reset iteration
metadata, honour ``clear_on_start`` and ``clear_filter``, and collect after
successful child actions when collection is enabled. The measurement flag and
``collect_filter`` both control collection; children still run at every point.

Monitor subclasses continue to implement ``read()``. The base class wraps
overrides so direct reads, generated actions and timer polls all cache the
last successful result and emit ``data_available`` once. Implementations
should acquire and return readings without updating ``_last_reading`` or
emitting ``data_available`` themselves. Calling ``super().read()`` does not
publish an intermediate result. Failed reads retain the last successful cache
and propagate; timer polling also emits ``read_error``. ``last_reading``
returns a copy and does not query hardware.

After programmatic configuration edits, call ``refresh()`` to update the scan
generator, output catalogues and cached widgets. ``full_refresh()`` also
refreshes member plugins recursively. These operations do not perform
instrument setup or acquisition. Configuration controls that change only
published metadata can still call ``engine.refresh_data_catalogs()`` directly.

Configuration UI and persistence
---------------------------------

``config_widget(parent=None)`` supplies a settings page.
``config_tabs(parent=None)`` supplies ``(title, QWidget)`` pairs. Prefer the
chosen base's tab hooks and caching instead of replacing its identity,
scan/sweep/data, or help pages. When constructing a complete custom tab set,
use ``self._get_cached_config_tabs(builder)`` and preserve the inherited
settings/persistence behavior. See :doc:`plugin_tab_ordering`.

Widgets edit plugin attributes; execution reads those attributes, not a live
widget. Bind pending edits with the usual editing signals so committing
configuration before generation captures them. Tolerate detached instances
and empty data catalogues. Use the shared ``stoner_measurement.ui`` widgets:
``FontAwareTabWidget``/``FontAwareTabBar`` for tabs and ``SISpinBox`` for
physical quantities supporting units or SI prefixes. Keep pages top-packed,
with one bottom stretch and explicit bounds for expanding controls.

Override ``to_json()`` to extend ``super().to_json()`` with JSON-compatible
settings. Override ``_restore_from_json(data)`` to call its superclass and
restore those settings with compatible defaults for older files. The inherited
loader constructs the concrete class named in the saved data, restores
identity and settings, then reapplies machine-only configuration where defined.
Keep device handles, widgets, engine references, acquired arrays and derived
readiness/deferred-setup flags out of the configuration payload.

Round-trip expressions as strings, selected output identities and roles as
configuration, and generator settings through their existing serializers.
Use ``BasePlugin.from_json`` for reconstruction. For a renamed or relocated
class, register an alias for :ref:`legacy-plugin-identifiers`.

``monitor_widget(parent=None)`` optionally exposes a monitoring panel. Its
widget follows GUI ownership rules; it must not acquire an unmanaged second
session or keep polling callbacks connected after destruction.

Generated execution and plotting
---------------------------------

The engine generates instantiation, startup setup, actions and final cleanup.
Usually inherit the action generator. If overriding
``generate_action_code(indent, sub_steps, render_sub_step)``, return Python
source lines with four spaces per indentation level, use the actual
``instance_name``, and render children through the supplied callback. Do not
duplicate whole-sequence setup/cleanup or assume neighbouring steps exist:
Run Selection can generate a script from only this subtree.

Overriding ``execute_sequence`` alone does not change the default transparent
``SequencePlugin`` action generator. A container that changes control flow
must implement generated actions with the same semantics as direct execution.
Use ``validate_sequence_position(sequence_steps)`` for genuine placement
constraints and ``is_loop_container`` for a container that generates a loop.

Plot producers submit portable requests through ``engine.plot_client`` and
negotiate capabilities. Keep renderer objects out of plugin execution code.
Use ``engine.wait_for_plot_ticket`` from workers when completion is required;
do not block the GUI on pending plot tickets. See :doc:`plotting_contracts`
for data ownership, cancellation, completion and surface assembly. The legacy
``engine.plot_widget`` facade is not a requirement for a new renderer.

State targets and readbacks
~~~~~~~~~~~~~~~~~~~~~~~~~~~

A ``StateScanPlugin`` exposes two values in the scan's ``units``. ``value`` is
the set-point yielded by the scan generator. ``readback`` is the snapshot of
the controlled quantity taken at the end of the ramp. Both direct execution
and generated scripts publish the snapshot before running child steps, so a
child expression can use ``scan.readback`` to refer to that point. Accessing
the property uses the snapshot without polling the hardware again.

Implement ``get_state()`` to return the measured controlled quantity, or the
set-point for scans without separate hardware readback. The standard ramp
uses the final ``get_state()`` reading for ``readback``. If settling times out,
the snapshot is the last reading from that wait and ``timed_out`` is true.
When no snapshot is available, ``readback`` falls back to ``value``. The
snapshot resets at the beginning of each scan. Plugin-specific readbacks such
as ``motor_controller.angle`` remain available for live values.

For controller-backed scans, the standard ramp adds the controller's
``estimate_transition_seconds(target)`` to the configured stability timeout
when an estimate is available. This optional service method returns a finite
duration in seconds or ``None`` when an estimate is unavailable. It estimates
remaining travel from the controller's readback after the target has been
commanded. Motor scans pass their move direction, and temperature scans pass
the selected native loop to its owning session. The stability timeout remains
a per-point expression in minutes. The wait checks target status throughout
and can finish early when the controller reports that it has settled.

At code generation the sequence engine reconciles a state plugin's collection
choices with the scalar catalogue before computing trace schemas and
serialising the plugin. Declare outputs through :doc:`plugin_outputs` so
new keys can be selected and missing keys can be removed. Use the same stable
key for an output when its label in the collected table is edited.

``StateSweepPlugin`` exposes the same properties. ``value`` holds the active
target, including the evaluated endpoint of a ramp segment. It is NaN when
the sweep has issued no target, as in a monitor-and-filter sweep. ``readback``
holds the opening sample for the current point and supplies the value in
progress signals. Child steps can use ``axis.readback`` for that sample and
``axis.value`` for the requested target. Controller sweeps reuse cached
readings up to 0.5 seconds old, or use a stricter configured cache limit.
If the opening sample is more than one second old when the child sequence
finishes, collection takes a fresh sample and uses the mean for the row's
sweep coordinate. A closing controller reading updates the shared cache and
can be reused at the next point.

Sweep generators yield ``(index, readback, stage, measure_flag)`` tuples.
Use ``sample_state()`` in a custom sweep generator to capture a value and its
timestamp together. A controller-backed plugin can override
``read_sweep_sample(refresh=False)`` to implement its cache limit and return
the reading and its UTC timestamp. ``refresh=True`` requests a new sample.
Use ``set_sweep_target(target)`` to issue an evaluated target from a custom
generator. It calls the plugin's ``set_target()`` hardware hook, then stores
the target in ``value`` after the command succeeds.

.. _minimal-sequence-plugin-package:

A minimal package for all seven families
----------------------------------------

Each example runs without instruments. Create ``src/my_measurement_extras/``
with an empty ``__init__.py``. Copy the example files below into that
directory, saving ``record_value_plugin.py`` as ``record_value.py`` and keeping
the other filenames. Put this ``pyproject.toml`` in the package root. To
install only a subset, keep the corresponding entry-point lines and files.

.. code-block:: toml

   [build-system]
   requires = ["setuptools>=61"]
   build-backend = "setuptools.build_meta"

   [project]
   name = "my-measurement-extras"
   version = "0.1.0"
   requires-python = ">=3.12"
   dependencies = ["stoner_measurement", "numpy", "qtpy"]

   [tool.setuptools.packages.find]
   where = ["src"]

   [project.entry-points."stoner_measurement.plugins"]
   my_lab_record_value = "my_measurement_extras.record_value:RecordValueCommand"
   my_lab_demo_trace = "my_measurement_extras.demo_trace:DemoTracePlugin"
   my_lab_demo_scan = "my_measurement_extras.demo_scan:DemoScanPlugin"
   my_lab_demo_sweep = "my_measurement_extras.demo_sweep:DemoSweepPlugin"
   my_lab_demo_monitor = "my_measurement_extras.demo_monitor:DemoMonitorPlugin"
   my_lab_demo_mean = "my_measurement_extras.demo_transform:DemoTransformPlugin"
   my_lab_demo_group = "my_measurement_extras.demo_sequence:DemoSequencePlugin"

Declare the application-version range your package actually supports and test
against it. In the environment used to run the application, install with
``python -m pip install -e .``. For the repository's Conda environment this is
``conda run -n stoner_measurement python -m pip install -e .``.
Restart the application to discover the examples.

Command
~~~~~~~

:download:`Record Value <examples/record_value_plugin.py>` evaluates an
expression once per execution, logs the result and publishes a scalar with
configurable units. The **General** tab edits the expression and units, and
both settings survive saving and reopening the sequence.

.. literalinclude:: examples/record_value_plugin.py
   :language: python

Trace
~~~~~

:download:`Demo Trace <examples/demo_trace.py>` returns three fixed samples as
one ``TraceData`` table. The configured schema uses the same column names and
units as the acquisition. The inherited declaration helper applies the
configured transpose and includes statistics when enabled.

.. literalinclude:: examples/demo_trace.py
   :language: python

State scan
~~~~~~~~~~

:download:`Demo Scan <examples/demo_scan.py>` stores each setpoint immediately.
Choose points on the **Scan** tab and nest a **Record Value** step beneath it.
With the scan instance named ``demo_scan``, set the command's expression to
``demo_scan.value`` and its units to ``V`` to log the voltage at each point.
The inherited **Data** tab can collect the command's output after each point
marked for measurement.

.. literalinclude:: examples/demo_scan.py
   :language: python

State sweep
~~~~~~~~~~~

:download:`Demo Sweep <examples/demo_sweep.py>` simulates a continuous voltage
ramp. The inherited **Sweep** tab starts with a segment from 0 to 1 V at
5 V/s. Nest a **Record Value** step with expression ``demo_sweep.readback`` and
units ``V`` to log the sampled voltage as it changes. Use ``demo_sweep`` as
the sweep instance name. The generator polls the simulated state and the
sweep runs its children at each yielded point.

.. literalinclude:: examples/demo_sweep.py
   :language: python

Monitor
~~~~~~~

:download:`Demo Monitor <examples/demo_monitor.py>` returns one simulated
temperature reading. The base class caches it in ``last_reading`` and
publishes the temperature with its units. Running it as a sequence step
performs one read. The example sets ``has_lifecycle`` to ``False`` because it
needs no instrument setup.

.. literalinclude:: examples/demo_monitor.py
   :language: python

Transform
~~~~~~~~~

:download:`Demo Mean Voltage <examples/demo_transform.py>` uses the completed
``Demo Trace`` table. Add a **Demo Trace** step named ``demo_trace`` before
the transform. The transform reads that fixed source from the live namespace
and publishes **Mean Voltage**, which is 2 V for the three example samples.
The inherited ``run({})`` call stores the result in ``data``.

.. literalinclude:: examples/demo_transform.py
   :language: python

Sequence container
~~~~~~~~~~~~~~~~~~

:download:`Demo Group <examples/demo_sequence.py>` logs the start of the group
and then runs the nested steps in order. Try nesting **Demo Trace** followed
by **Demo Mean Voltage**. The generated action emits the same log call as the
direct execution method and delegates child rendering to the base class.

.. literalinclude:: examples/demo_sequence.py
   :language: python

For the renderer extension point, see the independent downloadable example in
:doc:`plot_display_plugins`.

Verification checklist
------------------------

Before distributing a plugin, verify:

* Entry-point metadata loads the class, and construction needs neither
  widgets nor hardware. A clean environment can import the saved class path.
* Two instances keep independent configuration, identity and owned resources.
* Every editable setting survives JSON reconstruction, including defaults for
  older data, without persisting runtime state.
* Generated Python compiles and actually runs through the engine. Test the
  plugin inside loops/branches and as a one-off selected subtree where valid.
* Published keys, units, data shapes and failed-result behavior match the
  declared contract. Downstream Plot Points/Plot Trace/Save can consume them.
* Configured schemas work before acquisition and after changing optional
  channels, units or transpose. Schema builders return empty tables and do not
  evaluate result expressions. Refresh updates any already open selectors.
* Migrated declarations retain existing identifiers and expressions. Legacy
  callers and subclass overrides, including ``super()`` updates, still work.
* Direct and generated state execution agree on clearing, collection filters,
  point metadata and child-action order. Generated Break/Continue still act
  on the intended loop.
* Direct, generated and timer-driven monitor reads update ``last_reading``
  and publish one completed result. Failed reads retain the last successful
  cache; only timer polling converts the error to ``read_error``.
* Owned-resource cleanup works after partial setup, failed configuration,
  repeated connection and stop. Borrowed controller sessions remain open.
* Configuration pages survive selection changes, missing catalogues and
  producer renames/removal, and release signal connections on destruction.
* Supported Qt bindings and rendering backends work in your deployment.
  Fake drivers verify software behavior; they do not establish bench behavior.

Use the repository's managed widget/configuration fixtures when contributing
tests here, following :doc:`contributing`. A coding assistant should identify
the relevant base contract, the closest current implementation, resource
ownership and persistence requirements before writing a new plugin.
