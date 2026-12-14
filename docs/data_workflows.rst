Collecting, fitting and saving data
===================================

This walkthrough extends the basic measurement in :doc:`usage` with a scan,
selected scalar outputs, filtering, curve fitting, live plots, and data files.
The same data-selection and saving controls are available for state sweeps.
It is a guided user workflow. For the result schema use :doc:`trace_data`, for
execution/reconfiguration use :doc:`sequence_execution`, and for implementing
new steps use :doc:`third_party_plugins`.

A complete example
------------------

Download :download:`the scan, fit and save example <examples/scan_fit_save.json>`
and load it with **File → Open Sequence…** on the **Measurement** tab.
Custom toolbar buttons can also load predefined sequences: if your installation
has a button for this workflow, clicking it opens the configured sequence.
Such buttons are configured locally and may differ between installations.

The downloadable example uses a hardware-free **Counter** scan with six values,
0 through 5, and the **Dummy** I-V trace. The simulated critical current changes
with the scan value. It follows the acquisition/filter/fit/plot/save pattern of
a field or temperature experiment without requiring a controller connection.
The required **User**, **Sample**, and **Project** fields are already filled in
with demonstration values.

The sequence tree is organised as follows:

.. code-block:: text

    details
    scan (Counter)
        iv (Dummy)
        filter_ (Window Filter)
        curve_fit (Curve Fit)
        plot_raw (Plot Trace)
        plot_filtered (Plot Trace)
        plot_fit (Plot Trace)
        plot_points (Plot Points)
        save_traces (Save)
        save_live (Save)
    save_complete (Save)

Each scan point acquires a trace, processes it, fits the model, plots the
current results, and executes the child Save steps. The scan then appends its
collected row. After all six points, ``save_complete`` writes the finished
scan table. Choose a default data directory in **Edit → Preferences…** before
running: this example writes into a ``guide`` subdirectory there.

.. figure:: _static/screenshots/data-workflow.png
   :alt: Dark-mode scan workflow with acquisition, filtering, fitting, plotting and saving steps, completed trace and parameter plots, and selected scan-data outputs.
   :width: 100%

   Completed example with six fitted-parameter points. The last I-V trace and
   fit use the bottom/left axes; the parameter points use the top and extra
   right-side axes.

.. _manually-started-ramp:

Waiting for a manually started ramp
-----------------------------------

On a state sweep's **Sweep** tab, select **Monitor And Filter Sweep Generator**.
For a passive temperature sweep, add a **Temperature Monitor** named ``temp``
and enable stability reporting for primary control loop 1. Configure the
generator as follows.

.. list-table::
   :header-rows: 1

   * - Setting
     - Expression
   * - **Start condition**
     - ``temp.stable_1 == 0``
   * - **Termination condition**
     - ``temp.stable_1 == 1``

Run the sequence, then start the temperature ramp manually. While the temperature
is initially stable, child steps run with the measurement flag false and can
update values used by the start condition. The sweep collects no rows during
this wait. Once the monitor reports that the temperature is unstable, threshold
and timeout triggers are enabled for the rest of the sweep. The measurement
timeout counts from that point, and the sweep finishes when the monitor reports
stability again. Leave **Start condition** blank to enable the triggers and
termination check immediately. If both conditions are set, they must use
different expressions. Matching expressions show a warning in the editor and
prevent the sweep from running.

Choosing what a scan or sweep collects
--------------------------------------

Select the parent scan or sweep and open its **Data** tab. **Collect data** is
enabled by default on new steps. Clear the checkbox to skip collecting a table
of scalar readings for that step.

1. Use the **Include** checkboxes in **Collected outputs** to choose which
   readings to retain. Add measurement and processing steps first so their
   outputs appear. Code generation refreshes the list automatically. Use
   **Refresh output list** to see changes before generating code. New outputs
   start with **Include** checked, and unavailable outputs are removed. See
   :ref:`state-scans-and-sweeps` for timing and collection behaviour.
2. Set each included output's **Role**. In this example, collect
   ``curve_fit:Ic``, ``curve_fit:Rn`` and their ``_err`` uncertainties.
   ``scan:Value`` is selected as the independent variable.
   Optionally enter a **Label** to use as its dataframe column header and
   trace channel name. Leave it blank to retain the output name (or the
   standard ``x`` column for an independent variable). Labels must be unique
   and must not use the bookkeeping names ``iteration``, ``stage`` or ``state``.
