# Testing Restructure Plan

## 2026-12-18 DAQ magnet extension

- Moved DAQ magnet backend, calibration, Preferences and sequence tests to the
  [DAQ magnet project](https://github.com/gb119/stoner_measurement_extensions/tree/main/daq_magnet).
  The simulator still exercises scan, sweep, capture timing and incremental save through generated
  scripts. The core suite checks startup and legacy sequence loading with the extension absent.
- All 16 tests passed against the installed DAQ magnet wheel on both PyQt5 and PyQt6. The
  Preferences checks also passed with the pressure and X-ray wheels present in the same install.

## 2026-12-17 Pressure and mass-flow extension

- Moved the pressure-only driver, protocol, contract, service, panel and plugin tests into the
  [pressure project](https://github.com/gb119/stoner_measurement_extensions/tree/main/pressure).
  Moved pressure-specific cases out of mixed polling, connection and sequence tests. Retained generic
  chart, controller registry, Preferences and Make Safe coverage in core.
- The pressure workflow loads legacy sequence JSON and generated scripts, runs the simulators,
  verifies background chart binding, preserves separate sessions and exercises the Make Safe reminder.
  A combined test opens both installed providers from one launcher.
- Monitor timers now use the existing queued controller timer so a sequence worker can start and stop
  a monitor owned by the GUI thread. The core monitor and polling tests cover this shared path.
- The core wheel passed 136 focused tests and collected all 5,295 core tests with both extensions absent.
  Installed-wheel tests passed on PyQt5 and PyQt6 for both extensions, including the combined launcher test
  on PyQt6. The separate MKS discovery checks also passed against the installed pressure extension.
  Both Sphinx guides and the rebuilt core Windows guide passed their builds.
- Conda Build passed the installed-package checks for core and both extensions. A fresh Python 3.13
  environment installed from the local PyQt5 channel then loaded both providers, discovered all six
  sequence plugins, and read simulated pressure, flow and X-ray data through the launcher.

## 2026-12-17 X-ray diffractometer extension

- Moved the six X-ray protocol, driver, engine, command, scan and panel test modules to
  [the extension suite](https://github.com/gb119/stoner_measurement_extensions/tree/main/xray/tests).
  Retained the generic launcher, provider and Make Safe
  tests in core. The extension fixtures retain Qt widgets and isolate machine configuration without a
  checkout of the core tests.
- Added installed-wheel coverage for loading old sequence JSON, rehydrating the old class paths in
  generated Python, running scan/set/read against the simulator, and sharing the controller service
  with the lazily opened panel. Added core-only checks for the missing-extension message and for
  explicit controller profiles taking precedence over legacy Preferences.
- `pytest --collect-only -q tests` collected 5,372 core tests. The affected core run passed 130 tests
  on PyQt5, and 28 provider, launcher and Make Safe tests passed again after the panel action teardown
  change. `pytest extensions/xray/tests` passed all 72 tests against the final installed wheels on
  PyQt5 5.15.11 and PyQt6 6.8.1 with Python 3.14.10. Both Sphinx guides built with warnings treated
  as errors. The installed-wheel CI check runs on the PyQt5 and PyQt6 jobs for Python 3.14.

## 2026-12-14: Arbitrary-function scan preview teardown

- Both attempts of the Python 3.14/PyQt6 job aborted while pytest-qt processed a
  PyQtGraph resize event for a deleted `QGraphicsTextItem`. The first
  arbitrary-function scan preview factory test was active in both attempts.
  [CI retry](https://github.com/gb119/stoner_measurement/actions/runs/49275668123/job/151612236598)
- Registered every arbitrary-function scan preview with `managed_qt_widget`,
  including the generator factory result and both previews in the preset
  recall test. The fixture retains the widgets through pytest-qt event
  processing and closes them before draining deferred deletes. No test cases
  moved or changed their assertions.
- The scan and sweep suites passed all 321 tests on local Python 3.14.10 with
  offscreen PyQt6 6.8.1 and per-test coverage requested. Ruff passed.
- The full local Python 3.14/PyQt6 suite passed with 5,429 tests and two skips.
- CI passed on `eceec5d` for Python 3.12 and 3.14 with both PyQt5 and PyQt6,
  including the previously failing Python 3.14/PyQt6 job. The merged coverage
  upload passed, and Codacy reports **88.16% coverage** and zero new issues for
  the same commit. [GitHub Actions run](https://github.com/gb119/stoner_measurement/actions/runs/49280081648) ·
  [Codacy coverage](https://app.codacy.com/gh/gb119/stoner_measurement/coverage)

## 2026-12-09 Keithley 6221 phase-marker angle

- Section 7, Table 7-4 of the Keithley reference manual gives the `SOUR:WAVE:PMAR`
  range as 0–360° and the reset default as 180°. The trace applies this setting
  after reset and before arming the waveform. [Keithley reference manual, p. 7-27][6221-pmar]
- Extended the driver and lock-in settings tests to check command bytes, range
  validation, configuration order, and saved traces with and without the phase
  setting. 256 tests passed under Conda with offscreen PyQt5. The plugin's
  structural docstring audit passed. Pulse timing on the 6221 remains to be
  verified on the bench.

[6221-pmar]: https://download.tek.com/manual/622x-901-01%28B-Jun2005%29%28Ref%29.pdf#page=231

## 2026-12-05: Temporary motor polling during scans and sweeps

- Motor scan and sweep execution scopes use the greater of 10 Hz and the
  controller's base polling rate. An explicit sweep rate supplies that base.
  Nested scopes share one boost, and the timer restores its previous interval
  or disabled state on exit. The boost is excluded from saved configuration.
- Extended existing tests for the timer interval, disabled polling, nested
  scopes, and restoration after normal completion, errors or cancellation in
  both direct and generated sequences. No tests moved or removed.
- 406 tests passed with Conda Python 3.14.7 and offscreen PyQt5. Ruff and
  whitespace checks passed. Controller timing was checked with simulated hardware.

## 2026-12-05: Run Again and script generation diagnostics

- Run Again reports missing, unset and disabled targets with guidance for
  selecting a valid step on General.
- Script generation preserves the original exception and identifies the
  innermost failing step and generation phase. The application shows those
  details in the warning. Unexpected failures retain the traceback in the log.
- Added coverage for deletion after a successful build, missing and disabled
  targets, exceptions in nested steps and repeated actions, and rebuilding
  successfully after restoring the target. No tests moved or removed.
- 367 tests passed with Conda Python 3.14.7 and offscreen PyQt5 across the
  sequence engine, affected plugins and application error paths.

## 2026-12-05: Parallel secondary 2182A acquisition recovery

- A timed-out or incomplete secondary acquisition yields a full set of NaN
  secondary values for that sweep. The primary I-V data and its statistics
  remain available to downstream sequence steps.
- The driver uses addressed GPIB Selected Device Clear before issuing further
  SCPI commands. It then clears status, aborts the secondary trigger model,
  clears the partial trace, and verifies operation completion. See the
  [2182A manual](https://download.tek.com/manual/2182A-900-01C_July_2022_User.pdf),
  sections 2-15, 11-4, 13-89 to 13-94 and 14-14. The reported `-410` can
  result from interrupting a pending query after the MAV timeout. The reason
  the buffer query originally failed to respond remains unverified.
- Added driver, trace and sequence regression coverage for the clear-before-
  abort order, a failed clear, partial buffers, deferred recovery, fatal sweep
  errors and continuation through Plot Points and incremental TDI Save into a
  fresh secondary acquisition. No tests moved or removed.
- Validation on Conda Python 3.14.7 and offscreen PyQt5 yielded 817 passed and
  one optional-dependency skip, with runtime warnings treated as errors.
  Physical instrument timing and recovery still require bench verification.
- The secondary now initiates before the primary, giving it the primary's
  setup time before the first trigger. The sweep startup test asserts both
  initiations precede source start in that order.

## 2026-11-30: Plot Points custom Y-axis labels

- Plot Points now sends its configured Y label as axis metadata on both signal
  and plot-service paths, preserving catalogue units unless explicitly supplied
  in the label. Blank labels fall back to catalogue metadata and a valid trace ID.
- Extended existing command tests for custom/default axes, explicit units,
  automatic and blank labels, and repeated points on a real PlotWidget.
  No tests moved or removed.
- Checked Plot Trace simple, advanced, custom-axis and transpose metadata paths;
  no equivalent custom-label omission was found. Its existing tests remain.
- All 136 Plot Points / Plot Trace tests passed with Conda Python 3.14.10 and
  offscreen PyQt5. Targeted Ruff and whitespace checks passed.

## 2026-11-30: SCPI reset error-queue recovery

- Shared status-aware SCPI resets drain queued errors before and after `*RST`,
  logging each at ERROR level. The 6221 retains its 500 ms delay; the 2182A
  drains before each existing `*CLS`. Checks are restored even after failure.
- Error-queue queries temporarily suppress low-level status rejection so GPIB
  STB 4 cannot prevent reading SYST:ERR?. Ordinary command failures still raise.
- Added fake-VISA tests using the real GPIB transport for old/reset-time errors,
  both automatic-check modes, malformed replies, bounded draining, I/O failures
  and restored normal rejection. No tests moved or removed.
- All 1,274 instrument and 6221 trace-workflow tests passed with Conda Python
  3.14.10 / offscreen PyQt5. Targeted Ruff and whitespace checks passed.
- Evidence: [6220/6221 Reference Manual, section 11, Clearing registers and queues](https://download.tek.com/manual/622x-901-01%20%28C%20-%20Oct%202008%29%28Ref%29.pdf)
  documents that `*RST` leaves queues intact and `*CLS` clears the error queue.
  Bench validation of real reset/error timing remains outstanding.

## 2026-11-30: Shared scan stability timeouts

- Moved timeout persistence, expression evaluation and the Settings editor to
  StateScanPlugin. Magnet and temperature default to 20 minutes; the other
  seven built-in scans default to one minute. Temperature retains its saved key.
- Added test_scan_timeouts.py for every built-in scan's defaults, legacy restore,
  editor and expression round-trip, plus per-point evaluation and actual expiry.
  Updated temperature's UI test to manage all pages. No tests moved or removed.
- Conda/offscreen Python 3.14.10 / PyQt5: 214 tests passed across unit state
  plugins, Keithley 2400 point scans and controller state commands. Targeted
  Ruff and whitespace checks passed. Physical controllers were not exercised.

## 2026-11-30: Lock-in configuration overload recovery

- Replaced the single overload retry with up to ten wait/check/clear/recheck
  cycles, each waiting three time constants or the longer read cooldown.
  SR830 recovery requires two consecutive cycles clear before and after its
  status clear; SR7265 uses live status without unsupported clear commands.
- Extended the focused settings tests for delayed/intermittent recovery, the
  tenth-cycle boundary, persistent overload and cooldown timing. No tests moved.
- All 152 focused lock-in settings, compliance and multi-lock-in tests passed
  with Conda Python 3.14.10 / offscreen PyQt5. Ruff and whitespace checks passed.
  Physical reset/recovery behaviour still requires bench verification.

## 2026-11-30: 6221 lock-in trace compliance

- Added focused compliance coverage for mode switching, expression persistence,
  legacy defaults, waveform peak limits, invalid settings and configuration order.
  No tests moved or removed.
- Conda/offscreen Python 3.14.10 / PyQt5: all 143 tests passed across the new
  compliance module, lock-in settings module and existing multi-lock-in suite.
  Targeted Ruff checks and formatting passed. Real hardware was not exercised.

## 2026-11-26: Session-only Cartesian axes

- Added a host regression covering removal of axes from saved preferences and
  ignoring legacy axis settings at startup. Live renderer caches retain axes
  for display switching within the same application session. No tests moved.
- Display replacement, sequence display preference, Plot Trace and Plot Points
  checks passed: 152 tests on Conda/offscreen Python 3.14.10 / PyQt5.
  Ruff passed. Running the real application entry point with existing user
  settings reproduced occupied-cell warnings before the change and none after.

## 2026-11-26: Collected-output labels

- Added `tests/unit/plugins/state/test_output_labels.py` for scan/sweep custom
  headers, configured schemas, repeated collection, catalogue selectors,
  persistence, blank fallback, collisions and label editor refresh/selection.
- Extended direct/generated execution parity to collect a labelled column.
  Updated existing table tests for the new Label column; no tests were moved
  or removed.
- Conda/offscreen Python 3.14.10 / PyQt5: 246 tests passed across unit state
  plugins, the sweep module, trace catalogue UI and symmetry decomposition.
  Ruff check/format and `git diff --check` passed. Other Qt bindings were not
  exercised.

## 2026-11-22: Plugin contract documentation

- Added the unified output reference and aligned plugin authoring, trace data,
  console refresh and API documentation with the current implementation.
- Validated the downloadable plugin's declarations, direct and generated
  execution, persistence and documentation snippets. Executable AST comparison
  confirmed that documentation edits did not change six implementation modules.
- Strict Sphinx HTML and HTML Help builds passed. The focused contract suite
  passed 249 tests; output-declaration doctests and targeted Ruff checks passed.

## 2026-11-22: Compiled help packaging

- Added a regression for fresh CHM source generation, including removal of
  stale generated pages without modifying the checkout's documentation cache.
  No tests were moved or removed. The help/build/menu suite passed all 11 tests.
- Compiled the tracked CHM with Microsoft HTML Help Workshop after a strict
  Sphinx build. Decompilation confirmed the plugin output reference is present.
- Wheel and source distribution both contain the identical 10,296,288-byte CHM.
  An isolated pip target installation exposes the same importlib resource.
- Added an installed-resource header check to the Conda recipe, which installs
  the same setuptools payload. Package checks use ignored local build outputs.
- Built a Windows Conda archive from the validated source distribution and
  confirmed its extracted CHM is byte-identical to the wheel and tracked guide.
  Used a short temporary path and isolated cache; final archiving needed normal
  user lock access outside the sandbox. The full Conda runtime test suite was
  skipped; this check validates package creation and the help payload.
- Twine accepted both pip distributions; final Ruff and diff whitespace checks
  passed. The compiled guide is staged in Git; no commit or upload was made.

## 2026-11-22: Unified output declarations

- Added `PluginOutputs`, `TraceOutput`, `ScalarOutput` and a shared compatibility
  resolver. Migrated all 65 registered built-ins through their family or concrete
  declarations; legacy publication methods and transform/trace name properties
  remain supported. Engine schemas are materialised after scalar catalogues.
- Added `tests/unit/plugins/test_output_declarations.py`; no tests moved or
  removed. Coverage includes all registered built-ins, legacy-only plugins,
  direct and inherited compatibility calls, in-place super-result mutations,
  legacy/unified/legacy inheritance chains, explicit empty versus None,
  deferred schemas, independent snapshots, ordering and statistics refreshes.
- Before/after default catalogue snapshots preserved every built-in identifier
  and expression. Corrected units for magnetic-field, motor-angle and temperature
  monitors whose old unit-map keys did not match their published display keys.
- Conda/offscreen Python 3.14.7/PyQt5 full run: 4917 passed, two skipped with
  `python -m pytest tests -q --tb=short --basetemp=.pytest-runtime/unified-full`.
  The final affected run passed 1500 tests with one skip across unit plugins
  and the base-plugin, sequence-engine and curve-fit legacy test modules.
- Targeted Ruff, Pylint error checks on migrated files and the new resolver's
  complexity check passed. A broader Pylint invocation also reported four
  inference findings in unchanged `_point_voltmeter.py`; that file was not
  rewritten as part of this migration.
- Strict Sphinx was built from an isolated docs copy with a fresh generated
  API tree. Corrected an existing one-character heading underline in the usage
  guide. No real hardware or other Qt binding was exercised; no remote CI claim.

## 2026-11-22: Execution parity, monitor caching and refresh

- Added focused state execution parity and plugin refresh modules. Extended
  the existing monitor and trace-catalogue tests; no tests moved or removed.
- Direct scans now honour collection and clearing like generated scans. Both
  scan and sweep paths reset point metadata before evaluating clear filters.
  Tests cover collection flags, measurement filters, repeated execution,
  child failures and restoration of sweep controller polling rates.
- Monitor regressions cover direct/generated/polled reads, inherited and
  mixin hooks, keyword arguments, concurrent reads, independent cache copies,
  exactly-once publication and preservation of the last successful reading.
- Refresh regressions cover scalar outputs/units, configured trace channels,
  open selectors, detached instances, member recursion and widget update order.
- Conda/offscreen Python 3.14.7/PyQt5: the full suite passed 4828 tests with
  two skips using `python -m pytest tests -q --tb=short` with
  `--basetemp=.pytest-runtime/contracts-full`. The final focused run passed
  108 tests, including the final mixin compatibility regression.
- Targeted Ruff, formatter checks and Pylint error checks passed. No physical
  instruments were used; other Qt bindings and remote CI were not exercised.

## 2026-11-22: Configuration-time trace schemas

- Added `tests/unit/plugins/test_trace_catalog_ui.py`; no existing tests moved
  or removed. Its 28 cases cover keyed multi-trace declarations, legacy
  fallbacks, scan/sweep collection schemas, previous-result precedence,
  all Keithley trace families, differential metadata, transpose, auxiliary
  channels and live selector refreshes, including the 2400 electrometer.
- Conda/offscreen Python 3.14.7/PyQt5: 1670 passed and one skipped across
  `tests/unit/plugins`, `tests/unit/core`, `tests/integration/sequence` and
  the existing 6221, 2400, multi-lock-in and curve-fit plugin test modules.
  The final focused schema module passed all 28 tests after adding the
  electrometer-control regression. Hardware acquisition was faked.
- Targeted Ruff and the four Keithley trace docstring structural audits passed.

## 2026-11-20: Mercury IPS status mask regression

- Extended the existing focused Mercury IPS driver tests; no tests moved.
- Covered every defined alarm, mixed defined/undefined flags and ignored
  undefined flags, including the observed firmware status `40000000`.
- Conda/offscreen: all 64 tests passed with
  `python -m pytest tests/unit/instruments/drivers/test_oxford_mercury_ips.py -q --tb=short`.

## 2026-11-19: ITC503 input-scale UI actions

- Extended `tests/unit/ui/panels/test_itc503_input_settings.py` to exercise
  lazy page loading for both controller slots, Read All and Apply button
  actions, offline saved-scale selection and import-failure recovery.
  Existing tests were retained; no tests moved.
- The ITC503 editor now overrides the asynchronous generic input-table paths
  with software-scale reads and writes. Earlier coverage called the synchronous
  helpers directly and missed the inherited hardware-settings handlers.
- Conda/offscreen Python 3.14.7/PyQt5: 56 tests passed across the ITC503 editor,
  asynchronous temperature panel, Lake Shore 340 editor and secondary panel.
  NI scale discovery/import was faked; actual NI-DAQmx access and rig operation
  still require a hardware check.

## 2026-11-18: Hosted plugin complexity follow-up

- Codacy analysis of `1b9eece` reported two new complexity findings in the
  extended 2400 trace and one nested-definition spacing finding.
- Extracted auxiliary-buffer collection, failure cleanup, model selection and
  trigger-control refresh into focused helpers. Acquisition complexity is now
  14 and settings-page complexity 15 (production threshold 15); nested function
  spacing is no longer applicable at the reported location. No exclusions or
  remote ignore flags changed.
- All 76 trace, secondary-meter, UI and SourceMeter-model tests passed locally
  after the refactor on Python 3.14.7/PyQt5. No tests moved or removed.

## 2026-11-18: Combined plugin pre-push validation

- Full Python 3.14.7/PyQt5 run: 4683 passed, 2 skipped, and 43 sandbox
  temporary-path failures. All 43 failed cases passed when rerun with
  `--basetemp=.pytest-runtime/prepush-temp`.
- Split the new DMM validation and electrometer UI capability helpers to keep
  their McCabe complexity within the production threshold. The affected 87
  driver/command/trace tests passed after these behaviour-preserving changes.
- Targeted Ruff passed; Pylint rated the new helpers/commands and affected
  Keithley drivers 10/10. Strict Sphinx passed using a fresh generated API tree
  (the existing untracked tree still contains the obsolete 6845 alias page).

## 2026-11-18: Single-reading 2000/2700 multimeter command

- Added focused command and driver workflow tests in
  `tests/unit/plugins/command/test_read_multimeter_command.py` and
  `tests/unit/instruments/drivers/test_keithley_2000_single.py`. No tests moved.
- Covered both models across all nine measurement functions, exact single-read
  commands, absence of reset/switching/channel-list commands, function-specific
  settings and outputs, actual range readbacks, expression timing, inactive
  controls, persistence, generated execution, reconnect and partial failure.
- Conda/offscreen Python 3.14.7/PyQt5: 85 passed across these files, the existing
  2000 driver, Read Electrometer and plugin-manager tests. Targeted Ruff and the
  focused documentation audit passed; the new UI was visually inspected.

## 2026-11-18: Single-reading electrometer command

- Added `tests/unit/plugins/command/test_read_electrometer_command.py` for the
  new Read Electrometer command: model/function selection, expression timing,
  scalar outputs and units, persistence, generated execution, reconnect,
  partial connection failure and cleanup. No existing tests moved.
- Extended the focused buffered-electrometer driver module with seven cases
  for immediate single-reading setup, fresh reads and malformed responses.
- Conda/offscreen Python 3.14.7/PyQt5: 99 tests passed across the new command,
  electrometer drivers, secondary-meter trace workflows and plugin manager.
  Targeted Ruff and the focused plugin documentation audit passed. The new
  page was visually inspected. Normal editable installation and actual
  entry-point discovery succeeded after the running application was closed.

## 2026-11-18: SourceMeter trace auxiliary electrometer

- Moved the single `TestConfigUi` layout test from
  `tests/test_keithley_2400_plugin.py` to
  `tests/unit/plugins/trace/test_keithley_2400_config.py`, retaining its existing
  checks and adding the Electrometer page. The moved copy and source monolith
  passed together before removing the old copy (55 focused tests).
- The original trace module retains its 22 acquisition/lifecycle tests.
  Added focused electrometer workflow and buffered-driver tests in
  `tests/unit/plugins/trace/test_keithley_2400_electrometer.py` and
  `tests/unit/instruments/drivers/test_keithley_electrometer_buffer.py`.
- Conda/offscreen Python 3.14.7/PyQt5: 127 passed across the trace, point-scan,
  auxiliary-meter, model-selection, set-command and electrometer-driver modules.
  `python -m pytest --collect-only -q` collected 4652 tests successfully.
  Targeted Ruff and `git diff --check` passed. Hardware was not exercised.

## 2026-11-13: Current CI and Codacy review

- Latest main CI passed all four Python/Qt jobs and coverage before this change.
- Removed redundant transport and temperature-test imports. The lock-in
  resistance-output test now evaluates the advertised expression with asteval,
  preserving the numerical assertion without Python's unrestricted eval.
  No tests moved, added or removed.
- Affected five modules: 278 passed on Python 3.14.7/PyQt5 with offscreen Qt
  and a repository-local temporary directory (system temp was inaccessible).
  Ruff passed across src/tests/docs; targeted Pylint W0611/W0404 and Bandit B307
  passed. Import spacing/order fixes also cover the two physics fit functions.

## 2026-11-13: Preserve offset lock-in sensitivity during per-point ranging

- Extended the existing multi-lock-in module with mixed-instrument cases for
  positive/negative manual offsets, automatic X/Y/R offsets and zero offsets.
  Both range directions are checked; an unaffected peer still ranges while
  offset-bearing entries retain their sensitivity, offsets and expansion,
  independently of software offset addition. No tests moved or removed.
- Conda/offscreen PyQt5: 168 passed across
  `tests/test_k6221_multi_sr830_plugin.py`,
  `tests/unit/plugins/trace/test_k6221_lockin_settings.py` and
  `tests/unit/instruments/drivers/test_srs830.py`.
  `git diff --check` passed. Ruff remains unavailable in this environment.

## 2026-11-13: Advertise derived lock-in resistance averages

- Extended existing lock-in tests to evaluate an advertised resistance mean
  against acquired trace data, check ohm units and multiple selected outputs,
  and exclude phase/current inputs and disabled resistance/statistics options.
  No tests moved or removed. Existing voltage output names remain unchanged;
  derived means append `.resistance` to their corresponding output names.
- Conda/offscreen PyQt5: 159 passed across
  `tests/test_k6221_multi_sr830_plugin.py`,
  `tests/unit/plugins/trace/test_k6221_lockin_settings.py` and
  `tests/unit/plugins/trace/test_trace_plugin.py`.
  `git diff --check` passed. Ruff remains unavailable in this environment.

## 2026-11-13: Temperature status-bar connection actions

- Extended the existing asynchronous temperature-panel tests for enabled/disabled
  secondary connection, both-session disconnect, independent failure reporting,
  background execution and menu actions with partial connections. Existing
  connected sessions retain their drivers. No tests moved or removed.
- The legacy status-bar Connect test now waits for background queue completion
  before checking its callback, removing a reproduced timing-dependent failure.
- Conda/offscreen PyQt5 regression selection: 122 passed across
  `tests/unit/ui/panels/test_temperature_panel_async.py`,
  `tests/test_new_ui_widgets.py` and
  `tests/unit/control/test_secondary_temperature_controller.py`.
  `git diff --check` passed. Ruff is unavailable in this environment.

## 2026-11-12: Background temperature-panel operations

- Added `tests/unit/ui/panels/test_temperature_panel_async.py` for blocked
  hardware with a live GUI timer, worker versus GUI thread assertions, queued
  ordering, duplicate coalescing, stale selections/lifecycle results, deleted
  widgets, dropped queued work, failures and retries.
- Moved the legacy null-address disconnect case from
  `tests/test_temperature_control.py` to that module and adapted panel/native
  Apply tests to wait for explicit queue completion. Hardware-command assertions
  are preserved. `wait_temperature_tasks` uses pytest-qt conditions, not sleeps.
- Full single-process offscreen PyQt5 run through Miniforge Conda: 4,538 passed,
  2 skipped. Follow-up controller/UI regressions passed (218 tests); after final
  invalidation, worker-exit and button-state guards, the focused selections passed
  101 and 16 tests. Final collection succeeded: 4,544 tests. Ruff is unavailable.
  No hardware or alternate Qt binding tested.

## 2026-11-12: Primary temperature connection address colour

- Added a regression to the existing lazy-readback panel module reproducing the
  two notifications from `connect_driver`: a new driver followed by its completed
  address metadata. Before the fix, the primary GPIB field stayed CONNECTING.
- The panel now refreshes connection details independently of driver identity,
  while keeping expensive settings reads gated by identity changes. The test
  checks green success, the actual address, no duplicate settings reads and
  disconnected colour reset. No tests moved or removed.
- Panel readback, ITC503/340 input editors, secondary controller and legacy
  temperature tests passed together: 139 tests on offscreen PyQt5 through Conda.
  Ruff and `git diff --check` passed. Markdownlint is unavailable in the environment.

## 2026-11-12: Per-sensor ITC503 NI-DAQmx temperature scales

- Added focused NI scale extraction/validation tests and an ITC503 input-editor
  module covering direction, None, offline snapshots, explicit reload, YAML save
  rollback, slot isolation, restart restoration and editor routing. Extended the
  Oxford driver tests for channel conversion and hardware-selected setpoint/zone
  conversion. No existing tests moved or removed.
- Validation and source references are recorded in
  [the calibration note](2026-11-12-itc503-temperature-scales.md).

## 2026-11-12: ITC503 Auto-PID table early termination

- Extended the existing Oxford driver module with empty, partial and full-table
  wire-command checks through the temperature engine, including a calibration
  offset that must not affect the raw zero sentinel. No tests moved or removed.
- Oxford driver, legacy temperature engine, temperature-controller contracts and
  Oxford transaction tests: 275 passed on offscreen PyQt5 through Miniforge Conda.
  Used a repository-local pytest temporary directory after system-temp access errors.
  Ruff and `git diff --check` passed. Physical instrument readback remains unverified.

## 2026-11-12: Lazy temperature-panel readbacks

- Relocated/adapted the legacy curve-label and eager-connection-read scenarios
  from `tests/test_temperature_control.py` into
  `tests/unit/ui/panels/test_temperature_panel_readbacks.py`. The new focused
  tests replace the eager-read expectation with deferred loading and preserve
  curve-label coverage while adding duplicate-notification, peer connection,
  reconnect, edit-preservation, loading/failed disabled controls and retry checks.
  The remaining legacy temperature module is unchanged.
- Updated native 340 and secondary-panel tests for per-controller input tabs.
  Apply wire-command tests now establish a successful settings read before
  clicking Apply, matching the disabled-until-read editor contract.
- Source and destination modules passed together in the final 243-test
  controller/panel/driver selection on offscreen PyQt5 through Miniforge Conda.
  Full collection succeeded: 4,534 tests. `git diff --check` passed.
  Ruff remains unavailable; physical controller timing needs remote confirmation.

## 2026-11-12: Opt-in GPIB timing capture

- Added focused capture tests in
  `tests/unit/instruments/transport/test_gpib_diagnostics.py` and CLI routing
  tests in `tests/unit/test_main_telemetry.py`. No tests moved or removed.
- Verified disabled capture avoids clock reads, START is flushed before a
  blocked call completes, errors propagate unchanged, swallowed Device Clear
  failures are captured, and CLI options leave Qt arguments intact.
- Conda/offscreen PyQt5 run: 306 passed across these modules, all transports,
  Lake Shore, Oxford temperature and Mercury iPS drivers. An initial native
  SciPy DLL failure was resolved by placing environment DLL paths first.
  Ruff is unavailable. `git diff --check` passed.

## 2026-11-12: GPIB secondary addresses

- Extended the existing GPIB and Mercury iPS modules for shared VISA parsing,
  secondary-address round trips (including zero), optional board/suffix,
  invalid resources and the observed four-component firmware identity.
  The engine connection test now opens `GPIB0::25::1::INSTR` exactly.
  No tests moved or removed.
- Conda/offscreen PyQt5 run of `tests/unit/instruments/transport`,
  `tests/unit/instruments/drivers/test_oxford_mercury_ips.py` and
  `tests/unit/instruments/contracts/test_instrument_locking.py`: 187 passed.
  `git diff --check` passed. Ruff remains unavailable in this environment.

## 2026-11-12: Optional temperature loop telemetry

- Added `tests/unit/control/temperature/test_optional_loop_telemetry.py` for
  native Model 340 monitoring with unsupported targets, disabled-loop query
  suppression, primary/secondary isolation, recovery and connection failure.
  No tests moved or removed.
- Validation and bench limits are recorded in
  `notes/2026-11-12-lakeshore340-monitor-polling.md`.
- Conda/offscreen PyQt5 regression run: 185 passed across the temperature
  control directory, secondary service, Lake Shore drivers and legacy
  temperature-control module. Ruff is unavailable in this environment.

## 2026-11-11: Controller failure waits

- Added focused command/scan/sweep failure checks in
  `tests/unit/plugins/test_controller_failure_waits.py`, worker-exit and bounded
  notification checks in the existing core module, and missing/stuck MAV cases
  in the GPIB module. Temperature timeout fakes now explicitly model a healthy
  controller. No tests moved or removed.
- Combined controller, scan/sweep, secondary-temperature integration, plugin
  and driver checks: 404 passed on offscreen PyQt5 / Python 3.14.10 through
  Miniforge Conda. The final focused run passed 47 checks, including an added
  connection-failure output-reset regression. Ruff remains unavailable.
- Guarantees and unresolved native-call/transaction-lock/shutdown limits are
  recorded in `notes/2026-11-11-controller-failure-waits.md`.

## 2026-11-11: Mercury iPS connection and diagnostics

- Updated the existing focused driver module to native group commands and SET
  acknowledgements, adding engine-to-GPIB connection, failed identity cleanup,
  rejection, unit-scale and alarm regressions. Added the focused UI module
  `tests/unit/ui/panels/test_magnet_connection_errors.py` with managed widgets.
  No tests moved or removed.
- Combined Mercury IPS/iTC, GPIB, magnet engine, diagnostics, constants,
  compliance, target detection and monitor checks: 217 passed on offscreen
  PyQt5 / Python 3.14.10 through Miniforge Conda. Ruff is unavailable.
- Manual evidence and bench limits are recorded in
  `notes/2026-11-11-mercury-ips-driver-audit.md`.

## 2026-11-11: Model 340 polling status correction

- Added six GPIB-backed driver regressions to the existing Lake Shore module:
  normal status flags permit temperature reads; native bit 4 still raises an error.
  No tests moved or removed.
- Driver, GPIB transport and legacy temperature-control checks: 160 passed using
  Miniforge Conda, Python 3.14 and offscreen PyQt5. Ruff is unavailable in that
  environment. Physical instrument confirmation remains outstanding.

## 2026-11-11: Offline Windows User Guide

- Added focused helper/build coverage in `tests/unit/test_user_guide.py` and
  `tests/unit/test_chm_build.py`, plus menu/F1 coverage in
  `tests/integration/app/test_user_guide_menu.py`. No existing tests moved.
- All 10 tests passed using the project Conda environment, offscreen Qt and
  Windows fonts. Tests cover cached guide lifetime, missing files, unsupported
  platforms, compiler success/failure, stale artifacts, menu/F1 dispatch and
  error reporting. Ruff passed for the changed Python files.
- Built a real CHM with HTML Help Workshop, checked its rendering in Windows
  Help Viewer, and verified the guide is present in the built wheel and sdist.

## 2026-11-05: Expression preflight on Python 3.12

- Follow-up CI run 42114333018 passed the repaired preflight checks but exposed
  an intermittent Python 3.14/PyQt5 crash during function-scan widget tests:
  PyQtGraph delivered a resize event to a deleted `LabelItem`.
- Moved the 30 `TestFunctionScanWidget` cases to
  `tests/unit/scan/test_function_scan_widget.py` and retained every constructed
  widget through `managed_qt_widget`, including the recalled-preset preview.
  The two generator factory tests now use the same fixture. Test assertions
  were preserved; no tests added or removed.
- The moved tranche and original module pass together on Python 3.12 and
  3.14/PyQt5: 102 passed on each. The full Python 3.14 coverage run passed:
  4,238 passed, two skipped in 262.40 seconds. Full collection remains 4,240
  tests, confirming that the migration preserves the test inventory.
- Fixed the CI failure in `test_sequence_validation.py`: Python 3.12 marks
  inlined comprehension targets as both local and global, but does not expose
  the newer `Symbol.is_comp_iter()` method. Exclude local symbols when finding
  global reads, including on Python versions that expose the newer flag.
- Added eight scope cases covering list/set/dict comprehensions, generator
  expressions, nested iteration, lambda arguments and true global reads of a
  name also used as a comprehension target. The expressions remain unevaluated.
- All 12 focused tests passed on Python 3.12.14 and 3.14.7 with offscreen
  PyQt5. The full Python 3.12 suite passed: 4,238 passed, two skipped in
  240.29 seconds. No tests moved or removed.

## 2026-11-04: Run selected sequence steps

- Added the previously unused Shift+F5 shortcut to the shared Run Selection
  action. Extended the existing context-menu test with a real Qt keypress;
  the selection and dock-panel modules passed together (95 tests). No tests
  moved or removed.
- Added `tests/integration/app/test_run_selection.py` with 10 focused checks
  covering tree order, complete nested selections without duplicates, child-only
  execution, context-menu dispatch, empty selections, duplicate submission,
  successful disposal, failure/stop retention, and edited/saved/closed panes.
- No existing tests moved or removed. Widgets use `managed_measurement_app`
  for deterministic shutdown and Qt teardown.
- Pre-push full local suite: 4,212 passed, two skipped, and two Multi-SR830
  UI selection tests failed in the combined run. Isolated the cause to the
  shortcut test retaining synthetic Shift state in offscreen Qt. Explicitly
  releasing Shift restored both tests; the new module followed by all 96
  Multi-SR830 tests passed together (106 tests).
- Codacy found a redundant `_item_to_step` definition shadowed by the existing
  helper later in DockPanel. Removed the duplicate and reused the existing
  conversion helper. The selection/dock/clipboard regression selection passed
  (98 tests), as did targeted Pylint E1120 and Ruff checks.
- Offscreen Python 3.14 / PyQt5 regression selection: 232 passed, covering the
  new module, multiple sequences, unsaved changes, sequence display preferences,
  dock panel/clipboard, and sequence engine. Used the project Conda environment,
  Windows fonts, `-p no:cacheprovider`, and a workspace `--basetemp` because the
  system pytest temporary directory was inaccessible. Ruff check/format and
  `git diff --check` passed. Hardware and other Qt bindings were not tested.

## 2026-11-03: Native Pulse Delta trace

- Extended the focused plugin tests for integrated cycle feedback: 50/60 Hz
  pre-pulse delay, post-pulse low time, duty-cycle changes, invalid short cycles
  and expression previews. No existing tests moved or removed.

- Added focused driver and trace-plugin modules for native Pulse Delta commands,
  corrected buffer acquisition, repeated sweeps, persistence, failure cleanup and
  the live pulse timing preview. No legacy tests were moved or removed.
- Qt configuration pages use `managed_plugin_config_tabs` for deterministic
  teardown. Evidence and bench checks are in
  [the implementation note](2026-11-03-keithley-pulse-delta.md).

## 2026-11-01: Qt logging callback lifetime and Python 3.12 CI

- Run 41319437556 crashed in both Python 3.12 Qt jobs during cyclic GC in
  managed_qt_widget, inside SequenceEngine's parent-destroyed logging callback.
  Both Python 3.14 jobs passed.
- Replaced the callback's strong handler capture with a weak reference, preserving
  logger detachment for live handlers without retaining or resurrecting cleared
  handlers during native QObject teardown. No global cleanup changes.
- Added three core lifecycle regressions for independent closed-handler collection,
  native-parent deletion with logger isolation, and shutdown-engine reclamation.
  The first test fails against the original callback. No tests moved or removed.
- Focused validation: 207 passed, one skipped with offscreen PyQt5/Python 3.14.
  The crash-adjacent SaveCommand node and three new tests also passed in three
  fresh subprocesses (four passed per run). Ruff and git diff --check passed.
- Follow-up: run 41321318273 confirmed that a weak capture alone still crashes
  in both Python 3.12 jobs. Explicit handler close now disconnects the parent's
  destroyed signal callback before cyclic GC can invoke it. Added a fourth
  regression that fails without this disconnection and preserves native-parent
  fallback cleanup, logger isolation and engine reclamation.
- The stronger repair passes 105 focused tests (one skipped) on both Python 3.12
  and 3.14. Python 3.12 uses a project-local virtual environment with inherited
  scientific dependencies and its own Qt/Python packages; no existing environment
  was modified. The earlier weak-only revision passed 4,157 full-suite tests on
  Python 3.14, illustrating why hosted Python 3.12 confirmation is required.
- Full-suite coverage and the four hosted matrix jobs must validate the repair;
  the original Python 3.12 environment lacked the required Qt dependencies.

## 2026-11-01: Plot Points polar and surface failure recovery

- Added 70 worker regression cases across polar, XYZ, XYZ + value and XY intensity
  inputs, plus four unit cases preserving display-error and interruption behaviour.
  No tests moved or removed.
- Missing fit traces, NaN scalars/NumPy scalar arrays, absent attributes and
  expression runtime errors are logged and skipped before submission. Worker
  tests verify subsequent script statements run and surface updates remain atomic.
- Validation: 277 passed across fit recovery, Plot Points, Plot Trace, polar and
  surface suites, with offscreen PyQt5 in the project Conda environment using
  --basetemp=.pytest-runtime/points-fit-recovery-final. Ruff and git diff --check
  passed. Hosted CI and other Qt bindings were not run.

## 2026-11-01: Curve-fit failure recovery

- Added 49 regression cases across fitting, missing-expression and real-worker
  fit/plot recovery tests. No tests moved or removed.
- Covers invalid inputs and settings, result-construction errors, stale-output
  replacement, keyboard interruption, missing XY/polar/surface fit outputs and
  successful execution of subsequent script statements.
- Validation: 286 passed in the affected curve-fit, Plot Trace, polar and surface
  suites with offscreen PyQt5 in the stoner_measurement Conda environment, using
  --basetemp=.pytest-runtime/curve-fit-recovery-complete. Ruff and git diff --check
  passed. Hosted CI and other Qt bindings were not run.

## 2026-10-10: Polar display and angle-first plotting forms

- Startup follow-up: added two attachment regressions for saved XY commands
  with the polar display and legacy plot facade active. Both commands retain
  bindings and can select polar without creating incompatible axes. Focused
  command/polar/surface/menu regressions: **166 passed**. No tests moved.

- Follow-up: two parameterised configuration-page checks verify that polar
  controls use available height in both commands, retain compact spacing, and
  return to XY. No test modules moved or removed.
  Focused command/surface/polar regressions: **177 passed**.

- Added `tests/unit/ui/test_polar_canvas.py` and
  `tests/integration/sequence/test_polar_plot_commands.py` with scoped widget
  and complete configuration-page ownership. No tests moved or removed.
- Covered angle-first projection, clockwise/top-zero command defaults, source
  unit conversion, raw-state persistence, uncertainties, worker execution,
  capability-aware switching, invalid inputs, manual view replay and teardown.
- Updated prospective polar contract and registry expectations; Cartesian and
  cylindrical/spherical ordering remains unchanged. The 27 dedicated cases
  pass. Full suite with coverage: **4,002 passed, 2 skipped**. Full validation is
  recorded in `notes/2026-10-10-polar-display.md`.

## 2026-10-10: GUI-thread collection after managed widget teardown

- `managed_qt_widget` releases its final loop variable and collects Python
  cycles on the GUI thread after scoped widget deletion and deferred events.
- Added `tests/unit/ui/test_qt_widget_lifecycle.py` to verify cyclic wrappers
  are reclaimed and finalized on the GUI thread without changing automatic GC
  settings. No tests moved or removed.
- Regression and original plot-service module: **9 passed**. Three fresh
  integration runs with coverage: **87 passed, 1 skipped** each. Initial full
  suite: **3,974 passed, 2 skipped**. Final full suite including the new test
  and last-reference fix: **3,975 passed, 2 skipped** with coverage. Hosted-CI
  boundary is recorded in `notes/2026-10-10-ci-qt-cycle-collection.md`.

## 2026-10-06: Plot Trace automatic surface identity regression

### Follow-up: clear-and-switch compatibility recovery

- Added real-menu cases in `tests/integration/app/test_plot_display_menu.py`
  exercising both Cancel and Clear and switch, button defaults, diagnostic
  details, checkmarks, retained plots and discarded canonical samples.
- Added atomic reset success/failure cases to
  `tests/unit/ui/test_plot_display_replacement.py`; extended busy-engine coverage
  to reset requests. No tests moved or removed. All widgets use managed ownership.
- Focused menu/replacement/host/surface/command/axis-removal validation passed
  **76 tests** with offscreen PyQt5 and Windows fonts, using
  `--basetemp=.pytest-runtime/display-reset-final`. Ruff check/format and normal
  `git diff --check` pass; mypy passes for the display host. Alternative Qt bindings
  and live instrument acquisition are outside this local validation.

### Follow-up: automatic re-gridding of surface rows

- Added `tests/unit/core/test_plotting_regrid.py` for duplicate mean/first/last
  reduction, round-off repeats, interpolation of Z/value, bounds policies,
  nearest valid boundary/error pairing, NaN gaps, independent-error propagation,
  single-coordinate rows, invalid coordinates and strict-mode behaviour.
- Extended surface-command integration coverage for full 501-point triangle
  traces in all three surface forms, exact reuse of mismatched grids after
  renderer replay, clear/new-run resets, strict validation and settings persistence.
  The original manual branch-selection case is replaced by automatic preparation
  coverage and an explicit strict-mode rejection case.
- Final helper/command/core/native-adapter/canvas plus legacy XY and service
  verification: **266 passed** on offscreen PyQt5 with Windows fonts, using
  `--basetemp=.pytest-runtime/regrid-final`. Ruff check/format and normal
  `git diff --check` pass; mypy passes on helper/service. No physical magnet,
  interactive GPU or alternative Qt-binding validation is claimed.

- Added five regression cases to
  `tests/integration/sequence/test_plot_surface_commands.py`: empty, missing and
  whitespace saved IDs produce unique persistent identities shared across worker
  loop slices; clearing a loaded ID stays stable across executions; the reported
  501-point triangle rejects repeated current cells and its descending branch
  retains two complete rows. Extended invalid-request coverage to an explicit
  expression returning whitespace. No tests moved or removed.
- Validation uses the project Conda environment, offscreen Qt and Windows fonts.
  Final command/core/native-adapter checks passed 60 cases on Python 3.14.7 /
  PyQt5 5.15.11 / Qt 5.15.15. Ruff check and format checks passed for the three
  changed Python files; normal repository `git diff --check` passed.
  This does not validate physical magnet hardware or the hosted Qt matrix.

## 2026-10-02: Native Cartesian XYZ and XY intensity displays

### Follow-up: discoverable Cartesian axis removal

- Added a plot context-menu `Remove Axis` submenu with individual extra-axis
  actions and `Remove All Extra Axes`. Reuses existing removal semantics:
  default bottom/left axes stay, trace samples are retained/reassigned and
  anchored markers are removed. Existing Configure Axes removal remains.
- Added two managed-widget cases in
  `tests/unit/ui/widgets/test_plot_axis_removal.py` covering reassignment,
  marker cleanup, public/exported axis descriptions and removal enabling an
  empty Cartesian-to-intensity-to-XYZ switch. Updated the existing context-menu
  assertion; no tests moved or removed. XY data must still be cleared before
  changing to a renderer that cannot accept its binding.
- Validation: axis-removal, plot-widget, mouse-axis and display-replacement
  modules passed **127 tests** in the project Conda environment with offscreen
  PyQt5 and Windows fonts. Ruff check/format and `git diff --check` passed.

- Added 19 adapter/geometry cases in `tests/unit/ui/test_surface_canvas.py`,
  10 real command/replacement/configuration cases in
  `tests/integration/app/test_surface_displays.py` and one optional native GPU
  case in `tests/integration/app/test_surface_display_opengl.py`. Added one
  registry duplicate-entry regression and extended bundled-factory discovery
  expectations. No existing tests were moved or removed. Owned widgets and all
  configuration pages use the shared managed fixtures.
- Renderers negotiate surface version one and retain exact cells incrementally.
  A 1001-cell test proves no snapshot/repaint occurs per incoming point. Native
  geometry tests prove missing/NaN rectangles do not acquire triangles; an
  intensity pixel test distinguishes measured zero, missing cells and NaNs.
  Real worker trace/serpentine point loops, compatible replay, rejected switches,
  cached configuration refresh, colour limits and saved camera/zoom are covered.
- Full offscreen verbose runs: **3910 passed, two skipped** (72.43 and 72.86 s):
  `pytest -vv --tb=short -p no:cacheprovider
  --basetemp=.pytest-runtime/surface-displays-final`. Final log:
  `.pytest-runtime/surface-displays-final.log`. One skip is the existing suite
  skip; the native GPU test deliberately skips on Qt's offscreen platform.
- Native Windows GPU framebuffer test passed twice, including after scene
  cleanup changes: `QT_QPA_PLATFORM=windows pytest -q
  tests/integration/app/test_surface_display_opengl.py`. A hidden native context
  reported NVIDIA OpenGL 4.6.0; mesh, point and axis-line pixels were verified
  without GL errors. GLTextItem's widget/QPainter path and interactive mouse
  gestures are outside this hidden-framebuffer proof. Local binding is PyQt5
  5.15.11 / Qt 5.15.15, Python 3.14.7, PyQtGraph 0.14.0 and PyOpenGL 3.1.10;
  hosted PyQt6 validation remains outstanding.
- Quiet full-suite invocations intermittently abort with a Qt access violation
  while a plotting worker waits for completion. The affected integration prefix
  passes separately (74 passed/one skip before the final settings cases), and
  the crash also reproduces with all three new renderer test modules excluded
  (`.pytest-runtime/surface-lifecycle-baseline.log`). The precise native cause
  is unresolved; successful verbose runs do not establish a fix for quiet mode.
  Adapter shutdown was made idempotent, callbacks use owned Qt slots, and the
  widget property avoids a self-reference cycle. No global teardown or exception
  suppression was added.
- Focused adapter/native workflow/registry checks passed 38 cases before adding
  two saved-factory preference cases. Ruff check/format, mypy on four display
  modules and `git diff --check` pass. Fresh-interpreter discovery confirms no
  eager renderer/OpenGL import. Editable metadata includes three display entry
  points and PyOpenGL; project and all three Conda files plus the recipe agree.
- User documentation and both design plans now describe delivered features,
  linear-axis/uncertainty/marker limits and validation boundaries. Incremental
  Sphinx rebuild passes with five existing import warnings; a clean build retains
  the established 497-warning baseline. A wheel build succeeds; its three new
  renderer modules, display entry points and PyOpenGL requirement were verified.
  The only added runtime dependency is
  PyOpenGL, chosen by the user; temporary Matplotlib packages were removed.

## 2026-10-02: Plot command XYZ/intensity bindings and live display controls

- Added 19 surface-contract cases in `tests/unit/core/test_plotting_surfaces.py`
  and 25 worker/configuration/replay workflows in
  `tests/integration/sequence/test_plot_surface_commands.py`. No existing tests
  moved or removed. Cached plugin tabs use `managed_plugin_config_tabs`, and
  test displays/services use scoped managed Qt ownership.
- Verified explicit fixed-Y trace slices, multiple XYZ/intensity point sources,
  serpentine cell mapping, duplicate/reacquisition policy, run reset, metadata,
  immutable source capture, missing values, incremental storage, saved generated
  actions, headless execution, transactional replay/refusal and failure rollback.
  Configuration checks cover capability/axis changes, preserving unsupported
  saved forms, source-catalogue refresh and ignoring data-only notifications.
- Full suite: **3,880 passed, one skipped**, 3,881 collected, 95.11 seconds:
  `pytest -q --tb=short -p no:cacheprovider
  --basetemp=.pytest-runtime/plot-command-extensions-full`. Log:
  `.pytest-runtime/plot-command-extensions-full.log`. Final focused regression
  after documentation/import cleanup: **212 passed**.
- Ruff check/format, focused mypy (seven source files), `git diff --check` and
  15 contract doctests passed. Sphinx built with its existing 497 warnings.
  Rendered/inspected both XYZ pages at 540px width and corrected narrow nested
  editors before delivery. Used project Conda, Python 3.14.7 and offscreen
  PyQt5 5.15.11 with Windows fonts. No cross-binding CI/GPU claims.
- Stages 1/2 handover and extension semantics:
  `notes/2026-10-01-plot-command-extension-plan.md`. Production intensity/3D
  factories remain stages 3/4 and must explicitly negotiate surface support.

## 2026-10-01: Plot display author guide and final handover Stage 5

- Added two cases in `tests/integration/app/test_plot_display_example.py`.
  They load the exact downloadable factory example, simulate installed discovery,
  run existing trace/point commands on the engine worker inside MainWindow,
  append data, replay through Cartesian and reject an incompatible marker
  snapshot. No existing tests moved or removed; windows use managed Qt ownership.
- Focused example/host/registry/replacement/menu checks: **36 passed**.
- Full suite: **3,836 passed, one skipped**, 3,837 collected, 71.44 seconds:
  `pytest -q --tb=short -p no:cacheprovider
  --basetemp=.pytest-runtime/plot-stage5-full`. Output:
  `.pytest-runtime/plot-stage5-full.log`.
- Ruff check/format, focused mypy (11 source files) and `git diff --check` passed.
  All 15 contract doctests and the command plan's XYZ trace-slice example passed.
  Sphinx built the guide/downloadable example with the existing 497-warning
  baseline. Used project Conda, Python 3.14.7, offscreen PyQt5 5.15.11 and fonts.
  No hosted cross-binding CI or GPU validation is claimed.
- All five foundation stages are complete; handover:
  `notes/2026-10-01-plot-display-stage5.md`. The command-extension plan records
  single-loop trace slices, nested-loop points and which plotting APIs to reuse;
  optional surface controls, grouping/topology and renderers remain future work.

This is the historical migration log for the test-suite restructure. Durable
test layout and philosophy guidance lives in `notes/testing_guidelines.md`.

This document records the test-suite restructure so future Codex sessions can
continue without rediscovering the same coverage map.

## 2026-10-01: Plot replacement, settings and UI Stage 4

- Added 12 cases in `tests/unit/ui/test_plot_display_replacement.py` and two
  menu workflows in `tests/integration/app/test_plot_display_menu.py`. No
  existing tests moved or rewritten; old and failed candidate teardown stays
  scoped to host-owned adapters/widget containers.
- Verified explicit Cartesian state round trips through a non-PyQtGraph test
  adapter: data/errors, source bindings/metadata and auxiliary channels, user
  styles/titles, hidden traces, named axes, scales/ranges, active axes, exact
  legend height and marker IDs/anchors. Covered idle engine/queue refusal,
  hydration/capability failure rollback, generation advancement, unsupported
  style retention, restart settings without arrays, corrupt settings fallback
  and View-menu selection/refusal feedback.
- Focused legacy plotting, engine and application regression: 294 passed.
  Final replacement/menu selection: 14 passed.
- Final full suite: **3,834 passed, one skipped**, 3,835 collected, 69.37 seconds;
  `pytest -q --tb=short -p no:cacheprovider
  --basetemp=.pytest-runtime/plot-stage4-full`. Output is retained locally in
  `.pytest-runtime/plot-stage4-full.log`.
- Changed-file Ruff check/format, focused mypy (11 source files) and
  `git diff --check` passed. The plotting page's 15 doctest examples passed;
  Sphinx built successfully with the existing 497-warning baseline.
- Used project Conda, Python 3.14.7, offscreen PyQt5 5.15.11 and Windows fonts.
  No other Qt binding, hardware or GPU renderer validation is claimed.
- Handover: `notes/2026-10-01-plot-replacement-stage4.md`. The replaceable
  Cartesian foundation is complete; further production displays remain separate.

## 2026-10-01: Plot display host and factories Stage 3

- Added ten registry cases and ten host cases under
  `tests/unit/ui/test_plot_display_registry.py` and
  `tests/unit/ui/test_plot_display_host.py`; no existing tests moved or rewritten.
  Host-owned services shut down before scoped adapter/widget teardown.
- Covered lazy factory discovery, bundled fallback without installed metadata,
  import/version/ID failures, startup selection fallback, interface validation,
  partial widget cleanup, worker ownership, close/cancellation and a minimal
  portable display receiving real engine trace/point commands inside MainWindow.
  Cartesian compatibility checks cover eager named axes and point-label edits
  retaining their observable rename signal while using the service queue.
- Initial focused gate: 47 passed. The portable axis refinement passed 144
  producer/service/host tests; the final host selection passed all ten cases.
  Initial full suite: 3,819 passed, one skipped (70.12 seconds).
- Final full suite including the label-edit repair: **3,820 passed, one skipped**,
  3,821 collected (82.40 seconds), using
  `pytest -q --tb=short -p no:cacheprovider
  --basetemp=.pytest-runtime/plot-stage3-final`. Local output is retained at
  `.pytest-runtime/plot-stage3-final.log`.
- Mypy passed for ten source files covering display interfaces, host, registry,
  factory, service and bridge. Changed-file Ruff check/format and
  `git diff --check` passed. All 15 plotting doctest examples passed; Sphinx
  built successfully with the existing 497-warning baseline.
- Source entry-point registration was verified; installed editable metadata
  currently has no entries in the new group. No install refresh was performed.
  The bundled source fallback and isolated third-party discovery are tested.
- Used the project Conda environment, Python 3.14.7, offscreen PyQt5 5.15.11
  and Windows fonts. These results do not claim hosted cross-binding CI.
- Handover: `notes/2026-10-01-plot-host-stage3.md`. Live replacement/replay and
  versioned display settings remain Stage 4 work.

## 2026-10-01: Plot service routing Stage 2

- Added 15 service cases in `tests/unit/core/test_plotting_service.py` and eight
  real engine/compatibility workflows in
  `tests/integration/sequence/test_plot_service_commands.py`. Existing tests
  were not moved or rewritten. The tests use managed widget ownership and
  release the borrowed plot service before Qt teardown.
- Coverage includes GUI-only rendering from workers, request ordering and
  exactly-once completion, immutable data, metadata/style acknowledgement,
  invalid/unsupported requests, renderer failures, bounded pending work,
  headless execution, pause/stop/timeout/shutdown, repeated endpoint attachment,
  legacy keyword/return-value semantics and saved/generated command execution.
- Complete-suite validation: **3,800 passed, one skipped**, 3,801 collected;
  `pytest -q --tb=short -p no:cacheprovider
  --basetemp=.pytest-runtime/plot-stage2-full` (69.89 seconds). Used the project
  Conda environment, Python 3.14.7, offscreen PyQt5 5.15.11 and Windows fonts.
  This does not establish the other Qt bindings' CI results.
- Focused mypy for `core/plotting` and `ui/plotting_bridge.py` passed (five files).
  Changed-file Ruff check/format and `git diff --check` passed; all 15 plotting
  documentation doctest examples passed. Sphinx retains unrelated existing
  API documentation warnings, as recorded in Stage 1.
- The implementation and next-stage boundaries are in
  `notes/2026-10-01-plot-service-stage2.md`. Host/factory discovery and display
  replacement are not implemented by this stage.

## 2026-10-01: Plot display contract Stage 1

- Added `tests/unit/core/test_plotting_contracts.py` with 41 cases for owned
  immutable array/metadata snapshots, malformed shapes, generalised coordinate
  bindings and units, spherical conventions, independent intensity, capability
  rejection, markers, axis ranges and terminal results. No existing tests moved
  or changed; application plotting remains on the original implementation.
- Pre-change baseline: 262 passed across the Cartesian plot widget, mouse axes,
  plot trace/point/clear/marker commands, extremum transform and main window.
- New contracts plus the same baseline: 303 passed. After refining snapshot
  output typing, the 41 contract cases passed again. Commands used the project
  Conda environment with offscreen PyQt5 5.15.11 and Windows fonts, Python 3.14.7.
- `python -m doctest -v docs/plotting_contracts.rst`: 15 examples passed.
  `mypy src/stoner_measurement/core/plotting --follow-imports=silent` passed;
  Ruff check and format apply to the new package and test module.
- Full collection: 3,778 tests with `pytest --collect-only -q -p no:cacheprovider`.
  The focused combined run used `-q --tb=short -p no:cacheprovider` and
  `--basetemp=.pytest-runtime/plot-stage1-final`; collection output is retained
  locally at `.pytest-runtime/plot-stage1-collection.txt`.
- Fresh-process contract import loaded neither PyQtGraph nor OpenGL. Records
  contain no widgets; existing package-level Qt imports are unchanged.
- Sphinx HTML build completed with exit code 0. The new page's title warning
  was corrected. Existing API documentation still warns about obsolete
  `core.sequence`/`core.runner` imports and other existing source/stub formatting;
  this is not a warning-free documentation baseline. Markdownlint was unavailable
  in the installed tools; Markdown spacing, links and line lengths were checked
  locally. Generated autosummary sources were removed after the build.
- The API examples are in `docs/plotting_contracts.rst`; compatibility, consumer
  inventory and state ownership are in `notes/2026-10-01-plot-contract-stage1.md`.
  Stage 2 dispatcher, tickets, pause/stop delivery and renderer lifecycle are not
  implemented or claimed as tested by these record tests.

## 2026-10-01: SR830 auto-function completion deadlines

- Extended `tests/unit/instruments/drivers/test_srs830.py` with simulated slow
  completion, active time-constant readback, bounded timeout, transport-timeout
  preservation, explicit-deadline and connection-failure cases. No tests moved.
- Focused driver run: 34 passed using `conda run -n stoner_measurement pytest
  tests/unit/instruments/drivers/test_srs830.py -q --tb=short -p no:cacheprovider
  --basetemp=.pytest-runtime/sr830-auto`. Ruff passed for the driver and tests.
- Related driver, lock-in contract and multi-lock-in plugin regressions: 163
  passed in the project Conda environment with offscreen PyQt5. The run covered
  the SR830/SR7265 driver modules, lock-in exports, per-lock-in settings and
  `tests/test_k6221_multi_sr830_plugin.py`. `git diff --check` passed.
- Timing policy and remaining bench checks are in `notes/sr830_autosensitivity.md`.

## 2026-09-23: Lock-in reset selection and conditional overload retry

- Extended `tests/unit/plugins/trace/test_k6221_lockin_settings.py` to cover
  reset defaults and persistence, independent checkbox edits, connection and
  configuration resets, and transient/persistent overload retry timing.
- Updated the legacy plugin UI row-count expectation; no tests were moved.
- Validation: the focused settings module and
  `tests/test_k6221_multi_sr830_plugin.py` passed all 121 tests through the
  project Conda environment with offscreen Qt (PyQt5). No hardware validation.

## 2026-09-15: Plot legend sizing and scrollbar contrast

- Updated the existing plot-widget height check for a compact, resizable legend
  with room for its horizontal scrollbar. Added coverage that resizing survives
  adding and clearing traces; no tests were moved.
- Verified the plot-widget and theme-contrast modules: 114 passed. Rendered dark
  and light previews to check scrollbar visibility and the plot/legend divider.
- Scrollbar thumb/track contrast measures 6.14:1 in dark mode and 5.34:1 in light
  mode; hover/pressed contrast is 5.08:1 and 4.51:1 respectively.

## 2026-09-14: Per-lock-in settings and fresh overload checks

- Added 15 focused cases in
  `tests/unit/plugins/trace/test_k6221_lockin_settings.py` for legacy JSON
  migration, independent controls/configuration/readback, current-input ranges
  and units, range rounding, and cleared versus reasserted overload flags.
- Updated affected expectations in `tests/test_k6221_multi_sr830_plugin.py`;
  its remaining lifecycle/acquisition/UI coverage remains in that legacy file.
  Added the native inverted-B command test to the SR7265 driver unit tests.
- Validation through `conda run -n stoner_measurement`, with
  `QT_QPA_PLATFORM=offscreen` and `QT_QPA_FONTDIR=C:\Windows\Fonts`:
  `pytest tests/unit/plugins/trace/test_k6221_lockin_settings.py
  tests/test_k6221_multi_sr830_plugin.py
  tests/unit/instruments/drivers/test_sr7265.py
  tests/unit/instruments/drivers/test_srs830.py
  tests/unit/instruments/contracts/test_lockin_amplifier_exports.py -q --tb=short`
  passed all 144 tests. Full collection found 3,613 tests; Ruff passed for the
  changed plugin, SR7265 driver, and affected test modules. No bench validation
  was performed.

## Current Baseline

### 2026-09-16: Keithley DC point scan and set commands

- Follow-up: added `tests/unit/plugins/state/test_point_voltmeter.py` covering
  independent controls and persistence in scan/set, capability changes, legacy
  182 defaults, unsupported operations and runtime expressions. Updated the
  point-scan meter doubles to report real driver capabilities. Related point,
  set and trace tests: 125 passed, exit code 0; Ruff passed. No tests moved.

- Added focused modules `tests/unit/plugins/state/test_k6221_point_scan.py` and
  `tests/unit/plugins/command/test_keithley_set.py`. No legacy tests moved.
- Coverage includes independent optional meters, source-only schema, held DC
  behavior, resource ownership and failure cleanup, JSON/UI, expressions and
  generated sequence lifecycle. Pulsed-current plugins and standalone 6221
  trigger output are explicitly deferred.
- Related regression run: 168 passed with exit code 0, covering both new test
  modules, existing 2400 point/trace tests, 6221 trace/secondary tests and
  Reconfigure tests. Ruff passed for the new modules and package exports.
  New entry points were loaded from installed metadata. No real-instrument
  validation was performed.

### 2026-09-14: Reconfigure and shared lifecycle contract

- Added `tests/unit/plugins/command/test_reconfigure_command.py` with 22 cases
  covering selection unions, optional startup suppression, removal and disable
  rebuilding, JSON/rename preservation, standalone generated scripts, runtime
  conditional/loop behavior, fresh-run readiness, and reconnect cleanup.
- Resource tests cover repeated calls, partial connection failure, cleanup
  failure preventing replacement, failed configuration invalidating readiness,
  and the concrete 6221/lock-in plugin releasing previous driver instances.
- No legacy tests moved. Full offscreen suite: **3,631 passed, 1 skipped**
  (`conda run -n stoner_measurement pytest -q --tb=short`). Three additional
  focused cases were then added; all **22** Reconfigure cases passed together.
  Ruff passed for the changed lifecycle, engine, UI and command modules.
- Refreshed the editable installation with
  `pip install --no-user --no-deps --no-build-isolation -e .` through the
  project Conda environment and verified the Reconfigure entry point loads.
- Real hardware reconnection remains a bench-validation boundary. Resource
  tests use fake transports/drivers and do not establish instrument timing.

Baseline command, run from the repository root:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement pytest --cov=stoner_measurement --cov-report=json:coverage.json --cov-report=term-missing
```

Latest observed result:

- Coverage artifact timestamp: 2026-07-21T15:25:56.
- Combined branch-aware coverage: 76%.
- Statement coverage: 80%.
- Branch coverage: 58%.

Latest rerun note:

- The 2026-07-21 local rerun emitted `coverage.json` with the totals above, but
  pytest exited non-zero after a Windows fatal access violation in the
  Qt/IPython stack during teardown. Treat pass-count status as unverified until
  a stable rerun completes.

The lower branch coverage means new tests should prefer branch/edge cases over
more happy-path assertions for already-covered code.

## Target Layout

```text
tests/
  unit/
    scan/
    sweep/
    instruments/
      transport/
      drivers/
      contracts/
    plugins/
      command/
      trace/
      transform/
      state/
      monitor/
    ui/
      widgets/
      panels/
      dialogs/
    control/
      magnet/
      motor/
      temperature/
    core/
  integration/
    app/
    sequence/
    plugin_workflows/
  fixtures/
    fake_instruments.py
    fake_transports.py
    qt_helpers.py
    plugin_factories.py
```

## Hot Test Files

These files carry too much unrelated behavior and should be split by module or
contract as they are touched:

| File                             | Tests | Lines | Suggested split                                           | Status                                        |
| -------------------------------- | ----: | ----: | --------------------------------------------------------- | --------------------------------------------- |
| `tests/test_new_ui_widgets.py`   |   139 |  1876 | `unit/ui/widgets/`, `unit/ui/panels/`, `integration/app/` | In progress; SI spin box moved in pass 23     |
| `tests/test_curve_fit_plugin.py` |   109 |  1241 | keep focused, but split UI/config from fit execution      | Open                                          |
| `tests/test_sequence_engine.py`  |   100 |   906 | `unit/core/` and `integration/sequence/`                  | Open                                          |
| `tests/test_instruments.py`      |   452 |  4692 | `unit/instruments/drivers/` plus shared driver contracts  | Complete; removed in pass 22                  |
| `tests/test_command_plugin.py`   |   256 |  3244 | `unit/plugins/command/test_<command>.py`                  | Complete; removed in command-plugin migration |
| `tests/test_plugin_subtypes.py`  |   121 |  1092 | plugin contracts plus subtype-specific unit files         | Complete; removed in plugin-subtype migration |

## Cold Coverage Spots

Ranked by missed lines plus missed branches:

| Module                                             | Coverage | Debt | Recommended approach                                                             |
| -------------------------------------------------- | -------: | ---: | -------------------------------------------------------------------------------- |
| `ui/value_watch.py`                                |      29% |  663 | Unit-test model/state transitions and threshold formatting before widget flows   |
| `ui/widgets/round_dial.py`                         |      44% |  532 | Parametrize modes, label placement, collision handling, and color/theme branches |
| `ui/dock_panel.py`                                 |      66% |  425 | Split tree-model behavior from drag/drop and selection integration               |
| `ui/temperature_panel.py`                          |      73% |  414 | Extract/test state helpers; add thin Qt signal and chart-refresh tests           |
| `ui/plot_widget.py`                                |      80% |  322 | Cover axes-dialog branches, context-menu actions, and persistence wiring         |
| `app.py`                                           |      67% |  316 | Add focused app-shell tests for action wiring and plugin-tree edge cases         |
| `ui/magnet_panel.py`                               |      77% |  255 | Test state rendering, limits handling, and command enablement with fake engine   |
| `temperature_control/engine.py`                    |      67% |  242 | Contract tests for driver connection, error paths, and state transitions         |
| `ui/pressure_panel.py`                             |      69% |  225 | Add fake-engine panel tests for state rendering, limits, and button gating       |
| `plugins/trace/k6221_multi_sr830.py`               |      80% |  212 | Fill branch cases around config validation and UI callbacks                      |
| `instruments/eurotherm/temperature_controllers.py` |      70% |  197 | Add driver contract tests for parsing, limits, and error-reporting branches      |
| `magnet_control/engine.py`                         |      73% |  194 | Add fake-driver state transition and failure-path tests                          |
| `instruments/transport/gpib_transport.py`          |      46% |  173 | Mock PyVISA resources under a transport contract                                 |

## Migration Rules

- Move tests by behavior, not by old filename.
- Prefer one test module per production module unless a contract file covers a
  family of implementations.
- Keep slow app-level workflows under `tests/integration/`.
- Keep widget construction, signal, and property synchronization tests under
  `tests/unit/ui/`.
- Use contract helper functions for repeated interfaces:
  - transport open/read/write/error behavior
  - instrument identity, validation, query/write mapping
  - plugin JSON/config/generated-code/lifecycle behavior
  - monitor/state plugin connect/read/reported-values behavior
- When adding coverage to cold UI modules, first look for extractable pure
  helpers. Avoid testing large panels only through full application workflows.
- Keep `QT_QPA_PLATFORM=offscreen` for Qt test runs.
- Use `conda run -n stoner_measurement ...` for every project command.

## Suggested CI Buckets

```text
fast unit: non-Qt logic, contracts, serializers
qt unit: widgets/panels/dialogs with offscreen Qt
integration: app/plugin workflow tests
coverage: combined report
```

Possible commands:

```powershell
conda run -n stoner_measurement pytest tests/unit
conda run -n stoner_measurement pytest tests/unit/ui
conda run -n stoner_measurement pytest tests/integration
conda run -n stoner_measurement pytest --cov=stoner_measurement --cov-report=term-missing
```

## Completed In First Migration Pass

- Created the target directory skeleton.
- Moved the first low-risk widget tests to `tests/unit/ui/widgets/`.
- Verified nested pytest discovery for the migrated tests.

- Moved:
  - `tests/test_percent_slider.py` -> `tests/unit/ui/widgets/test_percent_slider.py`
  - `tests/test_si_combo_box.py` -> `tests/unit/ui/widgets/test_si_combo_box.py`
  - `tests/test_visa_resource_widget.py` -> `tests/unit/ui/widgets/test_visa_resource_widget.py`

## Completed In Second Migration Pass

- Moved `tests/test_round_dial.py` to `tests/unit/ui/widgets/test_round_dial.py`.
- Split `tests/test_ui.py` into:
  - `TestDockPanel` -> `tests/unit/ui/panels/test_dock_panel.py`
  - `TestPlotWidget` -> `tests/unit/ui/widgets/test_plot_widget.py`
  - `TestConfigPanel` -> `tests/unit/ui/panels/test_config_panel.py`
  - `TestMainWindow` -> `tests/integration/app/test_main_window.py`
- Removed the old monolithic `tests/test_ui.py`.
- Normalized one plot-widget assertion to expect the real ellipsis glyph in
  `"Configure Axes…"`'s UI label.
- Verified the migrated tranche:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement pytest tests/unit/ui/widgets/test_round_dial.py tests/unit/ui/widgets/test_plot_widget.py tests/unit/ui/panels/test_dock_panel.py tests/unit/ui/panels/test_config_panel.py tests/integration/app/test_main_window.py --tb=short
conda run -n stoner_measurement pytest --collect-only -q
conda run -n stoner_measurement ruff check tests/unit/ui tests/integration/app --select "F401,F811,F821,F841"
```

Result:

- Migrated tranche: 156 passed.
- Full collection: 2386 tests collected.
- Focused Ruff import/name checks passed.

## Completed In Third Migration Pass

- Moved the scan generator tests into `tests/unit/scan/`:
  - `tests/test_scan_generators.py` -> `tests/unit/scan/test_scan_generators.py`
  - `tests/test_stepped_scan_generator.py` -> `tests/unit/scan/test_stepped_scan_generator.py`
  - `tests/test_list_scan_generator.py` -> `tests/unit/scan/test_list_scan_generator.py`
  - `tests/test_ramp_scan_generator.py` -> `tests/unit/scan/test_ramp_scan_generator.py`
  - `tests/test_arbitrary_function_scan_generator.py` -> `tests/unit/scan/test_arbitrary_function_scan_generator.py`
- Verified the migrated tranche:

```powershell
conda run -n stoner_measurement pytest tests/unit/scan --tb=short
conda run -n stoner_measurement pytest --collect-only -q
conda run -n stoner_measurement ruff check tests/unit/scan --select "F401,F811,F821,F841"
```

Result:

- Scan tranche: 274 passed.
- Full collection: 2386 tests collected.
- Focused Ruff import/name checks passed.

## Completed In Fourth Migration Pass

- Started transport contract tests in `tests/unit/instruments/contracts/` with
  reusable checks for open/close, context-manager lifecycle, and query
  write-then-read behavior.
- Moved the concrete `NullTransport` tests from `tests/test_instruments.py` to
  `tests/unit/instruments/transport/test_null_transport.py`.
- Left the existing URI parsing and GPIB/PyVISA tests in `tests/test_instruments.py`
  for the next transport-focused pass so they can move with their mock resource
  scaffolding.
- Verified the migrated tranche:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts tests\unit\instruments\transport\test_null_transport.py --tb=short
conda run -n stoner_measurement python -m pytest --collect-only -q
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\contracts tests\unit\instruments\transport\test_null_transport.py --select F401,F811,F821,F841
```

Result:

- Transport tranche: 13 passed.
- Full collection: 2389 tests collected.
- Focused Ruff import/name checks passed.

## Completed In Fifth Migration Pass

- Continued transport migration by moving URI/resource parsing tests from
  `tests/test_instruments.py` to
  `tests/unit/instruments/transport/test_transport_uri.py`.
- Moved GPIB protocol termination and `PassThroughGpibTransport` tests from
  `tests/test_instruments.py` to
  `tests/unit/instruments/transport/test_gpib_transport.py`.
- Kept serial flow-control tests in `tests/test_instruments.py` for a later
  serial-specific transport pass.
- Verified the migrated tranche:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts tests\unit\instruments\transport --tb=short
conda run -n stoner_measurement python -m pytest --collect-only -q
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\transport tests\unit\instruments\contracts --select F401,F811,F821,F841
```

Result:

- Transport tranche: 48 passed.
- Full collection: 2389 tests collected.
- Focused Ruff import/name checks passed.

## Completed In Sixth Migration Pass

- Finished the transport reshuffle from `tests/test_instruments.py` by moving:
  - UDP socket tests to `tests/unit/instruments/transport/test_udp_transport.py`
  - Ethernet framing tests to `tests/unit/instruments/transport/test_ethernet_transport.py`
  - Serial flow-control tests to `tests/unit/instruments/transport/test_serial_transport.py`
- Left instrument locking and driver behavior in `tests/test_instruments.py` for
  the later driver-focused split.
- Verified the migrated tranche:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts tests\unit\instruments\transport --tb=short
conda run -n stoner_measurement python -m pytest --collect-only -q
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\transport tests\unit\instruments\contracts --select F401,F811,F821,F841
```

Result:

- Transport tranche: 66 passed.
- Full collection: 2391 tests collected.
- Focused Ruff import/name checks passed.

## Completed In Seventh Migration Pass

- Added first cold-spot tests for `ui/settings_dialog.py` under
  `tests/unit/ui/dialogs/test_settings_dialog.py`.
- Covered construction from saved settings, unknown-theme fallback,
  accept/reject persistence behavior, toolbar row loading/collection/removal,
  validation warnings, and save/cancel handling without touching real user
  settings or toolbar config files.
- Verified the tranche:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\ui\dialogs --tb=short
conda run -n stoner_measurement python -m pytest --collect-only -q
conda run -n stoner_measurement python -m ruff check tests\unit\ui\dialogs --select F401,F811,F821,F841
```

Result:

- Settings-dialog tranche: 10 passed.
- Full collection: 2401 tests collected.
- Focused Ruff import/name checks passed.

## Completed In Eighth Migration Pass

- Began splitting `tests/test_command_plugin.py` into
  `tests/unit/plugins/command/test_<command>.py`.
- Moved the low-dependency command coverage into focused unit files:
  - `tests/unit/plugins/command/test_base_command.py`
  - `tests/unit/plugins/command/test_wait_command.py`
  - `tests/unit/plugins/command/test_status_command.py`
  - `tests/unit/plugins/command/test_alert_command.py`
  - `tests/unit/plugins/command/test_plot_clear_command.py`
- Trimmed `tests/test_command_plugin.py` so it now retains only the larger
  `SaveCommand`, `PlotTraceCommand`, `DetailsCommand`, and `PlotPointsCommand`
  groups for follow-up passes.
- Updated the migrated base command config-tabs assertion to match the current
  base plugin contract: command config tab first, optional About tab last.
- Verified the tranche:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\plugins\command\test_base_command.py tests\unit\plugins\command\test_wait_command.py tests\unit\plugins\command\test_status_command.py tests\unit\plugins\command\test_alert_command.py tests\unit\plugins\command\test_plot_clear_command.py tests\test_command_plugin.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\plugins\command tests\test_command_plugin.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Command-plugin tranche: 256 passed.
- Full collection: 2401 tests collected.
- Ruff checks passed for the migrated command files and remaining command
  plugin file.

## Completed In Ninth Migration Pass

- Continued splitting `tests/test_command_plugin.py` by moving
  `DetailsCommand` coverage into
  `tests/unit/plugins/command/test_details_command.py`.
- Replaced repeated inline imports in the migrated tests with module-level
  imports for the command, Qt widgets, settings helpers, and `BasePlugin`.
- Trimmed `tests/test_command_plugin.py` so it now retains only the larger
  `SaveCommand`, `PlotTraceCommand`, and `PlotPointsCommand` groups.
- Verified the tranche:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\plugins\command\test_details_command.py tests\test_command_plugin.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\plugins\command tests\test_command_plugin.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Details-command tranche plus remaining command monolith: 174 passed.
- Full collection: 2401 tests collected.
- Ruff checks passed for the command test area.

## Completed In Tenth Migration Pass

- Continued splitting `tests/test_command_plugin.py` by moving
  `PlotPointsCommand` coverage into
  `tests/unit/plugins/command/test_plot_points_command.py`.
- Kept the small plot-timeout test double local to the new file so
  `PlotPointsCommand` tests are independent of the remaining PlotTrace block.
- Trimmed `tests/test_command_plugin.py` so it now retains only
  `SaveCommand` and `PlotTraceCommand` coverage.
- Verified the tranche:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\plugins\command\test_plot_points_command.py tests\test_command_plugin.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\plugins\command tests\test_command_plugin.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Plot-points tranche plus remaining command monolith: 153 passed.
- Full collection: 2401 tests collected.
- Ruff checks passed for the command test area.

## Completed In Eleventh Migration Pass

- Continued splitting `tests/test_command_plugin.py` by moving
  `SaveCommand` coverage into
  `tests/unit/plugins/command/test_save_command.py`.
- Preserved the existing Save command test bodies during the move and added a
  focused module header/imports.
- Trimmed `tests/test_command_plugin.py` so it now contains only
  `PlotTraceCommand` coverage, making the final monolith removal a straight
  PlotTrace move/rename.
- Verified the tranche:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\plugins\command\test_save_command.py tests\test_command_plugin.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\plugins\command tests\test_command_plugin.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Save-command tranche plus remaining PlotTrace monolith: 118 passed.
- Full collection: 2401 tests collected.
- Ruff checks passed for the command test area.

## Completed In Twelfth Migration Pass

- Finished splitting the command plugin monolith by moving the remaining
  `PlotTraceCommand` coverage from `tests/test_command_plugin.py` to
  `tests/unit/plugins/command/test_plot_trace_command.py`.
- Removed the top-level `tests/test_command_plugin.py` monolith.
- Preserved IDE/direct-file execution for the split command test files by
  adding a small `if __name__ == "__main__": pytest.main([__file__, "--pdb"])`
  block to each new command test module.
- Verified the final command-plugin tranche:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\plugins\command\test_plot_trace_command.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\plugins\command
conda run -n stoner_measurement python -m pytest tests\unit\plugins\command --tb=short
conda run -n stoner_measurement python tests\unit\plugins\command\test_wait_command.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- PlotTrace command tranche: 64 passed.
- Command test area: 256 passed.
- Direct-file smoke test: `test_wait_command.py` passed when run as a script.
- Full collection: 2401 tests collected.
- Ruff checks passed for the command test area.
- `tests/test_command_plugin.py` no longer exists.

## Completed In Thirteenth Migration Pass

- Split `tests/test_plugin_subtypes.py` into focused plugin-family files:
  - `tests/unit/plugins/trace/test_trace_plugin.py`
  - `tests/unit/plugins/state/test_state_control_plugin.py`
  - `tests/unit/plugins/state/test_state_control_data_collection.py`
  - `tests/unit/plugins/monitor/test_monitor_plugin.py`
  - `tests/unit/plugins/transform/test_transform_plugin.py`
  - `tests/unit/plugins/test_reported_outputs.py`
- Preserved the small local test doubles inside the split files so the new
  modules remain independently runnable from an IDE.
- Removed the top-level `tests/test_plugin_subtypes.py` monolith after the
  overlap run confirmed the moved coverage still passed.
- Verified the tranche:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement python -m pytest tests\test_plugin_subtypes.py --tb=short
conda run -n stoner_measurement python -m pytest tests\unit\plugins\trace\test_trace_plugin.py tests\unit\plugins\state\test_state_control_plugin.py tests\unit\plugins\state\test_state_control_data_collection.py tests\unit\plugins\monitor\test_monitor_plugin.py tests\unit\plugins\transform\test_transform_plugin.py tests\unit\plugins\test_reported_outputs.py tests\test_plugin_subtypes.py --tb=short
conda run -n stoner_measurement python -m pytest --collect-only -q
conda run -n stoner_measurement python -m ruff check tests\unit\plugins
```

Result:

- Overlap run before deletion: 246 passed.
- Split plugin test area after deletion: 123 passed.
- Direct-file smoke test: `test_state_control_plugin.py` passed when run as a script.
- Full collection: 2490 tests collected.
- Ruff checks passed for the split plugin test area.

## Completed In Fourteenth Migration Pass

- Split the first SCPI driver tranche out of `tests/test_instruments.py` into:
  - `tests/unit/instruments/drivers/test_keithley_2400.py`
  - `tests/unit/instruments/drivers/test_keithley_2000.py`
  - `tests/unit/instruments/drivers/test_keithley_2182a.py`
- Moved the following legacy groups:
  - `TestKeithley2400`
  - `TestKeithley24xxVariants`
  - `TestKeithley2000`
  - `TestKeithley2000Variants`
  - `TestKeithley2182A`
  - `TestKeithley2182Variants`
- Kept the small `_null(...)` helper local to each split file so the modules
  remain directly runnable from an IDE without depending on package-style test
  imports.
- Trimmed the moved imports and classes out of `tests/test_instruments.py`.
- Verified the tranche:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement python -m pytest tests\unit\instruments\drivers\test_keithley_2400.py tests\unit\instruments\drivers\test_keithley_2000.py tests\unit\instruments\drivers\test_keithley_2182a.py tests\test_instruments.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\drivers tests\test_instruments.py
conda run -n stoner_measurement python -m pytest tests\unit\instruments\drivers\test_keithley_2400.py tests\unit\instruments\drivers\test_keithley_2000.py tests\unit\instruments\drivers\test_keithley_2182a.py --tb=short
conda run -n stoner_measurement python tests\unit\instruments\drivers\test_keithley_2000.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Overlap run before trimming: 473 passed.
- Split driver area after trimming: 63 passed.
- Direct-file smoke test: `test_keithley_2000.py` passed when run as a script.
- Full collection: 2490 tests collected.
- Ruff checks passed for the split driver area and remaining monolith.

## Completed In Fifteenth Migration Pass

- Split the next focused instrument tranche out of `tests/test_instruments.py`
  into:
  - `tests/unit/instruments/drivers/test_srs830.py`
  - `tests/unit/instruments/drivers/test_lakeshore_m81_lockin.py`
  - `tests/unit/instruments/drivers/test_keithley_6221.py`
- Moved the following legacy groups:
  - `TestSRS830`
  - `TestLakeshoreM81LockIn`
  - `TestKeithley6221`
- Kept the small `_null(...)` helper local to each split file so the modules
  remain directly runnable from an IDE without depending on package-style test
  imports.
- Treated `TestSRS830` as its own focused lock-in slice because the SR830 is
  not SCPI-based in the same sense as the other two moved classes, while
  `LakeshoreM81LockIn` and `Keithley6221` remain straightforward SCPI driver
  migrations.
- Trimmed the moved imports and classes out of `tests/test_instruments.py`.
- Verified the tranche:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement python -m pytest tests\unit\instruments\drivers\test_srs830.py tests\unit\instruments\drivers\test_lakeshore_m81_lockin.py tests\unit\instruments\drivers\test_keithley_6221.py tests\test_instruments.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\drivers tests\test_instruments.py
conda run -n stoner_measurement python -m pytest tests\unit\instruments\drivers\test_srs830.py tests\unit\instruments\drivers\test_lakeshore_m81_lockin.py tests\unit\instruments\drivers\test_keithley_6221.py --tb=short
conda run -n stoner_measurement python tests\unit\instruments\drivers\test_srs830.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Overlap run before trimming: 406 passed.
- Split driver area after trimming: 59 passed.
- Direct-file smoke test: `test_srs830.py` passed when run as a script.
- Full collection: 2490 tests collected.
- Ruff checks passed for the split driver area and remaining monolith.

## Completed In Sixteenth Migration Pass

- Split the next adjacent driver tranche out of `tests/test_instruments.py`
  into:
  - `tests/unit/instruments/drivers/test_keithley_electrometers.py`
  - `tests/unit/instruments/drivers/test_lakeshore_m81_current_source.py`
  - `tests/unit/instruments/drivers/test_lakeshore_625.py`
- Moved the following legacy groups:
  - `TestKeithleyElectrometers`
  - `TestLakeshoreM81CurrentSource`
  - `TestLakeshore625`
- Kept the small local `_null(...)` helper in each split file so the new
  modules remain directly runnable from an IDE without depending on test
  package imports.
- Trimmed the moved imports and classes out of `tests/test_instruments.py`.
- Verified the tranche:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement python -m pytest tests\unit\instruments\drivers\test_keithley_electrometers.py tests\unit\instruments\drivers\test_lakeshore_m81_current_source.py tests\unit\instruments\drivers\test_lakeshore_625.py tests\test_instruments.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\drivers tests\test_instruments.py
conda run -n stoner_measurement python -m pytest tests\unit\instruments\drivers\test_keithley_electrometers.py tests\unit\instruments\drivers\test_lakeshore_m81_current_source.py tests\unit\instruments\drivers\test_lakeshore_625.py --tb=short
conda run -n stoner_measurement python tests\unit\instruments\drivers\test_keithley_electrometers.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Overlap run before trimming: 288 passed.
- Split driver area after trimming: 48 passed.
- Direct-file smoke test: `test_keithley_electrometers.py` passed when run as
  a script.
- Full collection: 2490 tests collected.
- Ruff checks passed for the split driver area and remaining monolith.

## Completed In Seventeenth Migration Pass

- Split the next adjacent controller tranche out of `tests/test_instruments.py`
  into:
  - `tests/unit/instruments/drivers/test_oxford_ips120.py`
  - `tests/unit/instruments/drivers/test_lakeshore_temperature_controllers.py`
  - `tests/unit/instruments/drivers/test_oxford_temperature_controllers.py`
- Moved the following legacy groups:
  - `TestOxfordIPS120`
  - `TestLakeshoreTemperatureControllers`
  - `TestOxfordTemperatureControllers`
- Kept the small local `_null(...)` helper in each split file so the new
  modules remain directly runnable from an IDE without depending on test
  package imports.
- Trimmed the moved imports and classes out of `tests/test_instruments.py`.
- Verified the tranche:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement python -m pytest tests\unit\instruments\drivers\test_oxford_ips120.py tests\unit\instruments\drivers\test_lakeshore_temperature_controllers.py tests\unit\instruments\drivers\test_oxford_temperature_controllers.py tests\test_instruments.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\drivers tests\test_instruments.py
conda run -n stoner_measurement python -m pytest tests\unit\instruments\drivers\test_oxford_ips120.py tests\unit\instruments\drivers\test_lakeshore_temperature_controllers.py tests\unit\instruments\drivers\test_oxford_temperature_controllers.py --tb=short
conda run -n stoner_measurement python tests\unit\instruments\drivers\test_oxford_ips120.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Overlap run before trimming: 240 passed.
- Split driver area after trimming: 53 passed.
- Direct-file smoke test: `test_oxford_ips120.py` passed when run as a script.
- Full collection: 2490 tests collected.
- Ruff checks passed for the split driver area and remaining monolith.

## Completed In Eighteenth Migration Pass

- Split the next adjacent instrument-core error-handling tranche out of
  `tests/test_instruments.py` into:
  - `tests/unit/instruments/contracts/test_instrument_error.py`
  - `tests/unit/instruments/contracts/test_protocol_error_handling.py`
  - `tests/unit/instruments/contracts/test_base_instrument_error_handling.py`
- Moved the following legacy groups:
  - `TestInstrumentError`
  - `TestScpiErrorHandling`
  - `TestOxfordErrorHandling`
  - `TestLakeshoreErrorHandling`
  - `TestCheckForErrors`
  - `TestAutoCheckErrors`
- Kept the small local `_null(...)` and `_NullTransportWithEsb` helpers inside
  the new base-instrument error file so the contract modules remain directly
  runnable from an IDE without test-package imports.
- Trimmed the moved classes out of `tests/test_instruments.py`.
- Normalized the existing import block in
  `tests/unit/instruments/contracts/test_transport_contracts.py` so the
  contract-area Ruff check stays green.
- Verified the tranche:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts\test_instrument_error.py tests\unit\instruments\contracts\test_protocol_error_handling.py tests\unit\instruments\contracts\test_base_instrument_error_handling.py tests\test_instruments.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\contracts tests\test_instruments.py
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts\test_instrument_error.py tests\unit\instruments\contracts\test_protocol_error_handling.py tests\unit\instruments\contracts\test_base_instrument_error_handling.py --tb=short
conda run -n stoner_measurement python tests\unit\instruments\contracts\test_instrument_error.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Overlap run before trimming: 187 passed.
- Split contract area after trimming: 35 passed.
- Direct-file smoke test: `test_instrument_error.py` passed when run as a
  script.
- Full collection: 2490 tests collected.
- Ruff checks passed for the contract area and remaining monolith.

## Completed In Nineteenth Migration Pass

- Split the next adjacent instrument-core tranche out of
  `tests/test_instruments.py` into:
  - `tests/unit/instruments/contracts/test_base_instrument_identity.py`
  - `tests/unit/instruments/contracts/test_instrument_locking.py`
- Moved the following legacy groups:
  - `TestIdentityAndQueueClearing`
  - `TestInstrumentLocking`
- Kept the small local `_null(...)` and `_NullTransportWithEsb` helpers inside
  the new identity-focused contract file so the modules remain directly
  runnable from an IDE without test-package imports.
- Trimmed the moved classes and now-unused imports out of
  `tests/test_instruments.py`.
- Verified the tranche:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts\test_base_instrument_identity.py tests\unit\instruments\contracts\test_instrument_locking.py tests\test_instruments.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\contracts tests\test_instruments.py
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts\test_base_instrument_identity.py tests\unit\instruments\contracts\test_instrument_locking.py --tb=short
conda run -n stoner_measurement python tests\unit\instruments\contracts\test_base_instrument_identity.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Overlap run before trimming: 152 passed.
- Split contract area after trimming: 15 passed.
- Direct-file smoke test: `test_base_instrument_identity.py` passed when run
  as a script.
- Full collection: 2490 tests collected.
- Ruff checks passed for the contract area and remaining monolith.

## Completed In Twentieth Migration Pass

- Split the adjacent temperature-controller contract tranche out of
  `tests/test_instruments.py` into:
  - `tests/unit/instruments/contracts/test_temperature_controller_contracts.py`
- Moved the following legacy groups into that dedicated contract module:
  - `TestTemperatureControllerCore`
  - `TestTemperatureControllerEnums`
  - `TestTemperatureControllerDataClasses`
  - `TestTemperatureControllerComposite`
  - `TestTemperatureControllerOptional`
  - `TestTemperatureControllerExports`
  - `TestZoneEntry`
  - `TestZoneEntryOptionalAPI`
- Folded the `ramp_to_setpoint` composite-method assertions into the same
  temperature-controller contract module so the `_make_tc(...)` helper could
  leave the top-level monolith entirely.
- Trimmed the moved helper, classes, and now-unused temperature-controller
  imports out of `tests/test_instruments.py`.
- Verified the tranche:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts\test_temperature_controller_contracts.py tests\test_instruments.py --tb=short
conda run -n stoner_measurement python -m ruff check tests\unit\instruments\contracts tests\test_instruments.py
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts\test_temperature_controller_contracts.py --tb=short
conda run -n stoner_measurement python tests\unit\instruments\contracts\test_temperature_controller_contracts.py
conda run -n stoner_measurement python -m pytest --collect-only -q
```

Result:

- Overlap run before/after trimming: 137 passed.
- Split temperature-controller contract module: 70 passed.
- Direct-file smoke test:
  `test_temperature_controller_contracts.py` passed when run as a script.
- Full collection: 2490 tests collected.
- Ruff checks passed for the contract area and remaining monolith.

## Recommended After Twentieth Migration Pass

1. Continue `tests/test_instruments.py` with the final adjacent tail:
   - `TestLockInAmplifierExports`
   - `TestOxfordMercuryIPS`
2. That would leave the top-level file focused almost entirely on the abstract
   instrument/protocol foundations, with the remaining concrete Oxford driver
   tests moved into `tests/unit/instruments/drivers/` and the lock-in export
   check either folded into an existing lock-in contract file or a tiny new
   contract module.

## Completed In Twenty-First Migration Pass

- Split the final adjacent tail out of `tests/test_instruments.py` into:
  - `tests/unit/instruments/contracts/test_lockin_amplifier_exports.py`
  - `tests/unit/instruments/drivers/test_oxford_mercury_ips.py`
- Moved the following legacy groups:
  - `TestLockInAmplifierExports`
  - `TestOxfordMercuryIPS`
- Kept the small local `_null(...)` helper in the new Oxford Mercury iPS driver
  module so it remains directly runnable from an IDE without package-style test
  helper imports.
- Trimmed the moved classes and now-unused Oxford Mercury iPS / magnet-status
  imports out of `tests/test_instruments.py`.
- Verification notes:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts\test_lockin_amplifier_exports.py tests\unit\instruments\drivers\test_oxford_mercury_ips.py tests\test_instruments.py --tb=short
python -m pytest tests/unit/instruments/contracts/test_lockin_amplifier_exports.py tests/unit/instruments/drivers/test_oxford_mercury_ips.py tests/test_instruments.py --tb=short
python -m ruff check tests/unit/instruments/contracts/test_lockin_amplifier_exports.py tests/unit/instruments/drivers/test_oxford_mercury_ips.py tests/test_instruments.py
```

Result:

- The requested conda-environment pytest command could not run in this Linux
  container because `conda` is not on `PATH`.
- The fallback plain-Python pytest command could not collect tests because the
  ambient Python environment has `qtpy` but no Qt binding installed.
- Ruff checks passed for the new focused modules and the remaining monolith.

## Recommended After Twenty-First Migration Pass

1. Continue reducing `tests/test_instruments.py` by moving the remaining
   abstract hierarchy, base instrument, and protocol contract groups into
   focused modules under `tests/unit/instruments/contracts/`:
   - `TestAbstractEnforcement`
   - `TestBaseInstrument`
   - `TestScpiProtocol`
   - `TestOxfordProtocol`
   - `TestLakeshoreProtocol`
2. Once those groups move, `tests/test_instruments.py` can be removed or left
   only as a temporary compatibility shim while collection counts are compared.

## Completed In Twenty-Second Migration Pass

- Split the remaining instrument monolith contract groups out of
  `tests/test_instruments.py` into:
  - `tests/unit/instruments/contracts/test_abstract_instrument_contracts.py`
  - `tests/unit/instruments/contracts/test_base_instrument_core.py`
  - `tests/unit/instruments/contracts/test_protocol_formatting.py`
- Moved the following legacy groups:
  - `TestAbstractEnforcement`
  - `TestBaseInstrument`
  - `TestScpiProtocol`
  - `TestOxfordProtocol`
  - `TestLakeshoreProtocol`
- Kept the small local `_null(...)` helper in the new base-instrument core
  module so it remains directly runnable from an IDE without package-style test
  helper imports.
- Removed `tests/test_instruments.py` now that its remaining coverage has been
  split into focused contract and driver modules.
- Verification notes:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\instruments\contracts\test_abstract_instrument_contracts.py tests\unit\instruments\contracts\test_base_instrument_core.py tests\unit\instruments\contracts\test_protocol_formatting.py --tb=short
python -m pytest tests/unit/instruments/contracts/test_abstract_instrument_contracts.py tests/unit/instruments/contracts/test_base_instrument_core.py tests/unit/instruments/contracts/test_protocol_formatting.py --tb=short
python -m ruff check tests/unit/instruments/contracts
```

Result:

- The requested conda-environment pytest command could not run in this Linux
  container because `conda` is not on `PATH`.
- The fallback plain-Python pytest command could not collect tests because the
  ambient Python environment has `qtpy` but no Qt binding installed.
- Ruff checks passed for the full instrument contract test area.

## Recommended After Twenty-Second Migration Pass

1. Pick the next top-level plugin or UI test monolith listed in the test suite
   and split one cohesive behaviour group into the corresponding `tests/unit/`
   or `tests/integration/` area.
2. For instrument tests specifically, keep future driver-specific additions in
   `tests/unit/instruments/drivers/`, transport additions in
   `tests/unit/instruments/transport/`, and abstract/protocol contract additions
   in `tests/unit/instruments/contracts/` rather than recreating
   `tests/test_instruments.py`.

## Completed In Twenty-Third Migration Pass

- Split the SI spin-box widget tranche out of `tests/test_new_ui_widgets.py` into:
  - `tests/unit/ui/widgets/test_si_spin_box.py`
- Moved the `TestSISpinBox` legacy group, including the widget export checks and
  theme stylesheet regression check that depended on the same widget import
  context.
- Trimmed the moved class and now-unused imports from `tests/test_new_ui_widgets.py`.
- Verification notes:

```powershell
conda run -n stoner_measurement python -m pytest tests\unit\ui\widgets\test_si_spin_box.py tests\test_new_ui_widgets.py --tb=short
python -m pytest tests/unit/ui/widgets/test_si_spin_box.py tests/test_new_ui_widgets.py --tb=short
python -m ruff check tests/test_new_ui_widgets.py tests/unit/ui/widgets/test_si_spin_box.py
```

Result:

- The requested conda-environment pytest command could not run in this Linux
  container because `conda` is not on `PATH`.
- The fallback plain-Python pytest command could not collect tests because the
  ambient Python environment has `qtpy` but no Qt binding installed.
- Ruff checks passed for the new SI spin-box module and the remaining UI widget
  monolith.

## Next Recommended Migration Batch

1. Continue reducing `tests/test_new_ui_widgets.py` with another focused widget
   tranche, for example `TestEditorWidget` and `TestPythonHighlighter` into a
   dedicated editor-widget module under `tests/unit/ui/widgets/`.
2. Keep application-wide `MeasurementApp` workflow tests for a later pass under
   `tests/integration/app/` rather than mixing them into widget unit modules.

## Completed In Twenty-Fourth Maintenance Pass

- Added the shared `managed_qt_widget` fixture for tests that construct
  top-level or lifecycle-sensitive widgets. It retains strong references until
  fixture teardown, then closes widgets and drains deferred-delete events.
- Applied the fixture to the main-window integration tests and the focused
  PlotWidget/plot-command suites.
- Added an explicit `MainWindow.closeEvent()` ownership boundary so its child
  `PlotWidget` closes its PyQtGraph scene before the containing window is
  destroyed.
- Added regression coverage for the parent-to-plot close handoff.

## Completed In Twenty-Fifth Migration Pass

- Replaced the 509-line legacy `tests/test_trace_data.py` compatibility
  monolith with focused canonical-contract coverage in
  `tests/unit/core/test_trace_data.py`.
- Removed tests for the retired tuple constructor, iteration/indexing shims,
  `add_column()`, and the duplicate trace-plugin acquisition APIs.
- Added behavior coverage for DataFrame copying, role and metadata validation,
  default completion, single-y construction, error views, acquisition failure
  status, shared-x multi-output acquisition, and multicolumn saving.
- Verification commands and results are recorded with the implementation that
  performed this migration.

## Completed In Twenty-Sixth Migration Pass

- Made `TraceData` the shared container for instrument traces and data
  accumulated by state scan/sweep plugins.
- Moved the `TraceData` implementation, column-role constants, and their
  focused tests into `stoner_measurement.core` and `tests/unit/core`.
- Removed the state-DataFrame catalogue and the DataFrame-to-trace transform;
  collecting state plugins now publish their data directly in `_traces`.
- Collapsed SaveCommand's trace/data branches into one TraceData path while
  retaining incremental TDI and NeXus saving.
- Removed the retired `save_mode`, `data_source`, and `dataframe_trace`
  configuration and entry-point fields from repository fixtures and metadata.

## Differential Trace-Mode Maintenance Coverage

- Added focused shared-helper and plugin coverage in
  `tests/unit/plugins/trace/test_differential_mode.py` for Keithley 2400 and
  6221/2182A alternating delta-current sweeps.
- Covered sweep modulation, three-reading voltage/dV reduction, endpoint
  voltage estimation, resistance/conductance selection, optional secondary
  nanovoltmeter data, conditional JSON persistence, configuration controls,
  and current-source validation.
- Verified this coverage together with the existing 2400, 6221/2182A,
  measurement-setting, and secondary-nanovoltmeter suites.

## Data Manager UI Coverage

- Added focused `tests/unit/ui/test_data_manager.py` coverage for catalogue-to-row
  rendering, rows-by-columns summaries, detailed column tooltips, selection
  preservation, and background TDI snapshot saving.
- Kept the existing application-shell toolbar grouping assertion in
  `tests/test_new_ui_widgets.py` aligned with the new Data Manager action; that
  broader application tranche remains a future migration candidate.
- Verified the focused Data Manager, Save command, and application-shell set
  (138 passed, 1 skipped), then the full suite (2,852 passed, 1 skipped).

## Font-Aware UI Sizing Coverage

- Replaced hard pixel caps on text-bearing buttons, spin boxes, controller
  status rows, and scan preset buttons with minimum dimensions so Qt can grow
  them from their current font metrics.
- Added application-wide tab sizing that reserves each label's selected
  demi-bold width and keeps non-elided labels available through scroll buttons.
- Added focused large-font checks in
  `tests/unit/ui/test_font_aware_sizing.py`.
- Verified 338 focused tab and panel tests, including stable selected and
  unselected widths for a large demi-bold label. The combined suite also
  completed cleanly: 2,855 tests passed and 1 was skipped.

## CI Test-Load Diagnostics

- Every test-matrix job writes JUnit XML so per-test durations can be compared
  across Python and Qt combinations.
- The PyQt6/Python 3.14 job records pytest test IDs as coverage contexts. Its
  raw coverage database can therefore identify which tests executed each
  source line without imposing the context-recording overhead on all four jobs.
- Matrix coverage artifacts retain the raw database, Codacy XML, and JUnit XML
  for 30 days. The merged XML and Codacy upload remain unchanged.
- After downloading `coverage-data-pyqt6-3.14`, generate inspectable context
  JSON with:

```powershell
coverage json `
  --data-file=coverage-pyqt6-3.14 `
  --show-contexts `
  -o coverage-contexts.json
```

Use the context data and JUnit timings together when proposing test
consolidation. A high test count or overlapping line coverage alone is not
enough evidence to remove distinct branch, error-path, or lifecycle contracts.

## Coverage-Guided Hardware Plugin Maintenance

- Used the retained PyQt6/Python 3.14 context database and all four JUnit
  reports to distinguish runtime hotspots from merely numerous tests.
- Patched the Keithley 6221 driver's real settling delay only in its
  transport-isolated unit module; its 38 tests retain their command assertions
  without spending roughly five seconds sleeping.
- Replaced the two narrow Multi-SR830 validation scenarios with parameterized
  common-setting, per-lock-in, and uniqueness contracts covering the extracted
  validation helpers.
- Added a compact parameterized Keithley 2400 routing table covering immediate,
  bus, external, trigger-link, timer, and trigger-output command sequences.
- Kept application and Qt lifecycle tests isolated; coverage overlap was not
  used as evidence to share live application instances or remove lifecycle
  contracts.
- Verified the changed files with Ruff formatting/linting and local McCabe
  checks at the Codacy threshold. The complete offscreen PyQt6 suite passed:
  3,323 tests passed and 1 dependency-path test was skipped.

## Priority Cold-Spot Coverage

- Added behaviour-focused coverage for the highest-value missed-line areas in:
  - `tests/unit/ui/widgets/test_round_dial.py`
  - `tests/unit/plugins/trace/test_daqmx_runtime.py`
  - `tests/unit/plugins/monitor/test_pressure_controller.py`
  - `tests/unit/plugins/transform/test_branch_split.py`
  - `tests/unit/instruments/transport/test_ftdi_d2xx_transport.py`
- Moved the small top-level `tests/test_pressure_monitor_plugin.py` module into
  the canonical monitor-plugin unit-test directory while extending it.
- Round-dial additions cover public range validation, clock/compass modes,
  label selection, theme colours, geometry, and complete offscreen rendering.
- DAQmx runtime additions cover task-definition validation, physical/global/
  saved task construction, resource cleanup, finite timing, trigger routing,
  output shaping, reads, and lifecycle calls through hardware-free fakes.
- Pressure-monitor and branch-split additions cover channel selection,
  missing-data/error behaviour, conditional catalogues, persistence, and Qt
  configuration interactions.
- FTDI D2XX coverage uses a narrow fake native library to exercise index and
  serial opening, timeout configuration, I/O, short writes, partial reads,
  timeout, purge, cleanup, and status errors without a driver or device.

## 2026-09-20 Codacy test policy

- Exclude tests from Prospector and Codacy's separate complexity metric using
  recursive `tests/**` globs. Production complexity remains checked.
- No test files, scenarios or fake-driver classes were moved or split in this
  cleanup. Retained test edits remove redundant lambdas and narrowly document
  deliberate generated-code execution and analyzer false positives.
- Final focused verification of the retained changes: 485 tests passed on
  offscreen PyQt5; Ruff, targeted Pylint and Bandit checks passed.
- See `notes/2026-09-20-codacy-cleanup.md` for the snapshot and validation scope.

## 2026-09-21: Optional secondary temperature controller

- Moved five affected behaviours from tests/test_temperature_control.py into
  tests/unit/control/test_secondary_temperature_controller.py and
  tests/unit/ui/panels/test_secondary_temperature_panel.py. Preserved setpoint
  invalidation, side-by-side loop layout and sensor-list coverage using real
  service sessions with simulated drivers. Updated disconnected-write expectations
  to explicit errors and the input-settings layout to owner-specific tables.
- Added tests/integration/plugin_workflows/test_secondary_temperature_sequence.py
  for secondary commands, scan/sweep routing, saved sequence/output expressions,
  optional-primary operation and Make Safe after a peer failure.
- Updated the sweep-generator test to select the loop its fake actually publishes;
  there is no longer an implicit fallback to a different loop. Updated command UI
  assertions for the advertised-loop selector replacing the free integer spin box.
- Initial migrated/source regression run: 205 passed. Full collection and broader
  checks are recorded in the secondary-controller implementation plan.

- Final affected regressions: 834 passed, 1 skipped; full collection: 3700 tests.
  The remaining legacy panel tests and chart chronology test now use the shared
  managed_temperature_panel fixture for deterministic PyQtGraph teardown. No
  further legacy test cases were removed during this lifecycle correction.

- Shared-stability follow-up: extended the existing secondary controller modules
  with cross-controller completed-poll checks, dependency freshness, row-priority
  migration, real splitter dragging and single-rate/source-switch regressions.
  Replaced the obsolete owner-local stability selector case with shared selection
  and offline-choice retention. No unrelated test migration was performed.

## 2026-09-21: Plot mouse-axis selection

- Added tests/unit/ui/widgets/test_plot_mouse_axes.py for real Qt clicks, pan,
  wheel/right-drag zoom, independent ranges, shared trace pairs, inactive
  autorange, and active-axis marker anchoring/labels. No legacy tests moved.
- Focused plot widget and marker-command regressions: 121 passed, using
  `conda run -n stoner_measurement pytest tests/unit/ui/widgets/test_plot_widget.py
  tests/unit/ui/widgets/test_plot_mouse_axes.py
  tests/unit/plugins/command/test_plot_markers_command.py -q -p no:cacheprovider`.
- Ruff check and format passed for both changed Python files.
- Visual check: rendered the dark-theme plot with bottom/right active and a
  marker. PyQt5 checks passed; PyQt6 validation was unavailable because that
  binding could not be imported in this environment.

## 2026-09-22: Secondary-controller regression follow-up

- Retained the ramp-stability scenario and updated its fake driver to advertise
  its input and loop through the controller capability contract.
- Replaced the DAQmx command's font-dependent window-height assertion with a
  check of the bottom stretch that keeps its controls top-packed.
- Added SI spin-box range coverage for default unbounded limits, one-sided
  limits, changed bounds and value clamping. The Qt-compatible range accessors
  report negative/positive infinity for missing bounds.
- No tests were moved or removed. The focused widget, stability, polling,
  DAQmx command, panel connection and secondary-controller modules passed
  together: 75 tests on offscreen PyQt5 in the project Conda environment.
- Complete-suite coverage in two processes: `pytest --ignore=tests/integration`
  passed 3,690 tests with one skip; `pytest tests/integration` passed 27 tests.
  Both used `-q --tb=short -p no:cacheprovider` and separate fresh workspace
  `--basetemp` directories to avoid the default temporary-directory permission
  failure. Ruff and `git diff --check` passed for the changes.
- A single-process default-order run aborted in Qt event processing during
  `test_dummy_plugin.py`, also on a retry without capture. The initial 318 tests
  through that module passed when selected together separately. The Qt abort
  remains unisolated; the split runs are not a claim of a clean single-process
  full-suite run.

## 2026-09-22: CI configuration-page lifetime failure

- GitHub run `35713068841`, commit `124beb3f`, aborted in the Python 3.14 /
  PyQt6 job; the other three matrix jobs passed. The exception was
  `QGraphicsTextItem has been deleted` in PyQtGraph `LabelItem.resizeEvent`
  during pytest-qt event processing at the Keithley 2400 configuration test.
- That test registered only Settings with `qtbot`; its scan-preview page and
  the configuration pages in the preceding Multi-SR830 module lacked scoped
  ownership. This matches the previously diagnosed deferred-event lifetime
  failure, although the precise originating page cannot be proved from the
  CI stack alone.
- Added `managed_plugin_config_tabs`, which registers every returned page with
  `managed_qt_widget`. Applied it to the Keithley 2400 configuration test and
  all 14 Multi-SR830 configuration tests. No assertions or tests were removed;
  the existing modules remain in place for this bounded lifecycle repair.
- Baseline: the two affected modules passed locally (119 tests), so the CI
  crash was not reproduced in the available PyQt5 environment.
- Validation: affected modules plus `tests/unit/plugins/trace/test_trace_plugin.py`
  passed 156 tests. A single-process full run passed 3,717 tests with one skip:
  `pytest -q --tb=short -p no:cacheprovider
  --basetemp=.pytest-runtime/ci-lifecycle-full` (72.52 seconds).
  Commands used the project Conda environment, offscreen Qt and Windows fonts.
- Ruff check/format and `git diff --check` passed. Local Python is 3.14.7 with
  PyQt5 5.15.11; PyQt6 cannot be imported. The patch still needs hosted PyQt6
  validation before the CI failure can be considered resolved.
- The exact Keithley configuration node also passed in ten separate fresh
  pytest processes. An earlier repeated-node invocation collected 20 entries
  but executed only one, so it is not counted as repeated validation.

## 2026-10-10: Codacy plotting maintenance

- No tests were added, moved or removed. The registry discovery fake now uses
  a local exception reference for Pylint narrowing; its failure contract and
  existing assertions are unchanged.
- The focused plotting selection passed 381 tests under Python 3.14.7 / PyQt5
  5.15.11, offscreen with Windows fonts and pytest caching disabled. It covers
  surface/service transactions, display discovery/replacement, plot and axis
  widgets, command signals and sequence integration.
- Commands and scope are recorded in
  [the maintenance note](2026-10-10-codacy-cleanup.md). No new Qt page ownership
  or test migration work was required; other bindings were not validated.

## 2026-10-10: plotting performance batches

- Extended existing core service/regrid and native canvas test modules; no
  tests were moved or removed. Added deterministic checks for bulk redraws,
  notification deduplication, immutable buffer isolation, snapshot/graphics
  reuse, topology invalidation, prepared validation, colour-bar ordering,
  ordered group failures/capacity rejection, dispatch yielding and engine use
  of condition-based readiness. Timing probes remain outside CI assertions.
- Existing scoped `managed_qt_widget` ownership is retained. The native GPU
  test now updates an existing mesh before painting its hidden framebuffer.
- Each of the five batches passed its focused selection and ran the standalone
  probe. Final verbose combined plotting/sequence selection: 560 passed;
  native Windows OpenGL: 1 passed. Python 3.14.7 / PyQt5 5.15.11 were validated.
- A quiet combined run reproduced the previously documented Windows Qt access
  violation during a surface worker wait. Scoped fixture ownership was checked;
  the failure remains unresolved. No global teardown or suppression was added.
- Detailed scope, measurements and limits are recorded in
  [the performance review](2026-10-10-plotting-performance-review.md).

## 2026-10-10: Cartesian bottom-axis layout

- Added four parameterized viewport-containment cases to the existing
  `tests/unit/ui/widgets/test_plot_widget.py`; no tests were moved or removed.
  They cover larger labels, additional bottom/top/right axes, legend resizing
  and repeated window resizing, with scoped managed widget ownership.
- Focused plotting/axis/display/service regression selection: 171 passed.
  The new cases also passed at 150% Qt scaling (4 passed). Ruff, formatting,
  error-level Pylint for the changed production module and diff checks passed.
- Reproduction details and validation limits are recorded in
  [the axis-layout note](2026-10-10-cartesian-axis-layout.md).

## 2026-10-10: Engine and command performance

- Added focused concurrency coverage in `tests/unit/core/test_controller_polling.py`
  and extended existing controller/command modules for worker timer ownership,
  slow-poll GUI responsiveness, completion invalidation, focused flow snapshots,
  state notifications, pending X-ray motion and propagated failures. Added a
  Make Safe failure case retaining the zero-field heater gate.
- The legacy magnet publisher poll case now waits for asynchronous publication
  before shutdown. No tests were moved or removed, and scoped Qt ownership is
  retained. Production hardware protocols and passive monitor defaults remain.
- Final expanded controller/command/state/scan/monitor/panel/sequence selection:
  1509 passed, 1 skipped. Ruff, error-level Pylint and diff checks passed.
  Follow-up deadline/cancellation/controller/sequence selection: 209 passed.
  Batch counts, simulated timing results and bench-validation limits are in
  [the implementation note](2026-10-10-engine-command-performance-implementation.md).

## 2026-10-13: per-sequence display preferences

- Added `tests/integration/app/test_sequence_display_preference.py` with scoped
  managed application/widget ownership and explicit GUI handover coverage.
- Extended the existing display-menu fake to model active-document updates;
  isolated display selection in the legacy exception-attribution test. No tests
  were moved or removed. The legacy serializer and engine monoliths remain.
- Affected app, plotting-sequence, serializer, engine, SaveCommand, display-host,
  and clipboard selection: 353 passed, 2 skipped on offscreen PyQt5. Ruff and
  diff checks passed. Targeted mypy matches the 23-error untouched-HEAD baseline.
- Commands, contracts and validation limits are recorded in
  [the preference note](2026-10-13-sequence-display-preference.md).

## 2026-10-13: CI pytest null display host

- The Keithley set and Reconfigure command modules now opt into the shared
  `null_plot_display_host` fixture. All command assertions are retained; no
  existing tests were moved or removed.
- Added `tests/unit/core/test_null_plot_display_host.py` for generated worker
  execution, no-display request completion, rejected selection and cancellation.
  The fixture uses the real renderer-free PlotService and creates no widgets.
- CI evidence, reproduction and validation are recorded in
  [the CI repair note](2026-10-13-ci-pytest-null-host.md).
- Full single-process validation with coverage and JUnit reporting: 4031 passed,
  2 skipped, zero failures/errors, clean exit on offscreen PyQt5 / Python 3.14.
  Ruff check/format and whitespace checks pass. Hosted matrix confirmation remains.

## 2026-11-05: Pulse Delta differential mode

- Extended the existing focused pulse-plugin module; no tests moved or removed.
- Added offset-list, differential R/G, expression persistence, control enablement,
  legacy restore and invalid-current coverage. Focused pulse, shared differential
  and pulse-driver selection: 65 passed on Python 3.14.10 / PyQt5 5.15.11.
- Used Miniforge3 stoner_measurement through conda run with explicit environment
  Python because inherited PATH selected Miniconda Python. Ruff is unavailable
  in this environment. Hardware validation remains outstanding.

## 2026-11-05: pulse timing feedback

- Extended the existing pulse-plugin tests for hardware width bounds, invalid
  delay feedback, recovery and expressions. No tests moved or removed.
- Pulse-plugin and pulse-driver selection: 54 passed on offscreen PyQt5.

## 2026-11-05: lazy list-scan expressions

- Extended the existing list-scan module with per-point live namespace evaluation,
  repeated iteration, uncached expression values, expression persistence and
  editor deferral coverage. No tests moved or removed.
- List, shared scan and pulse-plugin selection: 202 passed on offscreen PyQt5.
- List iteration now resolves only the requested target; full-list generate
  remains available for waveform programming. Preview plots numeric targets
  without executing expressions. Existing stage numbering remains unchanged.

## 2026-11-05: sequence preflight validation

- Added focused core validation tests for syntax, name warnings, lexical scopes,
  non-execution of expressions, collected step failures and generated-script
  rejection before instrument connection. No legacy tests moved or removed.
- Engine, preflight, list and pulse selection: 210 passed on offscreen PyQt5.
- Generated scripts call the default-passing BasePlugin.validate hook and
  optional generator validators before connection. Initial overrides cover
  list targets and pulse literals/expressions. Unknown names warn; invalid
  syntax and invalid numeric literals block. Dynamic values remain runtime checks.

## 2026-11-05: validation during script generation

- Added app integration coverage for a nested invalid expression showing a
  validation dialog while preserving editor content, and unknown names warning
  without expression execution or a blocking dialog. No tests moved or removed.
- App generation, preflight and engine selection: 112 passed on offscreen PyQt5.
- Script generation validates prepared enabled steps; runtime checks remain.

## 2026-11-11: temperature control edits during polling

- Added primary and secondary valve regression coverage in the existing panel test module.
  Covers connection readback, preserving edits during polling, explicit Read, and auto-mode toggling.
- No tests moved or removed. Initial Conda/DLL startup failures were resolved by selecting the explicit
  Miniforge environment Python and putting that environment's DLL directories first on PATH.
- The polling regressions pass in the combined ITC503 checks below.

## 2026-11-11: ITC503 manual command audit

- Updated the existing Oxford driver tests to use documented command acknowledgements and corrected mappings.
  Added mode-bit preservation, hardware readback, invalid-response and input-validation coverage.
- Added primary ITC503 Apply-button and Make Safe wire-command checks to the existing panel module.
  Extended Make Safe coverage for controllers without discrete power ranges. No tests moved or removed.
- Combined verification: 274 passed on offscreen PyQt5, using the Oxford driver tests, temperature-controller
  contract tests, both temperature panel modules, secondary controller tests, Make Safe command tests and
  `tests/test_temperature_control.py`. Ruff passed for all changed Python files.
- Manual evidence and remaining physical bench checks are in [ITC503 Commands.md](<ITC503 Commands.md>).

## 2026-11-11: Mercury iTC and Lake Shore 340 command audits

- Replaced the Mercury core test's fictional fixed-loop commands with native discovery and command coverage in
  `tests/unit/instruments/drivers/test_oxford_mercury_itc.py`, matching the new production module.
  The existing Oxford test module still covers ITC503 and compatibility exports.
- Corrected 340 expectations in the existing Lake Shore module and added native status, unit, range, zone,
  input-setup, rejection and Apply tests. The existing 335/336 implementations and regression cases remain intact.
- Ran both source and destination driver test modules together, then broadened to controller, protocol, panel,
  Make Safe and driver-discovery checks: 478 passed on offscreen PyQt5. Full test collection completed successfully.
- Audit sources, deliberate API boundaries and bench checks are recorded in
  `notes/2026-11-11-mercury-itc-driver-audit.md` and `notes/lakeshore_temp_controllers.md`.

## 2026-11-11: Model 340 native input settings editor

- Added ten focused cases in `tests/unit/ui/panels/test_lakeshore340_input_settings.py` for native UI read/write,
  unchanged and preset writes, Special fields, paused compensation, failure recovery, complete row visibility,
  and primary/secondary editor routing. No existing test coverage was moved or removed.
- Updated the panel's existing layout assertion for the scrollable input page and enabled the native driver
  capability. Existing 335/336 editor behaviour and instrument tests remain covered.
- Verification: 362 tests passed on offscreen PyQt5 across the native input editor, temperature panels,
  Lake Shore/Oxford drivers, controller contracts, secondary service, Make Safe and legacy temperature tests.
  Ruff and `git diff --check` passed. Offscreen visual inspection confirmed every row is fully visible.

## 2026-11-11: Shared Oxford protocol transactions

- Added tests/unit/instruments/contracts/test_oxford_transactions.py for both legacy
  Oxford drivers: acknowledgement ordering, rejection with error polling disabled,
  reply-free commands, numeric echoes, timeouts, delay forwarding and lock coverage.
- Existing driver, identity and engine tests retain coverage with explicit action replies.
  No tests were moved. IPS120 connection cleanup now covers a rejected remote command.
- Validation: 1,053 instrument and magnet tests passed on Python 3.14.7 and offscreen
  PyQt5. Ruff passed for all changed Python files. See the shared protocol audit note
  for the exact test scope and remaining physical hardware validation.

## 2026-11-11: Preserve X-ray operation errors in controller waits

- CI for the Oxford refactor confirmed one pre-existing failure across all four
  Python/Qt jobs: the generic controller guard masked a background motion error.
- Added a failure-check hook to SetEngineStateCommand. The diffractometer command
  lets a pending motion deliver its original exception, including when error status
  precedes ticket completion. Disconnect and shutdown still abort immediately.
- Added four deterministic notification-order and disconnect/shutdown cases to the
  existing X-ray command test module; no tests were moved or removed.
- Focused validation: 44 command/controller failure tests passed and Ruff passed.
- Full local validation: 4,482 tests passed, 2 skipped on Python 3.14.7/PyQt5;
  git diff --check passed. CI verification follows the corrective commit.

## 2026-12-11: Controller read timeouts during sweeps

- Added `tests/integration/sequence/test_controller_read_retry.py` for direct
  GPIB query recovery during magnet and temperature sweeps. The tests cover a
  timed-out reply, a silently dropped query, and a reported send timeout. They
  check fresh samples, subsequent script execution, and failure after a second
  timeout. No tests were moved.
- The simulated VISA resources retain the timed-out response until addressed
  Device Clear. The IPS120-10 handbook (§§7.6.5 and 7.6.10) and ITC503 handbook
  (§§8.6.5 and 8.6.10) describe buffer clearing and serial polling after a
  timeout. IPS120-10 §7.6.1 also specifies reading a response before sending
  the next command. The retry allows one GPIB poll interval after Device Clear
  before sending again.
- The IPS120 and ITC503 drivers send one read-only `X` probe after the reset and
  discard other replies until a complete model-specific status response is read.
  Tests cover delayed and malformed probe replies, the probe read limit, and
  the base driver's reset without a probe. Physical recovery during a running
  sweep still needs verification.
  [IPS120-10 handbook][ips120-device-clear] ·
  [IPS120-10 X command][ips120-x-command] ·
  [ITC503 handbook](https://web.ece.ucsb.edu/oewiki/images/3/35/ITC503.pdf#page=39) ·
  [ITC503 X command](https://groups.spa.umn.edu/zudovlab/manuals/cryogenics/ITC503.pdf#page=45)

[ips120-device-clear]: https://www.jlab.org/div_dept/physics_division/dsg/technical_documentation/HDice/Manuals_and_Specifications/Oxford%20IPS120-10.pdf#page=33
[ips120-x-command]: https://www.jlab.org/div_dept/physics_division/dsg/technical_documentation/HDice/Manuals_and_Specifications/Oxford%20IPS120-10.pdf#page=39

## 2026-12-18 Motor controller extension

- Moved the motor engine, Kinesis connection, panel and monitor suites to the
  extensions repository. Motor-specific cases in shared suites now run beside
  the extension, while the other controller cases still run in core.
- The extension integration tests exercise the installed provider, legacy
  sequence paths, the toolbar, Make Safe and profile selection.
- The 112 motor tests passed against the installed wheels with Python 3.14 and
  offscreen PyQt5.

## 2026-12-22 Sequence document controller

- Replaced tests of the former single-document helpers with application action
  tests for closing dirty tabs, cancelled or failed saves, migrated sequences,
  and data-file import. The multi-sequence suite checks tab rollback, close
  order after reordering, and restoration into the shared editor and engine.
- The application integration, UI widget, serializer and resource suites
  passed with 250 passed and 6 skipped under offscreen PyQt5. Full pytest
  collection found 5,199 tests.

## Controller extension ownership audit

- Moved the Thorlabs driver, simulated motor and APT selector tests to the
  motor extension. Core retains the motor contract and motion planning tests
  in `tests/unit/instruments/contracts/test_motor_controller.py`.
- The motor provider workflow checks that instrument entry points preserve the
  three saved driver names. The core discovery test checks that none of those
  names is registered without extension entry points.
- `pytest --collect-only -q` collected 5,166 core tests. Against a clean core
  wheel and an independently installed test provider, the focused core suites
  passed on PyQt5 (531 passed, 1 skipped) and PyQt6 (55 passed).
- The normal extension builds produced wheels with both guide formats. All four
  extension suites passed against the installed wheels under each Qt binding
  (333 passed per binding).

## Extension-owned sequence class aliases

- Core-only tests load sequence JSON with unavailable legacy and current
  step identifiers and verify that the error includes the affected step.
  The alias tests check canonical re-saving and conflicting registrations.
- Tested all 33 alias registrations from installed extension wheels on PyQt5
  and PyQt6. Each restored the expected class and wrote its current identifier.
  The focused core suites passed on both bindings (112 tests per binding).
- The four installed extension suites passed on both bindings (333 tests per
  binding), including loading historical sequences and running generated scripts
  that refer to their old plugin class paths.
- After removing the four former controller packages, fresh core wheels omit
  their namespaces. The developer probe imports the controller implementations
  from the extensions. All 33 aliases still resolve, and the focused core
  checks passed on PyQt5 and PyQt6 (22 tests per binding).
- Removed the instrument forwarding modules for pressure and mass flow,
  X-ray, Thorlabs and DAQ magnet. Fresh core wheels omit all twelve former
  instrument module and package paths. All 33 saved step aliases
  still resolve. The focused core and driver suites (73 tests) and all four
  installed extension suites (333 tests) passed on each Qt binding.
