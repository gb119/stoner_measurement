# CI pytest display-selection regression

Run [38441297520](https://github.com/gb119/stoner_measurement/actions/runs/38441297520)
on commit `e6fbf64f99fbc288150907b2934fea50be9c2173` failed in all four
Windows jobs (PyQt5/PyQt6, Python 3.12/3.14). Each job reported the same eleven
failures, with 4017 passes and two skips. Generated scripts now select the
sequence's preferred display before configuring plugins; the Keithley set and
Reconfigure command tests executed these scripts with an engine lacking a host.
They raised `No plot display host is attached to the sequence engine` before
reaching their acquisition, readiness or cleanup assertions. This was reproduced
locally: eleven failures and seventeen passes in the two affected modules.

## Repair

The shared opt-in `null_plot_display_host` fixture in `tests/conftest.py` attaches
a test-only host and the real `PlotService` with no renderer. It creates no
widgets, models Cartesian/polar selection, and rejects unknown or cancelled
selections. Plotting requests finish with `NO_DISPLAY`; capabilities are `None`.
This avoids claiming that discarded data was rendered or advertising unsupported
plotting features. The fixture shuts down its service at teardown.

The two affected command modules opt into this fixture. They execute the real
`SequenceEngine.select_display_plugin` helper and retain every existing command
assertion. Production display requirements and registry entries are unchanged.
This is test infrastructure, not a selectable application display plugin.

`tests/unit/core/test_null_plot_display_host.py` covers generated-script execution
in the engine worker, no-display request completion, failed selection rollback,
and cancellation. Existing app integration tests exercise actual widget
replacement, preserving the boundary between the fake host and renderer tests.

## Validation

Commands use the project Conda environment, offscreen Qt and Windows fonts.
The local stack is Python 3.14.7 / PyQt5 5.15.11. Ruff check/format and whitespace
checks pass for all four changed Python files.

The complete single-process suite passed with coverage reporting and a clean
process exit: **4031 passed, 2 skipped in 246.00 seconds**, 83% total coverage.
JUnit reports 4033 collected cases and zero failures/errors. This includes the
eleven formerly failing cases, three new null-host cases, and real display
selection/rollback/cancellation integration coverage.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$env:QT_QPA_FONTDIR = 'C:\Windows\Fonts'
& $env:CONDA_EXE run --no-capture-output -n stoner_measurement pytest --cov `
  --cov-report=term --junitxml=.pytest-ci-null-results.xml -p no:cacheprovider `
  --basetemp=.pytest-ci-null-full-20261013
```

Conda startup requires approved execution outside the sandbox on this machine
because sandboxed startup fails with a Windows DLL relocation error. The hosted
four-cell matrix still requires a run on the patched commit; local PyQt5/Python
3.14 evidence does not confirm PyQt6 or Python 3.12.
