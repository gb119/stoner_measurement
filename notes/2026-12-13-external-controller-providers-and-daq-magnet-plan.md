# External controller providers and NI-DAQmx magnet control

13 December 2026 · Proposed implementation plan for Stoner Measurement

Add a controller-provider extension point to the standard Stoner launcher. Prove it with a built-in
controller and an independently installed fake provider before migrating the other built-ins. Implement
the single-axis NI-DAQmx magnet as a Stoner provider with its own field panel and sequence steps. KerrLab
can ship its microscope provider, imaging steps and optional Image/X–Y display independently. A transport
rig should be able to use the DAQ magnet without KerrLab installed.

This plan reviews the
[external support proposal](<../../stoner_kerrlab/Stoner Measurement Requirements for External KerrLab Support.md>)
and the
[KerrLab reimplementation specification](<../../stoner_kerrlab/KerrLab Python Reimplementation Specification.md>)
against Stoner `main` at `3ad2381261935ec2f0486537c527e16bdd993e5a`. The named Conda environment imported
the editable Stoner `0.10.0b9` checkout with PyQt5 and `nidaqmx` 1.7.0. Installed metadata exposed the
existing step, display and instrument groups. The proposed controller group was absent. The external
discovery probe described in the proposal is prior evidence.

## What the current code changes in the proposal

