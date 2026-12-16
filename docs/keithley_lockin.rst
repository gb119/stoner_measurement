6221/lock-in trace setup
========================

See :doc:`6221/Lockins Trace </_generated/sequence_commands/plugin-k6221_multi_sr830>`
for source, instrument and output settings. Use :doc:`keithley_triggers` for
the AC reference connection between the source and lock-ins.

Source and common settings
--------------------------

.. figure:: _static/screenshots/keithley-lockin-settings.png
   :alt: Dark 6221/lock-in Source and Common page showing the scan parameter, sine source settings, time constant and sensitivity controls.
   :width: 100%

   Source setup and settings shared by the lock-ins.

In **Settings → Source & Common**, use **Phase-marker phase** to set the
angle in the sine cycle at which the 6221 emits a pulse on the selected
**Phase-marker line**. Enter a value from 0° to 360°. The default is 180°.
The plugin applies both settings before starting the waveform.

**Source range** offers three policies:

* **Auto** lets the 6221 choose a range for each setting. At each scan point,
  the plugin stops and re-arms the waveform, then waits for the read cooldown
  after restarting the output.
* **Best Fixed** chooses the smallest range that covers the startup waveform
  and every scan point. For a sine wave, the peak absolute current is the
  amplitude plus the magnitude of the DC offset.
* **Fixed** holds the range selected in **Fixed range**. Configuration rejects
  a scan whose peak current exceeds the selected range's capacity.

In **Settings → Lock-ins**, each instrument has its own **Auto-ranging**
checkbox, **Low ratio**, **High ratio**, **Min. range**, and **Max. range**.
The ratios are fractions of the current full-scale sensitivity. The minimum
and maximum default to the extremes supported by that model and input.

**Sensitivity** sets the starting range at configuration. Choose a numeric
range and tick **Auto-ranging** when you want the plugin to start on that
range and adjust it during acquisition. **Sensitivity → Auto** normally uses
the instrument's auto gain at configuration. With **Auto-ranging** enabled,
configuration skips instrument auto gain and starts at the largest allowed
range when the harmonic is above 1 or the range bounds restrict the available
ranges. Each Reconfigure uses the starting setting again.
The settings panel warns about overload when startup sensitivity is **Auto**,
the harmonic is above 1, and **Auto-ranging** is off.

With **Auto-ranging** enabled, configuration adjusts the range once the
startup waveform and filters have settled, before calculating automatic
offsets. A nonzero manual offset keeps the selected starting range.

Before recording a point, the plugin compares the lock-in magnitude (R)
with its full-scale sensitivity. It steps to the next larger range above the
high ratio or when the lock-in reports overload. It steps down below the low
ratio when there is no overload. Both adjustments stay within the
configured bounds. After each change it waits for five time constants or the
configured read cooldown, whichever is longer. If an SR830 overload prompted
the change, it then clears the latched status and waits 100 ms for fresh
status before reading again. The 7265 reports live status on its next reading.
If adjacent ranges straddle both ratios, the plugin records the reading on the
larger range.
Lock-ins with a fixed sensitivity or nonzero output offsets keep their range
during the trace.

**Create resistance-derived channels** is enabled by default for new traces.

Averaging repeated readings
---------------------------

To average at a fixed waveform setting, repeat the same value in the list
scan and keep the other waveform settings fixed. Each row queries the lock-in
and records one value per channel. On the **Scan** tab, **Report channel
average and standard error outputs** publishes one arithmetic mean per channel
across the trace.
For example, ``measure.Sample.X`` is the mean and ``measure.Sample.X.sem``
is its standard error. Resistance-derived channels use the same naming
pattern, such as ``measure.Sample.X.resistance.sem`` in ohms.

Both calculations skip NaNs. The standard error needs at least two readings
and assumes independent samples. Short read cooldowns relative to the lock-in
filter settling time can correlate successive readings and underestimate the
uncertainty. Phase (THETA) uses the recorded degrees directly, so these
statistics can be misleading when the phase crosses the angular wrap.

Per-instrument settings
-----------------------

.. figure:: _static/screenshots/keithley-lockin-detail.png
   :alt: Dark Lock-ins table showing per-instrument model, resource, selected outputs, sensitivity, harmonic and phase settings.
   :width: 100%

   The per-instrument configuration table. Add further lock-ins as columns.

Give each instrument a meaningful label so that you can identify its channels
when plotting or saving the result. See :doc:`data_workflows` for that workflow.

For the SR830, configuration with **Reset Lockin** disabled removes expansion
before clearing the existing X, Y and R output offsets. It waits for the
outputs to settle and for overload to clear, then applies the configured
offsets at unity gain before applying the configured expand factor.
**Run auto-offset** does this for the selected outputs and restores their
previous expand factors after finding the new offsets.

The plugin waits for reset completion before programming the lock-in. It
allows the output filters to settle before automatic gain, phase or offset.
On the SR830, the active time constant and slope determine the settling time.
