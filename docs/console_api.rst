Console and script reference
=============================

This reference is for experienced users inspecting results or developing Python
measurement scripts. The console on **Script Editor** shares the sequence
engine's live namespace. Examples below assume the named steps are present;
use the downloadable sequences in :doc:`usage` and :doc:`data_workflows`.
For implementing an external plugin, follow :doc:`third_party_plugins`.

Inspecting the active sequence
-------------------------------

The application exposes a live ``sequence`` view, not a snapshot:

.. code-block:: python

   sequence.steps              # nested plugin/(plugin, children) descriptors
   sequence.top_level_plugins  # root instances only
   sequence.plugins            # instances at every depth, in tree order
   [(p.instance_name, p.name) for p in sequence.plugins]

Instances are also bound by their names, for example ``iv_trace`` or
``curve_fit``. The first step may be Details or a command; do not assume
``sequence.plugins[0]`` is an instrument or has a scan generator.

Runtime names and expressions
------------------------------

The namespace contains ``np``/``numpy``, exported NumPy functions, ``log``,
plugin instance variables and the ``_traces``/``_values`` catalogues. A
catalogue maps a selectable identity to an expression rather than containing
the measurement itself. The ``sequence`` view is provided by the application;
a standalone SequenceEngine does not automatically have an editor tree.

.. code-block:: python

   _traces
   _values
   iv_trace.data['Dummy'].df.head()
   iv_trace.log.info("Inspecting the current trace")

Use actual instance names from the active sequence. A result is available only
after its producing step has completed, and a failed measurement/fit may expose
empty data or NaNs. Plot tables and scalar outputs are described in
:doc:`trace_data`.

Editing settings and refreshing controls
-----------------------------------------

Make configuration edits while execution is idle. A direct attribute edit can
affect the next execution without immediately rebuilding its cached widgets.
Use ``plugin.refresh()`` after edits, ``plugin.full_refresh()`` for that
container and its descendants, or ``sequence.full_refresh()`` for the tree.
These refreshes synchronise configuration UI and the engine's output catalogues,
including configured trace channels and units. They do not acquire new data
or connect to or configure instruments.

``refresh()`` updates existing configuration pages only where their widgets
provide a refresh hook; it does not rebuild pages or synchronise every raw
editor automatically. The catalogues are rebuilt before those widgets refresh.
For output identities, units and configured channel schemas, see
:doc:`plugin_outputs`. Their legacy dictionary views remain available in the
console, but catalogue entries can refer to data that have not been acquired.

For the Function Scan Generator in the basic I-V example:

.. code-block:: python

   iv_trace.scan.amplitude = "5e-6"
   iv_trace.scan.num_points = 201
   iv_trace.refresh()

``scan`` is an alias for ``scan_generator`` only when the plugin has one.
Generator properties differ: a function generator has waveform parameters,
a list generator has ``stages``, and a stepped generator has its own stage
definition. Inspect the actual generator rather than assigning generic
``start``/``end`` fields to every type. For the Counter list in the workflow:

.. code-block:: python

   scan.scan.stages = [(0.0, True), (1.0, True), (2.0, True)]
   scan.refresh()

A state sweep uses ``sweep_generator`` instead. Preserve the boolean measurement
flag when editing stages. If settings change reported output names, refresh
data catalogues through the attached engine as described in
:doc:`third_party_plugins`.

Running code and lifecycle readiness
-------------------------------------

Console method calls are real actions on shared objects. They can move hardware
or write files. For a repeatable check with normal setup and cleanup, use
**Run Selection…**; for a modified full script, use **Generate Code** and run
the edited script on Script Editor. See :doc:`sequence_execution`.

After generated cleanup, a lifecycle-managed instance is no longer ready for
arbitrary action calls. Reconnecting begins a new session and may reset
per-run state. In particular, finish an incremental Save before cleanup if it
must retain the original destination; see :doc:`data_workflows`.

.. _script-error-dialog:

Reporting an unexpected script failure
--------------------------------------

If an uncaught exception ends a run from **Measurement** or **Script Editor**,
the **Script failed** dialog shows the exception type and message at the top.
For a generated script, it also names the sequence step when the failing line
can be matched to the tree.

Expand a row on **Frames** to inspect its location and any available source
line. Use **Full traceback** to read the complete Python traceback, including any
exception that led to the one shown at the top. **Copy report** puts that
text and any sequence-step attribution on the clipboard, ready to paste into
a bug report.

.. figure:: _static/screenshots/script-error-dialog.png
   :alt: Script failed dialog showing a voltage reading error above the traceback, with the failing frame expanded and Copy report beside Close.
   :width: 680px

   The **Frames** tab of the error dialog after a simulated voltage reading fails.

Choose **Close** to return to the editor or sequence. The console keeps its
execution messages, including the error. For errors from commands entered
interactively, inspect the console directly.

Reading the generated script
----------------------------

Open a sequence on **Measurement**, choose **Generate Code**, then switch to
**Script Editor**. The Python shows the order in which the configured steps
will run. You can save or edit the script independently. To change the
sequence, edit its tree or step settings and generate the code again.

The script has four parts.

1. **Display and step instances.** The script selects the plot display, then
   binds each enabled step to a Python variable named after its instance in
   the tree. It reuses instances already in the engine's namespace and
   reconstructs missing ones from the configuration embedded in the script.
   Each enabled instance receives a ``start()`` call to prepare for a new run.
   The script relies on the engine for services such as display selection,
   logging and access to other steps' outputs.
