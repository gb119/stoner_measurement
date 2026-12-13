# Engine and command performance implementation

Implemented against `b13a071` plus the earlier uncommitted plotting fixes.
The [review](2026-10-10-engine-command-performance-review.md) records the
original findings. This pass follows that order, preserving instrument
protocols, primary/secondary ownership, saved command settings, and safety
checks. Earlier plotting changes and unrelated workspace files are retained.

## Batches

1. **Timer ownership.** `ControllerTimer` marshals start/stop/interval changes
   onto its Qt owner thread. Queued notifications apply the latest requested
   state, so old starts cannot override shutdown/disconnect. Singletons first
   created by a sequence worker move, with their children, to the application's
   thread. Applies to magnet, motor, temperature, pressure and X-ray engines.
   Existing polling rates and the 0–10 Hz API remain unchanged.
2. **Command notifications.** Completed state publications advance a condition
   revision, including failure invalidations. Target commands wake on those
   publications and use the completed cached snapshot rather than duplicate
   hardware reads. A bounded 500 ms fresh-read fallback remains when updates
   cannot arrive. Cancellation is checked during waits, and waits respect the
   remaining timeout. The initial read and scalar outputs remain; flow's
   narrower read is described below. No global faster instrument polling.
3. **Background polling and coalescing.** Automatic timer callbacks schedule
   hardware reads on an owned worker instead of performing them on the GUI
   thread. Each engine permits one pending scheduled read; ticks do not queue
   an unbounded backlog. Overlapping explicit reads share a completed result
   while holding the engine transaction lock, including failed reads. A later
   explicit request reads again. Result revisions advance before releasing
   that lock, preventing a request made after a setter from reusing a
   pre-setter result. Shutdown closes scheduling and drains the owned worker;
   driver cleanup and publication retain transaction ordering.
4. **Focused flow snapshots.** Flow commands read fresh MFC actual values,
   setpoints and units without waiting for an unrelated gauge. These are
   command-local snapshots, never published as fresh pressure/interlock data.
   Normal automatic and explicit full pressure reads still include the gauge
   and interlocks. Pressure setters now share the engine transaction lock.
5. **Scan and safety waits.** Engine-backed scans use the same state revisions,
   with an initial fresh read and paced fallback. Completion freshness is at
   most 500 ms for magnet/motor/temperature scan and sweep checks rather than
   the old five-second cache fallback. Passive monitor defaults are unchanged.
   Make Safe wakes on completed publications but still confirms the zero
   target before switching the magnet heater off; cleanup waits intentionally
   do not abandon this gate merely because the sequence stop flag is set.
   Failed motor/magnet reads invalidate completion, stability and cache age.
6. **Tracked X-ray moves.** Background motion/count operations return tickets
   retaining their result or original exception. Set Diffractometer uses a
   ticket; Wait=False returns while motion is pending, with At Target false
   and the latest known position/counts. Wait=True propagates failures and
   cancellation and publishes completed outputs. Eventual non-waited failures
   still reach the engine's existing failure signal and are inspectable through
   `command.operation.result()` after `command.operation.done` is set. Motion
   and polling share the engine transaction lock; queued cancellation cannot
   be erased when the background move/count begins. Normal synchronous engine
   `move_to()` and `count()` calls keep their existing reset behaviour.
7. **Conservative tracer optimization.** Removed one redundant stop-event
   check on the normal unpaused trace path. Nested Python tracing, progress
   reporting, pause waiting and the post-resume stop check remain. Device
   startup/readback waits were retained.

## Measurements and checks

Local Python 3.14.7, PyQt5 5.15.11 / Qt 5.15.15, offscreen with Windows fonts.
All timing probes use simulated timing or transport-free bookkeeping. They
measure host scheduling and read counts, not instrument settling or throughput.