| Current behaviour | Consequence for the implementation |
| --- | --- |
| The launcher has a feature UI registry, but constructs five specific panels before building their actions. Panels obtain their engines through `.instance()`. The launcher wires the status bar through private panel attributes and shuts engines down through a fixed list. | Use the existing feature registry as the starting point for provider-driven UI composition. Give the launcher an explicit service reference before constructing dependent views. Move all five controllers through that path and keep their established entry points available to older callers during migration. [Launcher](../src/stoner_measurement/app.py#L225) · [Status wiring](../src/stoner_measurement/app.py#L404) · [Shutdown](../src/stoner_measurement/app.py#L2561) |
| `application.yaml` stores feature switches and `app/rig`. `rig_setting()` supplies a label used by Preferences and Details. Temperature already aggregates primary and optional secondary sessions. | Introduce explicit profile selection for new provider instances. Keep the existing rig label and the temperature service's internal session references. [Application config](../src/stoner_measurement/app_config.py) · [Temperature service](../src/stoner_measurement/temperature_control/service.py) · [Secondary-controller plan](2026-09-21-secondary-temperature-controller-plan.md) |
| `SequenceEngine.stop()` sets worker flags and cancels pending plot requests. The trace function interrupts at Python execution boundaries. The Parallel container runs child callables on other threads. | Add cancellation at the run boundary, including for operations registered from parallel children. A child blocked in a driver call needs an independent cancellation path and a bounded wait. [Sequence engine](../src/stoner_measurement/core/sequence_engine.py#L1745) · [Parallel container](../src/stoner_measurement/plugins/sequence/containers.py#L224) |
| The scan base already calls `_ramp_to_scan_point()` in both direct and generated execution and can skip when the subclass opts in. Limits and timeouts can otherwise report an error without preventing the next child from running. | Reuse that gate and define DAQ-specific fresh-settle, skip and abort behaviour. Keep the established defaults for other scans. [Scan base](../src/stoner_measurement/plugins/state_scan/base.py#L706) |
| The multisegment generator sets each new target as the caller advances iteration. Sweep children run on yielded points even when `meas_flag` is false. Base sweep cleanup restores polling and its long-point readback uses the mean of opening and closing values. | Reuse the segment settings and editor. Let the DAQ worker schedule physical segments and define DAQ-specific measurement and attribution rules. [Ramp generator](../src/stoner_measurement/sweep/multisegment_ramp_generator.py#L205) · [Sweep base](../src/stoner_measurement/plugins/state_sweep/base.py#L603) |
| The instrument picker filters concrete `BaseInstrument` drivers by role. The DAQ point and trace steps already have task configuration, timing helpers and injectable low-level runtime code. | Give the DAQ magnet a service with an injectable DAQ backend. Reuse compatible runtime and widget code and coordinate resource use with the existing DAQ steps. [Driver registry](../src/stoner_measurement/instruments/driver_manager.py) · [DAQ runtime](../src/stoner_measurement/plugins/trace/daqmx_runtime.py) |

## 1. Provider contract and profile configuration

- Publish `stoner_measurement.controller_providers` in `pyproject.toml`. Use a stable group and an
  explicit `api_version` on the descriptor. An entry point resolves to a descriptor or a documented
  zero-argument descriptor factory. The descriptor supplies a namespaced provider type ID, display name,
  service factory and optional UI capabilities. Keep descriptor imports lightweight, particularly for
  camera and DAQ SDKs. Discover through `importlib.metadata`. Report the distribution, entry-point name
  and cause for load failures or unsupported versions. Reserve bundled IDs and reject ambiguous external
  duplicates deterministically before constructing services. Model isolated failure and bundled
  source-checkout support on the display registry.
  [Display registry](../src/stoner_measurement/ui/plotting/registry.py) ·
  [Python entry points specification](https://packaging.python.org/en/latest/specifications/entry-points/)
- Store enabled instances under an explicit, versioned controller profile in the existing user-config
  area. Select the profile by a dedicated ID, with the legacy built-ins supplied by default when opening
  an existing configuration. An instance record holds `instance_id`, `provider_id`, optional operator
  label and provider-owned settings. The initial editor can select the profile and show instances and
  diagnostics in Preferences. Hardware configuration can live in the provider panel or a versioned
  profile file. Keep records for missing providers editable or recoverable, and retain unresolved
  instance selections in sequences. Treat instance IDs as stable within a profile, with a visible error
  for a missing or wrong-capability instance. Never substitute a different physical controller on a
  missing-ID lookup.
- Keep user interface state in QSettings, keyed by profile and instance, and preserve existing built-in
  settings keys during migration. Persist hardware channels, calibration identifiers and limits in
  provider configuration. Persist the instance ID and measurement settings in each sequence step.
  Existing saved plugin class paths and the no-argument step constructor stay valid. Profile changes
  affecting live services take effect on the next launch in the first release. Existing Preferences
  feature switches retain their current visibility semantics.
  [Resources](../src/stoner_measurement/resources.py) ·
  [Plugin manager](../src/stoner_measurement/core/plugin_manager.py) ·
  [Base plugin persistence](../src/stoner_measurement/plugins/base_plugin.py)
- Create a launcher-owned controller registry before the sequence editor and initial plot display.
  Construct one service per enabled instance, lazily where practical, and publish the service only after
  construction succeeds. Initial construction and lookup must leave hardware disconnected. Connection is
  explicit through the UI or the configured runtime policy. On partial construction or connection failure
  retire only the failed instance's resources and expose its diagnostic state.
- Expose a typed service lookup by instance ID from `SequenceEngine` and from the read-only host context
  passed to a panel or display. A consumer asks for the capability it uses, such as the DAQ magnet
  service interface. Give the existing `PlotDisplayFactory.create(parent)` path an optional host-context
  binding on the returned display, before it subscribes. Apply it to initial display creation, switching
  and fallback. A binding failure closes the candidate and keeps the working display or bundled fallback.
  A display's `close()` releases its subscription. Document that embedded `SequenceEngine` callers can
  supply a controller registry explicitly and that generated scripts run in Stoner use the current engine
  and selected profile. [Display factory contract](../src/stoner_measurement/ui/plotting/interfaces.py) ·
  [Display host](../src/stoner_measurement/ui/plotting/host.py)

**Acceptance.** Build and install an independent fake provider wheel with a panel, step and display into
a disposable environment. Open Stoner through its normal launcher. Verify identical service identity from
all three clients even when the panel has never opened, independent services for two configured IDs,
saved-step and generated-script round trips, and clean startup with the wheel absent. Exercise bad
metadata, a conflicting ID, a missing SDK, failed construction and a failing display binding. An
unaffected provider, the editor and the bundled display should remain usable.

## 2. Launcher integration and migration of the five built-ins

- Start with motor as the first built-in adapter. It exercises panel, status and Make Safe with fewer
  special cases than magnet or temperature. Have the launcher create or borrow its existing `.instance()`
  through the provider adapter and inject the same engine into the panel. Retain the optional legacy
  constructor and standalone plugin path. Then migrate magnet, pressure, X-ray and temperature. Existing
  attached steps and commands resolve their built-in ID through the host. Standalone legacy callers can
  continue using `.instance()`. Once a host registry is present it is authoritative for new-provider
  lookups. Keep one temperature provider enclosing both temperature sessions and retain primary aliases,
  loop/sensor references and local input choices. Preserve built-in chart traces and geometry when moving
  panel construction. [Motor panel](../src/stoner_measurement/ui/motor_panel.py) ·
  [Temperature panel](../src/stoner_measurement/ui/temperature_panel.py) ·
  [Controller chart integration tests](../tests/integration/app/test_controller_chart_traces.py)
- Let providers declare panel availability, status/activity subscription, and supported actions such as
  connect, disconnect, stop engine and Make Safe. The host creates the `QAction`s, adds one submenu per
  instance under Engines, uses the same Open Panel action for an optional toolbar button, and renders
  each status indicator through the existing widget styling. Drive enablement, status text, tooltip and
  context actions from cached service state. Preserve built-in menu labels, icons, order and toolbar
  defaults. Deliver callbacks to Qt on the GUI thread. The host detaches subscriptions on retirement.
  Closing or hiding a tool window must leave its service registered. New panels detach view subscriptions
  on close. Preserve existing built-in background chart behaviour when adapting their panels.
  [Engines menu](../src/stoner_measurement/app.py#L1084) ·
  [Toolbar](../src/stoner_measurement/app.py#L1171) ·
  [Status widgets](../src/stoner_measurement/ui/engine_status_indicators.py)
- Route UI Make All Safe and the sequence Make Safe command through the same capability dispatcher. Keep
  the old command's saved booleans and defaults, including disabled pressure/X-ray placeholders, and
  `always_make_safe` behaviour for generated cleanup. Add an explicit list of selected provider instance
  IDs for new services. Allow pressure and X-ray to retain their existing unavailable/reminder behaviour.
  Dispatch each applicable service independently and report per-instance unsupported, pending, confirmed
  or failed outcomes. For an asynchronous provider, the UI can show progress while sequence Make Safe
  awaits a bounded result before later steps continue. Coordinate Make Safe with any active operation
  through that service's worker.
  [Make Safe command](../src/stoner_measurement/plugins/command/make_safe.py)

**Acceptance.** Compare stock launcher menus, toolbar, indicators, context actions, feature filtering,
chart traces and saved Make Safe behaviour before and after migration. Prove identity across panel,
launcher and attached steps for every built-in. Exercise magnet heater protection, controller read retry
and temperature secondary-session routing. Closing the panel or hiding its feature must leave borrowed
sessions usable under their existing lifecycle rules. Verify provider-owned shutdown runs once, including
when both window close and `aboutToQuit` call it.

## 3. Run-owned work, cancellation and shutdown

- Create one run context per dequeued script, with a unique run ID, cancellation state and a thread-safe
  registry of active operation handles. Both UI-generated and edited scripts use this scope. Give
  parallel children access to their parent's run explicitly. Provide a documented path for direct plugin
  execution or a console operation to own a local operation scope. Register cancellation before arming
  hardware. Resolve the race between Stop and registration by rejecting cancelled-run work or delivering
  cancellation before it can start. Keep operation handles registered until terminal completion or
  handover to fault recovery. Keep callbacks outside registry locks.
- A provider operation returns a handle promptly with its ID, cached status/result and an idempotent
  cancellation request. Stop sets the run flag, wakes waiters and sends cancellation to each handle owned
  by the run. Provider workers own all hardware-task access, service cancellation through bounded I/O or
  the backend's supported interruption path, and acknowledge pending and terminal states separately. An
  independent live-view acquisition or a manual operation owned elsewhere stays under its own owner. A
  provider's manual Stop, engine disconnect, Make Safe and app shutdown have distinct semantics. Preserve
  those distinctions in labels, diagnostics and tests.
- Use a per-operation or per-step scope for early break/continue, timeout and child failure, and a
  run-finalisation backstop for partial startup or leaked work. Cover both `execute_sequence()` and
  emitted scripts. Finish or hand over active work before the generated `always_make_safe` action can
  move the same outputs. Place cleanup before the run reports completion, while ensuring a cleanup
  failure does not prevent later cleanup attempts. The host rejects new work on exit, cancels the active
  run and queued submissions, closes view subscriptions, waits within bounded deadlines for run/provider
  cleanup, and then shuts down owned services exactly once. Worker abort or cleanup timeouts remain
  visible as faults. The existing forced script-thread termination path cannot serve as DAQ cleanup.
  [Sequence worker](../src/stoner_measurement/core/sequence_engine.py#L390) ·
  [Generated cleanup](../src/stoner_measurement/core/sequence_engine.py#L2011)
- For the first DAQ sweep, suppress script Pause while an active asynchronous field operation lacks
  physical pause support. Make that restriction authoritative in the engine as well as in the toolbar.
  Ensure Stop is available throughout. Add physical pause/resume only with an explicit output policy and
  a defined treatment of sample continuity.

**Acceptance.** Use deterministic fakes to exercise Stop before arming, Stop during a blocked child, two
services operating in one run, early break, failure after partial startup, app exit with queued work and
a late completion from a previous run. Check cancellation latency against test deadlines, final operation
outcomes, no live waiters and successful subsequent execution after a recoverable cancellation. Verify
that an unrelated manual operation and the view's passive data stream survive sequence Stop.

## 4. Shared DAQ task ownership

- Add a process-local reservation broker for DAQ consumers. Describe requirements using canonical
  physical channels and lines, subsystem timing engines, counters and signal routes. Resolve NI MAX
  task/channel aliases to resources. Use a conservative device/subsystem claim when resource details are
  unavailable. Claim a multi-task plan as a single transaction before arming outputs. If native
  verification or task setup fails, close only tasks allocated by that attempt and roll back claims.
  Include the conflicting owner and resource in diagnostics. Check actual DAQmx verify/commit and routing
  errors because driver reservations also cover resources outside Stoner.
  [DAQ timing and task API](https://nidaqmx-python.readthedocs.io/en/stable/task.html)
- Integrate at the shared point/trace task lifecycle so Set DAQmx, DAQmx Point Scan and DAQmx Trace
  participate. Move only reusable DAQ configuration and low-level task I/O to a neutral module where
  necessary. Keep task handles with their owning worker or plugin. Reserve held outputs while the
  controller is responsible for maintaining their state, including during an uncertain fault. For
  intentional shared AI or timing, designate one task owner and fan out samples or coordinate a supported
  shared clock/trigger plan. Sharing a clock alone does not make two competing tasks compatible.
  Initially commission supported resource combinations per rig, including split-device operation where
  required. [Point scan](../src/stoner_measurement/plugins/state_scan/daqmx.py#L213) ·
  [Set DAQmx](../src/stoner_measurement/plugins/command/daqmx_set.py#L154) ·
  [DAQ trace](../src/stoner_measurement/plugins/trace/daqmx.py#L403)

**Acceptance.** Cover overlapping aliases, different channels competing for a timing engine, partial
startup rollback, route conflicts, and simultaneous disjoint tasks. Verify that a released reservation
becomes reusable and an uncertain output cannot be claimed by a different run. Run the existing DAQ
command/point/trace suites as compatibility tests.

## 5. Single-axis DAQ magnet and transport workflow

1. **Profile and service.** Implement a lazy NI backend and a deterministic simulated backend against the
   same interface. A single-axis profile records AO and AI channels and terminal configuration, whether
   AO commands supply current or voltage, command and readback transfer functions, physical and DAQ
   limits, permitted field/slew ranges, initial position policy, tolerances, dwell, freshness, timing
   routes and output policies. Validate finite coefficients, ranges and complete channel definitions
   before writes. Convert requested field to supply command and DAQ volts with the versioned calibration.
   Start with an externally regulated supply and verification by measured field. Retain raw signals,
   command volts, independent field, optional supply current and voltage, and explicit provenance for a
   coil-current field estimate.
2. **State and operator controls.** Publish immutable snapshots with instance, operation and segment IDs,
   sequence/manual owner, sample time and age, readback validity and source, demand, applied command,
   generation state and settle state. Distinguish accepting a request, finishing generation and reaching
   the field tolerance for the required dwell. Drop stale or mismatched completions. Provide connection
   and calibration status, set/hold, ramp, operation Stop and recovery indications in the field panel.
   Give a sequence exclusive write ownership while allowing read-only monitors and displays. Keep
   verified output and supply telemetry visible through cancellation and recovery.
3. **Set and scan.** Add dedicated DAQ field command, scan and monitor steps selectable by instance.
   Define Set Field's wait-for-settle and explicitly configured hold behaviour. Give the scan a
   fresh-sample gate tied to that move's ID and dwell interval, with abort as the initial default and
   explicit skip for a recoverable settling timeout. Invalid target, failed/unknown output, lost
   interlock, or cancellation prevents child execution. On a skip, record the point, target, elapsed
   wait, disposition and any usable reading in a diagnostic result. Preserve completed measurement rows
   and keep skipped diagnostics out of normal data collection. Reuse the shared scalar and trace
   declarations and make optional readback values and units explicit. Publish separate field demand and
   measured field quantities for downstream consumers.
4. **Sweep.** Reuse the multisegment recipe, expression evaluator and preview. Resolve start target,
   rates, segment targets and measurement flags into a validated plan at run time. Start with
   prevalidated finite hardware-timed AO and field AI. Let the worker advance timed segments
   independently of sequence children. Arm the associated tasks before the timing source starts, using
   routes and start order verified for the board. Define measurement windows by segment and `meas_flag`,
   with lead-in/transit excluded from starting children in the DAQ sweep. During a slow child
   acquisition, track actual start and end time and the field samples covering that interval. Choose and
   document one attribution rule for scalar results, such as the mean of valid samples over the interval.
   Flag windows crossing a segment boundary, stale/unmatched samples and missed windows. Record timing
   source, sample or trigger index and association quality. Preserve committed rows on interruption, mark
   the incomplete operation, and keep partial samples identifiable. Validate underrun, timeout, trigger
   loss, terminal sample and generation-to-hold behaviour before supporting longer streaming sweeps.
   [NI task start and timing](https://www.ni.com/docs/en-US/bundle/ni-daqmx/page/startfunction.html)
5. **Stop and output policy.** Commission explicit behaviour for connect, normal completion, sequence
   Stop, manual Stop, Make Safe, disconnect and loss of communication or power. Observe the initial
   readback and required permission state before enabling output. A DAQ task stopping is one observable
   event. Publish whether the configured physical state was subsequently confirmed by the available
   readback or interlock. NI documents that post-stop AO behaviour varies by device. A fault or uncertain
   transition blocks new output operations until the defined recovery succeeds. Establish approved
   limits, confirmation criteria and response deadlines per rig. Software cancellation and Make Safe are
   operational controls. The equipment's independent protection and emergency-stop provisions remain part
   of rig commissioning.
   [NI post-stop AO behaviour](https://knowledge.ni.com/KnowledgeArticleDetails?id=kA00Z000000g05ZSAQ&l=en-US)
   For a supply with separate current and voltage programming inputs, the optional fixed-voltage
   channel uses the same device and timed AO task as the field demand. `Task.write` takes a row of
   samples per channel. The controller starts the fixed row with the first generated field sample.
   Commission retention of both outputs between tasks on the actual board.
   [NI shared AO clock](https://knowledge.ni.com/KnowledgeArticleDetails?id=kA00Z000000P8kmSAC) ·
   [NI-DAQmx Python Task.write](https://nidaqmx-python.readthedocs.io/en/stable/task.html#nidaqmx.task.Task.write)
   Idle and settling reads use a finite AI burst to average the field input before calibration.
   The 100-point, 5 kHz default spans one 50 Hz mains cycle. Programming feedback uses the final
   point in the burst, and waveform acquisition uses the AO clock.
   [NI finite task start](https://www.ni.com/docs/en-US/bundle/ni-daqmx/page/startfunction.html) ·
   [NI-DAQmx Python Task.read](https://nidaqmx-python.readthedocs.io/en/stable/task.html#nidaqmx.task.Task.read)
6. **Unipolar reversal.** Add after the baseline unless the first commissioned rig requires it. Then
   treat it as a dependency of that rig's commissioning, with the same simulation gate. Define a
   separate, serialized transition with approved switching conditions, verified supplies and hardware
   permission, position feedback where specified, and latched fault and cancellation outcomes. Keep
   signed field demand while recording the confirmed polarity independently. Prevent opposite-polarity
   drive and automatic resume while the switch state is unknown. Bench acceptance requires the actual
   supply and reversal documentation, independent protection, and measured transitions for the specified
   rig. Defer multi-axis, AC/decay, pulse and active software field feedback until their hardware and
   reference measurements are available.

**Acceptance.** Run a simulated transport set, scan and sweep through the ordinary sequence editor and
generated scripts. Include incremental Save, successful settled points, timed-out skips and aborts, a
slow nested acquisition across a sweep boundary, forced late samples, contested DAQ tasks and Stop
followed by restart. Commission a transport rig with KerrLab absent. Record board/supply models, driver
version, channel and timing routes, calibration and uncertainty, cutoffs, commanded versus measured
trajectories, and measured Stop-to-abort and Stop-to-confirmed-state latencies. Validate output behaviour
first on a suitable test setup and then on the commissioned rig. Compare against the rig's agreed limits
and timing criteria.

## 6. External KerrLab handover and release gates

- Publish one small external provider example covering packaging, service lookup, profile configuration,
  operation cancellation, panel subscription and optional display binding. Update the user-facing plugin
  guide and the new steps' class docstrings with settings, outputs, units and examples. Keep the fake
  extension independent of the Stoner source tree and exercise installed wheel metadata in CI. Preserve
  the bundled and source-checkout startup paths.
- Install the separate KerrLab wheel and test its replay provider through the stock launcher. Check
  shared service identity across its panel, capture step and Image/X–Y display, saved sequence reload,
  successful display switching and acquisition after a panel closes. Export field timestamps or
  trigger/sample identity from Stoner. KerrLab owns matching those data to camera exposure or trigger
  events, optical processing and image export. Agree an association tolerance and missing-data policy
  from reference measurements. Use the simulator for repeatable end-to-end checks, then verify physical
  field/frame association and simultaneous cancellation on the microscope rig.
  [KerrLab integration specification](<../../stoner_kerrlab/KerrLab Python Reimplementation Specification.md>)
- Land provider discovery and the fake wheel first, with the motor adapter proving the launcher surfaces.
  Follow with the other built-in migrations and run lifecycle changes. Develop the simulated DAQ backend
  and reservation contract against that host, then add manual field control, Set/Scan/monitor and timed
  Sweep in that order. KerrLab replay can integrate as soon as lookup, views and run cancellation are
  stable. Hardware releases depend on the approved output policy, measured response bounds and the
  applicable commissioning results.

Use the repository's [testing guidelines](testing_guidelines.md), deterministic hardware doubles and
managed Qt fixtures. Partition tests into registry/lifecycle units, provider UI and app integration,
sequence workflow tests and simulator-backed DAQ tests. Run them through `conda run -n
stoner_measurement` and the supported CI Qt matrix. Verify the wheel and Conda package install paths when
publishing the provider API. Hardware timing and protection acceptance require bench evidence.

### Local review baseline

On Python 3.14.11 with offscreen PyQt5, the configuration, existing DAQ and controller retry batch exited
cleanly with 137 passes. Make Safe exited cleanly with four passes. The plot display host module reported
ten passes but the Conda command returned exit 1 after the pytest summary, including in isolation. The
cause remains unverified. Establish a clean plot-host test-process exit in the affected environment when
validating the provider display hook.

### Implementation status

The Stoner-side software is implemented and exercised in simulation. The normal launcher discovers
the five existing controllers and the optional DAQ magnet provider. Preferences lists configured
instances of registered providers, including disabled instances. Measurements retain per-run
cancellation, scoped DAQ claims, settled scan points, incremental saves and timestamped sweep data.
The independent test wheel includes a simulated capture step that associates exposure time with
field readback through the ordinary sequence engine.

Physical commissioning remains a rig handover. This workstation has no DAQ hardware. The sibling
KerrLab checkout currently contains the requirements and reimplementation specifications, so the
external wheel tests use the independent fake provider. The actual KerrLab wheel and measured
camera-to-DAQ timing are acceptance work for the microscope rig.