2. **Validation and setup.** The script validates enabled steps before
   opening connections. Lifecycle-managed steps normally all connect first,
   then configure, in tree order. If :ref:`Reconfigure <sequence-reconfiguration>`
   delays startup setup for a step, the script still checks ``require_ready()``
   before that step's action runs.
3. **Measurement actions.** Top-level steps run in tree order. Children of a
   scan or sweep run inside its loop. An **If** controls whether its children
   run, and **Run Sequentially** and **Run Parallel** can put children in
   helper functions passed to the container. A trace step typically assigns
   the result of ``measure({})`` to its ``.data`` attribute. Commands such
   as **Save** appear as calls to their named instances.
4. **Cleanup.** The action block's ``finally`` runs when that block exits,
   including when an exception interrupts it. It runs any generated cleanup
   actions and calls ``disconnect()`` on lifecycle-managed steps in reverse
   order.

The following extract is from the downloadable scan-and-save sequence in
:doc:`data_workflows`. The Counter instance ``scan`` contains the simulated
trace ``iv``, fitting and plotting steps, and the incremental Save
``save_live``. The final Save ``save_complete`` is a top-level step.
The ellipses mark omitted lines.

.. code-block:: python

   from stoner_measurement.core.sequence_hooks import sequence_hook_scope as _sequence_hook_scope

   try:
       with _sequence_hook_scope(None, "root"):
           ...  # Details step
           scan.require_ready()
           with scan.sequence_hook_scope():
               ...
               for scan.ix, scan.value, scan.meas_flag, scan.stage in scan.scan_points():
                   with scan.point_hook_scope():
                       wait_for_plot_ready()
                       scan.ramp_to(float(scan.value))
                       ...
                       iv.require_ready()
                       iv.data = iv.measure({})
                       ...  # Fitting, plotting and per-trace Save
                       save_live.require_ready()
                       save_live()

           save_complete.require_ready()
           save_complete()
   finally:
       ...
       iv.disconnect()
       scan.disconnect()

When deferred work runs
~~~~~~~~~~~~~~~~~~~~~~~

``sequence_hook_scope`` is a context manager that gives steps a place to
queue work for later in the same run. The outer
``_sequence_hook_scope(None, "root")`` covers the whole action block and
handles work that has no nearer matching scope. A container's
``sequence_hook_scope()`` handles end-of-sequence work for that invocation.
In the example, the scan's scope finishes after the last point and before
``save_complete()``. A scan or sweep also opens a fresh
``point_hook_scope()`` for end-of-iteration work at each point.

On normal exit from a point, the scope first collects the row if collection
is enabled and the point passes its collection conditions. It then runs
deferred work in queue order. In the example, ``save_live()`` requests an
incremental write of ``scan.data`` from inside the loop. The write waits
until the point scope exits, so it can include the row just collected.
``save_complete()`` runs after the loop and sees the completed table.

**Break If** and **Continue If** leave the point scope normally, so work
already queued can finish. Use **Skip Collection** before either command
when the current point should be excluded. If an exception or cancellation
unwinds a scope, it discards its pending work, and the script's cleanup
still runs. When editing the generated code, keep operations within the
corresponding scope to preserve when they run relative to collection and
cleanup.

Selecting a plot display
-------------------------

The application injects a display-selection helper:

.. code-block:: python

   select_display_plugin('polar')

Selecting the current display preserves it. A different selection is dispatched
to the GUI and can clear incompatible plotted state; acquired tables remain
available. An unavailable requested display raises an error. Generated scripts
use this helper before plugin setup to select the sequence's preferred display.
Use :doc:`plot_displays` for coordinate forms and user controls, and
:doc:`plotting_contracts` for direct producer requests.

.. _temperature-console:

Temperature controller scripting
---------------------------------

The shared controller service is separate from the sequence engine. Obtain it
explicitly; ``engine`` is not an automatically injected controller variable:

.. code-block:: python

   from stoner_measurement.temperature_control.engine import TemperatureControllerEngine
   from stoner_measurement.temperature_control import LoopRef, ChannelRef

   temperature = TemperatureControllerEngine.instance()
   temperature.set_setpoint(1, 300.0)  # primary controller, native loop 1
   temperature.set_setpoint(LoopRef('secondary', 1), 275.0)
   temperature.set_input_channel(
       LoopRef('secondary', 1), ChannelRef('secondary', 'B')
   )
   state = temperature.get_engine_state()
   state.all_readings[ChannelRef('secondary', 'A')].value
   state.loop_values('setpoints')[LoopRef('secondary', 1)]
   seconds = temperature.estimate_transition_seconds(280.0, loop=LoopRef('secondary', 1))

These examples require the corresponding connected controllers and supported
channels. ``temperature.controller('secondary')`` exposes controller-local
settings. Legacy integer-keyed state dictionaries and ``state.readings`` remain
primary views; ``state.secondary`` contains the secondary snapshot.
``cache_ages`` and ``controller_statuses`` distinguish freshness and status.

The estimate uses the latest reading from the loop's control sensor, the active
ramp rate, and any per-zone rates encountered on the way to the target. It
returns seconds or ``None`` if the estimate is unavailable. A temperature scan
adds the estimate to its **Stability timeout** for each point.

For step attributes and console examples, see the
:doc:`Temperature Control commands </_generated/sequence_commands/group-temperature-control>`.
For connection, stability and migration controls, see
:doc:`temperature_controllers`.