3. Keep **Clear on start** enabled for a fresh table on each execution of the
   scan. Disable it only when you intend to accumulate successive executions.

This is the parent state scan/sweep's Data tab. A trace plugin's **Scan** tab
instead chooses the points within one acquired trace. To collect a trace's
scalar statistics, enable **Report channel average and standard deviation
outputs** on that trace's Scan tab, then select the new mean/std outputs in
the parent's Data table. Monitor readings and fitted parameters can be
selected from the same catalogue.

.. figure:: _static/screenshots/scan-data.png
   :alt: Scan Data tab with collection and clear-on-start enabled, measurement and clear filters, and an Include/Output/Role table selecting Ic, Rn, their uncertainties and scan Value.
   :width: 520px

   Select numerical outputs independently of what is plotted or saved.
   The unchecked ``scan:Index`` output is excluded from the selected readings.

.. list-table:: Roles in the collected table
   :header-rows: 1
   :widths: 15 85

   * - Role
     - Meaning
   * - ``x``
     - Independent coordinate. Only one selected readback can have this role.
   * - ``y``
     - Dependent measurement or fitted parameter.
   * - ``z``
     - Secondary measurement that can be selected as Z in an XYZ plot.
   * - ``d``
     - X-coordinate uncertainty.
   * - ``e``
     - Y-coordinate uncertainty.
   * - ``f``
     - Z-coordinate uncertainty.
   * - ``p``
     - Phi (φ) angular coordinate.
   * - ``q``
     - Theta (θ) angular coordinate.
   * - ``r``
     - Radial coordinate.
   * - ``-``
     - Default role. The output is retained as an auxiliary column.

The **Include** checkbox determines whether a reading is collected. The
sequence file records role choices that differ from ``-``. Selecting
**Use all catalogue outputs** selects all available outputs and assigns
automatic roles. Adjust the individual rows when you want a smaller table
or explicit roles.

Bind the collected columns in the plot command's coordinate controls. For
example, choose the relevant angular column and radius for a 2D Polar plot.
Drawing uncertainty bars requires support from the selected display.

By default the commanded scan/sweep value supplies ``x``. Assigning ``x`` to
a readback instead uses that measured value and retains the commanded value
in a separate ``state`` column. The table also includes ``iteration`` and
``stage`` bookkeeping columns. It is available directly as ``scan.data`` in
the trace selectors for plotting and saving; no conversion step is needed.

**Collect filter** is a Python condition applied in addition to the point's
measurement flag. The default ``scan.meas_flag`` collects measurement points,
not travel-only points. **Clear filter** controls whether a requested clear
actually clears the table; its default is ``True``. Replace ``scan`` in these
expressions with your own step's instance name. Selecting outputs does not
execute their producers: place the measurement and fitting steps inside the
scan/sweep so their results are current when the row is collected.

Filtering and fitting a trace
-----------------------------

Place **Window Filter** after the acquiring trace. On its **Data** tab choose
``iv:Dummy`` and the voltage column. On **Window**, select the window type and
length. The example uses a symmetric nine-point ``hann`` window with
**Normalise kernel** enabled, giving a weighted local average without changing
the overall signal scale. Compare the filtered and raw traces when choosing
the length: smoothing can also change narrow features.

.. figure:: _static/screenshots/filter-window.png
   :alt: Window Filter settings using a nine-point Hann window with symmetric window and kernel normalisation enabled.
   :width: 100%

   The filtered trace is published as ``filter_:filtered``. The raw ``iv:Dummy``
   trace remains available for comparison and saving.

Place **Curve Fit** after the filter. On its **Data** tab choose
``filter_:filtered`` and the column to fit. On **Fit Function**, define a
``fit(x, p1, p2, ...)`` function or load one from the fitting function library.
The argument after ``x`` names each fitted parameter. An optional ``p0(x, y)``
function computes the starting values; otherwise use the **Initial** row on
the **Parameters** tab. The example fits ``Ic`` and ``Rn``:

.. code-block:: python

    def fit(I, Ic, Rn):
        voltage = Rn * np.sign(I) * np.sqrt(np.abs(I**2 - Ic**2))
        return np.where(np.abs(I) < Ic, 0.0, voltage)

    def p0(I, V):
        return 1e-6, 100.0

