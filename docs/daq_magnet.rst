DAQ magnet control
==================

The DAQ magnet provider controls an externally regulated, single-axis supply.
Its panel, steps and displays borrow the same service. Closing the panel
leaves it running. **Stop Ramp** requests an operation stop. **Make Safe**
ramps to the configured safe field and checks the readback.

Enable the controller
---------------------

Open **Preferences → Features** and select **Enable DAQ magnet**. The bundled
feature is available on a fresh installation. It uses the simulator until you
configure a hardware profile. Save Preferences and restart Stoner. Open the
**DAQ magnet** panel from **Engines** or its toolbar button. The simulator
allocates no NI tasks.

Select the instance in each step's settings. **DAQ Set Field** can wait for settling.
**DAQ Field Scan** starts children only after a fresh settled reading. Its
explicit skip option records recoverable timeouts under ``skipped_points``.
**DAQ Field Monitor** returns NaN for stale or missing readings.

Sweep data and timing
---------------------

**DAQ Field Sweep** takes multisegment targets in T and rates in T/s. The
worker advances the finite waveform independently of nested measurements.
Transit segments skip the children. Collected points use the mean of field
samples within the child's host-time acquisition window. Short windows can
use a fresh opening sample. Cross-segment and unmatched windows retain their
association status and a NaN field coordinate.

The ``field_samples`` trace retains measured field, demand, supply telemetry,
programming-voltage feedback, UTC and host monotonic timestamps, sample index,
segment, clock and operation ID. Hardware determines sample spacing. The
monotonic anchor is recorded near software start. Use a verified clock
mapping or trigger identity to correlate exposures that require hardware-level
timing.

Hardware profile and commissioning
----------------------------------

Choose **Configure…** on the DAQ magnet row in **Preferences → Features** and
select **NI-DAQmx**. The editor discovers physical channels, global virtual
channels, saved NI MAX tasks and scales. Use **Refresh NI MAX** after making
changes in MAX.

In **Channels**, select the programming output and a separate programming
voltage readback. Select a field input for a Hall sensor or other magnetometer.
The optional supply current and voltage inputs report telemetry in A and V.
A calibrated current readback can supply a labelled field estimate using either
the **NI MAX supply-to-field scale** in **Limits** or the manual coil-current
conversion.

For each analogue signal, choose a physical channel, a global virtual channel,
or an individual voltage channel from a MAX saved task. Stoner reads the MAX
channel definition and any attached scale. It creates its own finite, clocked
tasks using the configured voltage limits and timing. Set an explicit scale to
override the attached scale. Select the terminal configuration for a physical
AI or inherit it from a MAX channel.

Use a volt-to-tesla scale for the field sensor, a volt-to-amp scale for current
readback, and volt-to-volt scales for voltage readbacks. The programming output
scale can map DAQ volts directly to tesla, or to amperes or volts according to
the selected **Supply programming mode**. For the latter case, **Limits** also
provides the supply-to-field calibration. Stoner reads linear, range, table,
and polynomial NI scales and validates that output conversions are invertible
over the configured range. It retains raw voltage values for limit checks and
verifies the held output in volts. Existing manual linear calibrations remain
available. Use an identity manual gain and offset with a named AI scale.

Enter the field limits, safe field, ramp and sample rates, and settling and
feedback limits for the rig. The optional **AI sample clock** selects a verified
clock route. Set the calibration revision and confirm commissioning on the
**General** tab after verifying the physical setup. You can save the settings
while commissioning is pending and enable the feature after confirmation.

On Stop, the worker aborts the task and verifies the resulting held voltage.
An uncertain output blocks further moves until **Verify Output** succeeds.
Commission completion, Stop, Make Safe, disconnect and recovery on the actual
supply with its independent hardware protection. Measure time to task abort
and time to confirmed output separately. Stopped AO behaviour depends on the
device. See the `NI stopped-task behaviour note
<https://knowledge.ni.com/KnowledgeArticleDetails?id=kA00Z000000g05ZSAQ&l=en-US>`_.

The **Reversal** tab configures an optional reversing unit using physical
digital lines. It requires position feedback, hardware permission and calibrated
coil current. Set the switching current and confirmation timeout. For separate
pulse directions, also select the negative output and set the pulse duration.
The service checks
zero programming output, field, current and permission before switching.
Bench-test the reversing unit and its interlocks before enabling it.

The service reserves DAQ channels and timing resources while it owns the
output. DAQmx Set, Point Scan and Trace steps participate in the same
process-local reservations. Use a verified nonconflicting acquisition task,
such as one on a separate device, during a field sweep.
