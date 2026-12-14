# Codacy Issues Summary

Repository `gh/gb119/stoner_measurement`, branch `main`

Verified commit `eceec5ddfe9fe79bf3ca7af9b5ee4054ada18be5`

Analysis completed at `2026-12-14T11:54:06.984Z`.

## Current result

The arbitrary-function scan preview teardown fix passed the Codacy quality gate
with zero new issues and zero fixed issues. [Codacy commits](https://app.codacy.com/gh/gb119/stoner_measurement/commits)

## Verified CI and coverage

- GitHub Actions run `49280081648` passed on `eceec5d`. All four combinations
  of Python 3.12 and 3.14 with PyQt5 and PyQt6 passed. The coverage job passed
  and uploaded the merged report to Codacy.
  [GitHub Actions run](https://github.com/gb119/stoner_measurement/actions/runs/49280081648)
- Codacy reports **88.16% coverage** for `eceec5d`, above the repository's
  85% goal. [Codacy coverage](https://app.codacy.com/gh/gb119/stoner_measurement/coverage)
- The full local suite passed with 5,429 tests and two skips on Python 3.14.10
  with offscreen PyQt6 6.8.1. Ruff passed for the fixture change.

## Historical findings from 23 November 2026

Codacy analysed `a43190d39da09248a4c3a5a044b1631b92af0ef7` at
`2026-11-23T20:47:37.818Z`. Its quality gate passed with zero new issues and
six fixed issues. The `main` branch had grade A and its complete issue search
returned zero active issues. The JSON snapshots and active-issue CSV in this
directory describe that earlier report.

Bandit `B102` and Pylint `W0122` each flagged the same three test-only `exec()`
calls at the following lines in the parent commit.

- `tests/unit/plugins/monitor/test_monitor_plugin.py`, line 128. The success
  test runs the generated monitor action on the sequence engine and checks
  the returned reading, cache and single signal emission.
- `tests/unit/plugins/monitor/test_monitor_plugin.py`, line 179. The failure
  test runs the generated action on the engine and checks the reported error,
  the last successful reading and the absence of another reading signal.
- `tests/unit/plugins/state/test_execution_parity.py`, line 80. The scan and
  sweep tests run a full generated sequence through the engine and verify
  data collection, child failures and disconnection against direct execution.

The [resolution history](resolved-issues.csv) records all six findings with
their original Codacy result IDs, fix commit and analysis timestamp.

### Earlier CI and coverage

- GitHub Actions run `45262950792` passed on `a43190d`. All four combinations
  of Python 3.12 and 3.14 with PyQt5 and PyQt6 passed. The coverage job passed
  and uploaded the merged report to Codacy.
  [GitHub Actions run](https://github.com/gb119/stoner_measurement/actions/runs/45262950792)
- Codacy reports **87.41% coverage** for `a43190d`, above the repository's
  85% goal. [Codacy coverage](https://app.codacy.com/gh/gb119/stoner_measurement/coverage)
- All 168 focused monitor and state plugin tests passed locally on Python
  3.14.7 with PyQt5. Ruff, targeted Bandit `B102` and Pylint `W0122` also passed.