.. figure:: _static/screenshots/fit-function.png
   :alt: Curve Fit function editor defining the RSJ current-voltage model with Ic and Rn parameters and an optional p0 initial-estimate function.
   :width: 100%

   NumPy is available as ``np`` in the fit function's runtime namespace.

On **Parameters**, set lower and upper bounds and inspect **Initial used**
and **Fitted** after a run. With ``p0`` defined, **Initial used** shows the
values it returned. **Calculate initial parameter trace** and
**Calculate best fit trace** make comparison traces available to Plot Trace.

.. figure:: _static/screenshots/fit-parameters.png
   :alt: Curve Fit parameter table showing Ic and Rn bounds, initial values used, and fitted results with uncertainties.
   :width: 100%

   Values are from the last acquisition; they change across the scan.

Fitted scalar outputs such as ``curve_fit:Ic`` and ``curve_fit:Ic_err`` appear
in the value selectors and collection table. Trace outputs include
``curve_fit:initial_fit`` and ``curve_fit:best_fit`` when enabled. A failed fit
is logged and produces NaN results, so check the fitted values and messages
before interpreting the plotted parameters.

Evaluate Expression
-------------------

Add **Evaluate Expression** from **Sequence Execution** to calculate a value
from earlier steps or current sequence variables. In **General**, enter a Python
expression such as ``np.abs(curve_fit.Ic)`` to take the magnitude of a fitted
parameter. The expression is evaluated each time the step runs, including on
each visit inside a loop.

The result is available to later expressions as ``evaluate_expression.value``
when the step has its default instance name. For numeric results, select
``evaluate_expression:Value`` in Plot Points or in the collection table of an
enclosing scan or sweep.

Plot Points and Plot Trace
--------------------------

.. list-table:: Choosing the plotting command
   :header-rows: 1
   :widths: 25 40 35

   * - Command
     - Input
     - Behaviour
   * - **Plot Trace**
     - An acquired trace, transformed trace, fitted curve, or collected table.
     - Displays the table's arrays; later calls update the same named series.
   * - **Plot Points**
     - Current scalar outputs, such as scan value and fitted parameters.
     - Appends one point per configured series each time the command executes.

The example's three Plot Trace commands display ``iv:Dummy``,
``filter_:filtered``, and ``curve_fit:best_fit``. These show the current
acquisition as the scan progresses. To display the completed collected table,
add a Plot Trace after the parent scan and select ``scan.data`` and its desired
column instead.

Place **Plot Points** inside the scan, after **Curve Fit**, so it appends the
parameters from the current acquisition. Choose **XY** as **Plot form**,
``scan:Value`` as **X value**, and add Y series for ``curve_fit:Ic`` and
``curve_fit:Rn``. Set their labels, colours and point styles in the series
table. **Add Y series** adds another scalar output to the same command.

For symmetric error bars in XY, choose an optional **X uncertainty** and
a **Y uncertainty** for each Y series in **Plot Points**. In **Plot Trace**
**Advanced mode**, choose **X uncertainty** and **Y uncertainty** channels
or enter expressions. An expression can supply one uncertainty per sample
or a constant for the entire channel. Use the same units as the plotted data.

.. figure:: _static/screenshots/plot-points.png
   :alt: Plot Points XY configuration with scan Value on the top axis and two Y series, Ic and Rn, assigned separate axes, colours and point symbols.
   :width: 520px

   Separate axes let parameters with different units and scales share a plot.
   This example uses ``top`` for the scan coordinate and ``Ic``/``Rn`` for the
   additional Y axes, leaving bottom/left for the I-V traces.

Plotting and data collection are independent. Plot Points draws scalar
readings; enabling **Collect data** retains those readings in a table that
Save can write. Saving selects the underlying trace tables, not a screenshot
of the plot.

Inspecting and replotting acquired traces
-----------------------------------------

Open **View → Show Data Manager** after acquiring data. Each trace tab shows
the acquired dataframe, with the trace's channel names and units in the column
headers. The **All Traces** tab shows each trace's size and lets you select
several traces for export.

