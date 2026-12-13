# PyQt5 / Python 3.14 CI access violation

## Failure and evidence

[Run 38063315172](https://github.com/gb119/stoner_measurement/actions/runs/38063315172),
commit `aab214015762372b2aa51c66e3b08bb151ff0f20`, failed only in the
[PyQt5 / Python 3.14 job](https://github.com/gb119/stoner_measurement/actions/runs/38063315172/job/114245806961).
Both PyQt6 jobs and PyQt5 / Python 3.12 passed.

Windows terminated pytest with an access violation (exit 139), during
`test_saved_point_command_generated_actions_and_markers`. The sequence worker
was waiting for a plot ticket, while the GUI thread had an invalid native
frame. There was no failed assertion. The isolated module and preceding CI
prefix passed locally, but the full coverage run reproduced the crash during
a later surface worker test.

Diagnostic GC callbacks recorded generation-1 cyclic collection in the sequence
worker (`SequenceThread._tracer` / surface preparation), reclaiming 3,789 objects
immediately before the subsequent GUI crash. PyQtGraph's installed
`util/garbage_collector.py` also documents that collection outside the GUI thread
can crash Qt. These observations support leftover Qt wrapper cycles as the
cause; the native stack does not identify a particular graphics item.

## Fix

The existing `managed_qt_widget` fixture drops its final loop-variable reference,
clears its retained widgets, and calls `gc.collect()` on the GUI thread after
closing widgets and draining deferred deletion. This reclaims unreachable
Python signal/parent cycles before a subsequent sequence worker can collect
them. Widget ownership remains scoped to each test. Automatic GC settings and
production plotting behavior are unchanged.

`tests/unit/ui/test_qt_widget_lifecycle.py` creates a cyclic QWidget, temporarily
disables automatic collection, and checks after teardown that its wrapper is
gone and its finalizer ran on the GUI thread. It restores the prior GC state.
This regression exposed the fixture's retained loop variable before that
reference was explicitly released.

## Validation

Commands use the project Conda environment, offscreen PyQt5 and Windows fonts.
Local versions: Python 3.14.7, PyQt5 5.15.11, Qt 5.15.15. CI used Python 3.14.8
with the same Qt versions.

- Initial full suite with GUI-thread collection: **3,974 passed, 2 skipped**,
  with coverage, in 202.40 seconds. This preceded the final loop-reference fix
  and new regression.
- Final regression plus original failing module: **9 passed**.
- Complete integration tests in three fresh subprocesses with coverage:
  **87 passed, 1 skipped** each (18.63, 14.61 and 13.96 seconds).
- Ruff check and format check pass for both changed Python files.

- Final full suite including the last-reference fix and regression:
  **3,975 passed, 2 skipped** with coverage in 190.31 seconds. Command:
  `conda run -n stoner_measurement python -m pytest --cov --cov-report= -x
  --tb=short -p no:cacheprovider --basetemp=.pytest-runtime/ci-gc-final`.
- `git diff --check` passes.

Hosted CI remains pending; PyQt6 is not installed in the local environment.
