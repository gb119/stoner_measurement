Sequence execution reference
=============================

This page is for users arranging and debugging measurement sequences. Begin
with :doc:`usage` for adding steps and :doc:`data_workflows` for acquisition,
fitting and saving. See :doc:`sequence_commands` for individual step settings
and :doc:`third_party_plugins` for lifecycle and generation contracts.

The execution model
--------------------

The application generates Python from the sequence tree. It reconstructs or
reuses step instances, performs startup setup for lifecycle-managed steps,
runs actions in tree order, and executes cleanup when the action block exits.
Container steps define when their children run: a scan or sweep repeats them,
and a condition runs them only when its condition permits.

Expressions refer to instance names in a shared namespace. Configure an
upstream acquisition or fit before a downstream step that needs its result.
An output shown in a selector is not necessarily a completed reading.
**Generate Code** and the **Script Editor** show the actual ordering; editing
the Python script does not rewrite the sequence tree.

One-off checks and execution controls
-------------------------------------

**Run** (:kbd:`F5`) runs the sequence on Measurement and the active Python
script on Script Editor. **Pause** (:kbd:`F7`) pauses/resumes execution and
**Stop** (:kbd:`F6`) requests cancellation. A blocking instrument operation
may take until its configured timeout to return.

**Run Selection…** (:kbd:`Shift+F5`) generates a temporary script from selected
roots in sequence order. A selected container includes its whole subtree;
children whose ancestor is selected are not added twice. A child selected
alone does not acquire its unselected parent's setup or loop context. See
:ref:`running-selected-steps` for the screenshot and temporary-script handling.

.. _sequence-reconfiguration:

Reconnecting and applying settings at a chosen step
---------------------------------------------------

Use :doc:`Reconfigure </_generated/sequence_commands/plugin-reconfigure>` to
apply different settings to the same instrument at different points in the
sequence::

    Reconfigure (select measurement_a)
    measurement_a
    Reconfigure (select measurement_b)
    measurement_b

Leave startup suppression enabled on both commands. Put another Reconfigure
before returning to ``measurement_a`` so its settings are applied again.
In a conditional sequence, make sure every path that uses an instance reaches
its setup step first.

Shared controller sessions remain owned by their controller services. A
Reconfigure selection is not a mechanism for another instance to close a
borrowed service's sessions. See the relevant controller reference for rig
connection settings.

.. _state-scans-and-sweeps:

State scans and sweeps
----------------------

Motor, magnet and temperature **scans** move to one target at a time. At each
point the wait allows the engine's estimated transition time plus the
**Stability timeout** from **Settings**. A numeric timeout or a per-point
expression gives the extra allowance in minutes. The scan continues as soon
as the controller reports that the point has reached its completion condition.
If an estimate is unavailable, the configured timeout is the full allowance.

The motor estimate uses the selected travel direction and configured velocity.
The magnet estimate uses the measured field and active ramp rate. The
temperature estimate starts from the selected loop's latest control sensor
reading and uses the active ramp rate. In Zone mode, controllers with
per-zone ramp rates use the programmed rate for each zone they enter. The
temperature scan's **Skip unstable points** option skips the child steps and
collection when the combined wait expires.

A **sweep** samples while the state changes. For a passive sweep, choose
**Monitor And Filter Sweep Generator**. Its optional **Start condition**
keeps the measurement flag false while child steps run and update their
outputs. Once the expression becomes true, measurement triggers are enabled
for the rest of that run. The measurement timeout starts at that point, and
the **Termination condition** is checked at each poll before checking the
measurement triggers. Leave **Start condition** blank to use the triggers and
termination check from the first poll. Matching conditions raise a
configuration error. See :ref:`manually-started-ramp` for a temperature example.

Output choices at code generation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

When the application generates code for a scan or sweep, it refreshes the
step's **Data** tab and the collection settings written into the script.
**Refresh output list** applies the same update on demand. Newly available
outputs start with **Include** checked. Outputs that have gone away are removed
from the selection together with their labels and roles. Outputs that are
still available retain their existing choices.

Older sequence files with a saved subset use the first available catalogue as
their starting point. Existing choices are preserved on that first refresh.
When the selected columns change, use **Clear on start** for the next run so
the new rows have the updated table layout.

Collecting and saving inside loops
-----------------------------------

At the end of a scan or sweep point, collection runs before deferred actions.
This still happens when Break If or Continue If skips the rest of the point.
Place :doc:`Skip Collection </_generated/sequence_commands/plugin-skip_collection>`
before either step if the current point should be excluded. An **If** around
:doc:`Save </_generated/sequence_commands/plugin-save>` controls when accumulated
rows are written. See :doc:`data_workflows` for a worked example.

Sequence files, scripts and result provenance
---------------------------------------------

**New**, **Open**, **Save** and **Save As** apply to the active main tab:
Measurement stores the editable sequence as JSON; Script Editor stores Python.
Saving either document does not write acquired measurement tables. Use a Save
sequence command for those results, as described in :doc:`data_workflows`.

To recover the procedure from an earlier result, choose **File → Import
Sequence from Data…** and select a saved tab-delimited TDI text file or NeXus
HDF5 file containing sequence metadata. The application reconstructs the step
tree and configuration in a new, unsaved sequence document. Review the rig's
connection settings and save the sequence before adapting or running it.
This imports the procedure, rather than loading the file's readings into each
step's runtime outputs. Files lacking the required metadata cannot reconstruct
a sequence; external plugin classes must still be importable.

Inspecting failures
--------------------

When an uncaught exception ends a run, **Script failed** shows the exception
message and, where available, the sequence step. Expand the traceback frames
to locate the error, or choose **Copy report** to share the complete diagnostic.
See :ref:`script-error-dialog` for details.

Use the status bar, Log Viewer and script console to inspect the events
leading up to the failure. While idle, use the console to check expression
values and output availability. Some numerical processing steps deliberately
log a failed result and publish NaNs so the sequence can continue. Check the
fit outputs or log to confirm that a fit succeeded. See :doc:`console_api`
for inspection and refresh commands.
