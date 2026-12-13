DAQ magnet control
==================

The DAQ magnet provider controls an externally regulated, single-axis supply.
Its panel, steps and displays borrow the same service. Closing the panel
leaves it running. **Stop Ramp** requests an operation stop. **Make Safe**
ramps to the configured safe field and checks the readback.

Try the simulator
-----------------

Add this profile to the user's ``application.yaml`` and restart Stoner. The
virtual device allocates no NI tasks.

.. code-block:: yaml

   controller_profiles:
     version: 1
     active: simulated_transport
     profiles:
       simulated_transport:
         instances:
           daq_magnet:
             provider_id: stoner_measurement.daq_magnet
             label: Transport magnet
             enabled: true
             settings:
               backend: simulated
               device: TransportSimulation

Enable or disable configured instances of registered providers in
**Preferences → Features**. Profile changes apply after restart. Select the
instance in each step's settings. **DAQ Set Field** can wait for settling.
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

For ``backend: nidaqmx``, configure a physical ``output`` channel, a calibrated
``feedback`` input observing programming voltage, and a calibrated ``field``
input. A calibrated ``current`` input and ``tesla_per_amp`` can supply a labelled
field estimate. Each input accepts ``channel``, ``gain``, ``offset``, ``limits``
in pre-scaled volts, and ``terminal``. Optional ``current`` and ``voltage``
inputs report supply telemetry in A and V.

Set ``command_kind`` (``current`` or ``voltage``), ``units_per_tesla``,
``volts_per_unit`` and ``voltage_offset``. Supply ``field_limits``,
``output_limits``, ``maximum_rate``, ``sample_rate``, ``settle_tolerance``,
``settle_dwell``, ``max_sample_age``, ``feedback_tolerance``, ``safe_field``
and a ``calibration`` revision. ``sample_clock`` optionally names a verified
AO clock route to field AI. Enable ``commissioned: true`` after verifying
the physical setup.

On Stop, the worker aborts the task and verifies the resulting held voltage.
An uncertain output blocks further moves until **Verify Output** succeeds.
Commission completion, Stop, Make Safe, disconnect and recovery on the actual
supply with its independent hardware protection. Measure time to task abort
and time to confirmed output separately. Stopped AO behaviour depends on the
device. See the `NI stopped-task behaviour note
<https://knowledge.ni.com/KnowledgeArticleDetails?id=kA00Z000000g05ZSAQ&l=en-US>`_.

The optional ``reversal`` mapping requires position feedback, hardware
permission and calibrated coil current. Specify ``output``, ``permission``,
``position``, ``positive_level``, ``permission_level``, ``positive_feedback``,
``max_switch_current`` and ``settle_seconds``. For separate pulse directions,
also specify ``negative_output`` and ``pulse_seconds``. The service checks
zero programming output, field, current and permission before switching.
Bench-test the reversing unit and its interlocks before enabling it.

The service reserves DAQ channels and timing resources while it owns the
output. DAQmx Set, Point Scan and Trace steps participate in the same
process-local reservations. Use a verified nonconflicting acquisition task,
such as one on a separate device, during a field sweep.