| Probe | Result |
| --- | --- |
| Worker-started motor timer at 10 Hz | 3 callbacks/350 ms; original 0 and a Qt warning; now no warnings |
| 50 ms target / 10 ms snapshot, with completion publication | Approximately 62 ms, two total reads including the producer's read |
| Same target, no notifications | Approximately 530 ms; paced fallback intentionally retained |
| Flow snapshot with simulated 50 ms gauge + 10 ms MFC | 10.47 ms focused versus 60.77 ms full |
| 100 ms simulated X-ray move | Wait=False 0.72 ms, At Target 0; Wait=True 101.90 ms, At Target 1 |
| Scan with disabled automatic polling | 523 ms, two reads; no five-second cached-completion fallback |
| Blocked automatic hardware read | Scheduling 0.32 ms; 21 requests produce one read; 4 GUI heartbeat callbacks/50 ms |
| 10,000-iteration synthetic Python loop | Traced 5.70 ms; preceding batch 6.79 ms; untraced 0.28 ms |

The notification probe models an existing fresh publication near arrival;
default 1 Hz automatic polling does not promise 50 ms device completion
recognition. Condition waits remove the extra sleep after a publication, not
the time needed to obtain a fresh hardware sample. The tracer measurement
does not represent an equivalent percentage gain in hardware throughput.

Controller/command selections passed at each stage: 78 after timer ownership,
79 after notifications, 478 plus one skip after background polling, and 479
plus one skip after focused flow reads. The expanded scan/controller selection
passed 1051 plus one skip; subsequent failure/ticket checks passed 694 plus one
skip; the tracer/sequence selection passed 800 plus one skip.

Final combined controllers, commands, state plugins, scan generators, monitors,
panels, sweep and sequence selection: **1509 passed, 1 skipped**. Regression
coverage includes slow-read GUI responsiveness, coalesced success/failure,
worker timer ownership, completion invalidation, zero-field heater gating,
pending X-ray motion and background failure propagation. A legacy poll test
now awaits asynchronous publication before shutdown. No coverage was removed.
After final review, a further **209 tests passed**, including an explicit
waiting-command stop/cancellation case and scan timeout accounting that includes
the initial fresh read. These tests overlap the combined selection.

Ruff and error-level Pylint checks passed. The owned worker test and the final
GUI heartbeat probe check responsiveness without touching live hardware.
Detailed test output is in the ignored `.pytest-runtime/engine-final-tests.log`.
Raw batch probes are under `notes/2026-10-10-engine-command-performance-batch*.json`;
[final raw results](2026-10-10-engine-command-performance-final.json) and the
[probe script](engine_command_performance_probe.py) are retained.

## Deliberately retained work and limits

- Temperature refreshes both controllers and all relevant sensors before
  shared first-match stability evaluation. No peer readings are substituted
  with old values to shorten a command; failure/staleness dependencies and
  qualified LoopRef/ChannelRef routing are preserved.
- Broad configuration telemetry caching was not introduced. Magnet target and
  ramp properties, temperature mode/input/range and optional cryogen data
  still refresh on full polls. Caching these could hide front-panel changes or
  change safety/completion inputs. A separate cache needs a documented device
  notification/invalidation contract or an explicitly accepted freshness policy.
- Motor position reads used for direction/soft-limit planning, magnet quench
  checks, pressure interlocks and the Thorlabs APT 50 ms startup verification
  remain. Changing device settling/readback behaviour requires bench evidence.
- Explicit synchronous reads and setters still wait for their controller
  transaction and transport timeout. Moving automatic reads off the GUI does
  not make an explicitly synchronous GUI action nonblocking.
- Pending X-ray outputs represent the latest known position rather than a
  completed move. This is the intended correction to Wait=False. Errors from
  a returned asynchronous command are delivered through the engine and ticket;
  they cannot retroactively raise in that already-returned sequence step.
- Passing local simulated-driver tests does not establish hardware timing,
  remote CI, or other Qt-binding compatibility. The earlier unrelated Windows
  Qt surface-test crash remains documented in the plotting review.