On a trace tab, choose **Plot Trace…** from the toolbar or **Trace** menu.
Select the columns for **X data** and **Y data**, then choose the display axes
and optional title, colour, line and point settings. The initial selections
follow the trace's X and primary Y roles. Associated uncertainties follow the
channels when you swap them. Use the Cartesian XY display for this workflow.

Click **Send to Plot Window** to add a series to the main Measurement plot.
The Data Manager hides while the plot dialog is open, so you can move the
dialog aside and use the Measurement plot. The dialog stays open so you can
try another pair of columns from the same snapshot. Close it to return to the
same trace tab in the Data Manager, or reopen it to use newly acquired rows.

Choose **Save as TDI Format 2.0…** or **Save as NeXus/HDF5…** from the toolbar
or **File** menu. The active trace tab saves that trace. On **All Traces**,
the same actions save the checked traces together. Exports use the most recent
available data and write the file in the background.

Saving complete traces
----------------------

Add **Save** after the steps that produce the required traces. Select the
trace checkboxes, a **File format**, and a **Path expression**. Leave
**Save incrementally** off for a complete snapshot on each execution.

.. figure:: _static/screenshots/save-traces.png
   :alt: Save configuration with raw, filtered and best-fit traces selected, incremental saving off, never-overwrite enabled, and a filename containing the scan iteration index.
   :width: 520px

   ``save_traces`` writes the raw, filtered and best-fit I-V columns together
   in one file per scan point. The collected scan table is unchecked here.

The expression ``f'guide/trace_{scan.ix:03d}.txt'`` gives
``trace_000.txt``, ``trace_001.txt``, and so on. For a fixed filename, use a
quoted string such as ``'guide/results.txt'``. Relative paths use the default
data directory from Preferences; parent directories are created as needed.
Keep **Never overwrite** enabled to add a numeric suffix when a destination
already exists.

For an overnight sequence, run **Details** before the scan and use a path
expression such as ``f'{details.startdate}/trace_{scan.ix:03d}.txt'``. The
folder uses the local date when Details ran, in ``YYYYMMDD`` form, even for
files saved after midnight.

**TDI Format 2.0** saves tab-delimited numerical columns and a metadata
snapshot, including the sequence configuration and evaluated outputs.
**NeXus/HDF5** uses ``h5py``, which is declared in the application dependencies;
the selector marks that writer unavailable if the module cannot be imported.
Use separate Save steps for full acquisition traces and the collected scan
table so their different row counts remain easy to interpret.

Saving a growing scan or sweep table
------------------------------------

Inside the scan/sweep, add another Save step after acquisition and processing.
Select only ``scan.data``, enable **Save incrementally**, and choose a stable
path such as ``'guide/scan_live.txt'``. Each execution updates the same file
with newly available rows. A path that changes on every iteration creates
separate destinations instead of one growing file.

.. figure:: _static/screenshots/save-incremental.png
   :alt: Incremental Save configuration with a fixed scan_live.txt path, never-overwrite and save-incrementally enabled, and only scan.data selected.
   :width: 520px

   The incremental command remembers its chosen destination for the current
   run, including any suffix selected to avoid overwriting an older file.

An incremental Save that selects an enclosing scan or sweep table runs at
the end of the innermost enclosing loop's point, after automatic collection.
The six-point example therefore writes all six rows to ``scan_live.txt``.
For an outer loop's current row, place Save in the outer loop body outside
the inner loop. The example's ``save_complete`` also writes a complete
snapshot to ``'guide/scan_complete.txt'`` after the scan.

An **If** around incremental Save batches writes. The next execution writes
all unsaved rows available at that point. Use **Skip Collection** inside a
conditional child to exclude a point from the table itself. To retain a
reading for every point between batches, include its reported scalar output
in the parent's **Data** tab and save the collected table. A separate trace
selected alongside that loop's collected table contributes its last sample
captured at the Save step to the current point's row. Earlier rows with no
captured reading have NaN in those columns. Save complete traces separately
to retain every sample in repeated acquisitions.

For other incremental exports, the longest selected table determines which
rows are available. Shorter columns use their value at the row index while
available and their last value beyond that point. Empty columns supply NaN.

For a one-off check, use **Run Selection…** or :kbd:`Shift+F5` on the parent
scan so its acquisition, processing, plotting and Save children are included.
The following ``save_complete`` step is outside that selection: select it too
if you want the final complete snapshot. See :ref:`running-selected-steps`.
