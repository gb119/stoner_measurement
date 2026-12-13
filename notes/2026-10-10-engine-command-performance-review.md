# Engine and command-plugin performance review

Subsequent implementation, measured results and retained safety-sensitive work
are recorded in [the implementation note](2026-10-10-engine-command-performance-implementation.md).
The sections below preserve the initial audit evidence.

Inspected `b13a071` plus the current uncommitted plotting/layout changes.
This pass adds an audit and reproducible probes; production controller and
plugin behavior is unchanged. Scope includes magnetic field, temperature,
motor, pressure/flow and X-ray engines, their target-setting commands,
state scans/sweeps, monitors, Make Safe and sequence dispatch.

## Findings in proposed fix order

### 1. Worker auto-connect can fail to start engine polling

Controller panels construct singleton engines on the GUI thread. Command
`_ensure_engine()` methods can call `connect_preferred_driver()` from the
sequence worker. For example, `motor_control/engine.py:174` directly stops
and starts its GUI-owned QTimer in `connect_instrument`; corresponding magnet,
temperature and pressure connection paths also manipulate their owned timers.
There is no queued timer-control handover on this path.

The transport-free motor probe constructs the engine on the GUI thread and
connects a stub on a Python worker. Qt reports:
`QObject::startTimer: Timers cannot be started from another thread`.
At 10 Hz it delivers zero callbacks over 350 ms. Restarting the same timer
on the GUI thread delivers three callbacks over the same interval.
`isActive()` misleadingly returns true after the rejected worker start in
the tested binding, so it is insufficient evidence that polling works.

Proposed fix: marshal timer lifecycle changes to the engine's owner thread,
including worker connect/reconnect, polling-rate changes and shutdown paths.
Keep hardware connection/I/O out of a blocking GUI handover. Test real worker
auto-connect plus subsequent polling, cleanup and reconnect without hardware.
The probe confirms the motor path; equivalent engines need their own tests.

### 2. Target-setting commands impose a 500 ms polling quantum

`plugins/command/set_engine_state.py:20,76-93` reads state immediately after
setting the target, then sleeps for 0.5 seconds before each subsequent full
read. Field, temperature, position and flow commands inherit this loop.
While waiting, completion detection occurs approximately every
`500 ms + full snapshot time`, plus lock contention. A target reached just
after a read can wait almost another half-second before the command notices.

Actual command/expression execution with simulated 10 ms snapshots and a
target reached after 50 ms took approximately **521 ms**, with two reads,
for all three probed commands. An immediately reached target incurs no
mandatory sleep: approximately **0.2–0.5 ms** with a zero-delay fake read.
Wait=False still performs one full snapshot, approximately **10.4–10.6 ms**
with the 10 ms fake. These are simulated scheduling measurements, not device
movement or temperature stabilization benchmarks.

`plugins/state_scan/base.py:677-685` also sleeps 0.5 seconds by default.
Make Safe's zero-field wait has the same quantum, but its subsequent heater
operation must remain gated on successful zero-field confirmation.

Proposed fix: a common engine state-revision/condition interface, with
interruptible waiting, freshness checks and bounded fallback polling when
automatic polling is disabled or cannot deliver a new state. Request an
appropriately paced refresh during command waits; simply listening to the
default 1 Hz engine timer could be slower than today's 2 Hz command loop.
Preserve pause/stop, timeout results, final published outputs and quench checks.
Do not globally replace 0.5 seconds with a very small sleep: that can flood
the bus without eliminating duplicate reads.

### 3. GUI timer polling and command polling duplicate synchronous I/O

Magnet, motor, temperature and pressure timers call `read_controller_state`
directly. Their engine locks cover hardware reads and publication. When the
engine belongs to the GUI thread, a timer-driven hardware read blocks that
thread; a timer waiting for the worker-held lock can also stall graphics and
interaction. A slow controller or transport timeout therefore can affect
plotting even if plot submission itself is fast.

The command's explicit fresh read bypasses the automatic polling-rate cap.
The timer defaults to 1 Hz and is configurable from 0 to 10 Hz; this does
not impose a 1/10 Hz maximum on direct command reads. A waiting command can
add around two full reads per second to automatic polling at 1 Hz. Another
producer forcing reads adds more. Serializing with an RLock protects
transactions but does not coalesce overlapping requests.

Proposed fix: one coordinated hardware poller per shared engine/controller,
with on-demand refresh requests, revisioned immutable snapshots and worker
completion notifications. GUI timers should schedule work and consume completed
snapshots rather than perform blocking transport I/O. Keep publication order,
connection generations, failure invalidation and per-instrument transactions.
Moving signals outside locks requires explicit ordering checks.

### 4. Full snapshots contain work unrelated to the selected command

- Temperature `_build_state` reads every sensor and five categories of loop
  data: setpoint, heater output, mode, input channel and heater range, plus
  cryogen settings where supported. Its service's `read_controller_state`
  polls primary and secondary sequentially, then evaluates shared stability.
  A command for one primary loop can therefore wait for a slow secondary.
- Magnet `_build_state` reads driver status plus target field/current and
  both ramp-rate properties on every poll. Some properties are driver I/O.
  State scans also perform a full refresh before setting a new field for
  quench checks; `get_limits()` refreshes magnet constant and driver limits.
- Motor reads driver position before planning a move and then full status
  for the command snapshot. That first position read supports direction and
  soft-limit planning and should not simply be dropped.
- Pressure/flow `_build_state` polls gauge and MFC state together. Flow-only
  command completion can wait for an unrelated slow gauge.

Proposed fix: separate fast dynamic status from slower configuration telemetry,
cache configuration with invalidation on setters/reconnect, and batch reads
only where a driver's documented protocol supports them. Maintain explicit
freshness and external-change policies. Temperature needs a dependency set
that includes all sensors/controllers referenced by the first matching
stability row; reading only the commanded controller is not generally correct.
Use the qualified LoopRef/ChannelRef contract and retain primary aliases.

### 5. Cached scan completion differs from command completion

Magnet, motor and temperature state-plugin `is_at_target()` reads cached
engine state, refreshing when its age exceeds `engine_cache_max_age_seconds`
(5 seconds by default in `plugins/state/base.py:132`). With normal 1 Hz
automatic polling, recognition depends on the next timer update plus the
scan's polling loop. With automatic polling disabled/failed, the fallback
can wait roughly five seconds before obtaining new hardware state.

Monitors normally use cached state and do not add hardware reads. Their
Force Fresh Poll option deliberately adds full reads. A fast monitor can
repeat identical cached values; output frequency is not device freshness.

Proposed fix: use the same revisioned completion/freshness interface for
commands and scans. Preserve passive monitor defaults while exposing sample
age where useful. Do not infer successful completion from stale state or
lower freshness thresholds without coordinating actual I/O.

### 6. X-ray Wait=False still executes a blocking move

`SetDiffractometerCommand._set_target()` calls synchronous
`XrayControllerEngine.move_to()`. The inherited Wait expression is consulted
only after that call returns. Wait=False therefore does not make the move
asynchronous. The engine already has `start_move()` and `cancel_operation()`;
timer reads are suppressed while that background operation is active.

Proposed fix: either use a tracked asynchronous operation ticket with defined
completion/error/cancellation behavior, or explicitly make the command's
blocking contract/configuration consistent. Reusing `start_move()` without
propagating eventual failures and final state would weaken the command.

### 7. Smaller driver and sequence costs need separate treatment

The Thorlabs APT HDR50 backend sleeps 50 ms after issuing a move before
checking that it started, retrying up to three times. This delay also exists
for relative moves used by the motor engine. Velocity-setting retries have
their own settle waits. These are device startup/readback checks; replacing
them requires bounded status polling and hardware validation, not removal.
They are specific to this backend, not all motor controllers.

SequenceEngine installs a pause/stop tracer in nested Python code. The probe's
10,000-iteration synthetic bookkeeping loop took approximately 0.3 ms normally
and 7.2 ms with the actual sequence tracer. This establishes CPU overhead in
Python-heavy paths, not a 24x hardware throughput penalty. Native blocking
I/O/sleeps cannot be interrupted by Python line tracing until control returns.
Optimizing tracing is a later task that must preserve nested pause/stop behavior.

## Reproduction, checks and limits

[Probe script](engine_command_performance_probe.py) and
[raw results](2026-10-10-engine-command-performance-probe.json) are saved.
Run through the project Conda environment with offscreen Qt and Windows fonts:

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$env:QT_QPA_FONTDIR = 'C:\Windows\Fonts'
& $env:CONDA_EXE run -n stoner_measurement python notes/engine_command_performance_probe.py
```

The command probes use real command classes and expression evaluation with
simulated hardware states; three repetitions supply medians. The timer probe
uses a transport-free connection stub and a GUI-start control. The tracer
probe uses five repetitions. Timings exclude instruments and real hardware
settling; timer and CPU behavior are local Python 3.14.7 / PyQt5 5.15.11 evidence.

Existing command/controller regression selection: **64 passed**. Modules:
`test_set_engine_state_commands`, `test_xray_diffractometer_commands`,
`test_controller_polling_rates`, `test_secondary_temperature_controller`,
`motor/test_motor_engine_state` and `test_xray_controller_engine`, under
`tests/unit/plugins/command/` and `tests/unit/control/` respectively.
These passing tests do not establish absence of the performance issues above.
Ruff check/format verifies the probe. No production timing, stability,
quench/interlock, ownership or instrument protocol changes were made in this audit.
