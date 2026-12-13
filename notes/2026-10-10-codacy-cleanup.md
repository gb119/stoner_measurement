# Codacy cleanup — 10 October 2026

## Scope and outcome

Refreshed all 20 main-branch issues at commit
`12d943b269e830bf8292178e0ea0e6969ec72c17`. See
[the issue summary](../codacy-reports/issues-summary.md) and per-issue CSV
for dispositions and before/after complexity evidence.

Addressed all 12 Python findings with behaviour-preserving helper extraction
and analyzer-friendly callable/exception narrowing. Retained eight Agentlinter
advisories: seven concern intentional maintainer contracts and structure;
one incorrectly flags the already defined Keithley `LIST` term. No remote
ignore actions or analysis exclusions were added; none of the downloaded
findings was suppressed. The control-wiring helper uses the existing plugin
convention for wide Qt control argument lists.

Plot Trace remains Y(X); Plot Points remains (X,Y). Public immutable plotting
contracts, append/surface schema validation, replay/reset transaction boundaries,
signal order, interruption and acknowledgement behaviour remain unchanged.

No tests were added or moved. The registry test double now raises a narrowed
local exception reference so Pylint can recognize the type. Existing discovery
failure coverage verifies the same contract.

## Reproduction

Run through `CONDA_EXE run -n stoner_measurement`. The Codacy launcher was
absent; substitute the cached official CLI's `dist/index.js` after `node`:

```text
codacy issues gh gb119 stoner_measurement --branch main --limit 1000 --output json
codacy repository gh gb119 stoner_measurement --output json
```

Use these Python file targets for Ruff lint/format and targeted Pylint
`--disable=all --enable=E0710,E1102,E1120`:

- `src/stoner_measurement/core/plotting/service.py`
- `src/stoner_measurement/core/plotting/surfaces.py`
- `src/stoner_measurement/ui/plotting_bridge.py`
- `src/stoner_measurement/ui/plotting/host.py`
- `src/stoner_measurement/ui/plotting/surface_canvas.py`
- `src/stoner_measurement/plugins/command/plot_points.py`
- `src/stoner_measurement/plugins/command/plot_trace.py`
- `tests/unit/ui/test_plot_display_registry.py`

Inspect McCabe graphs with `PathGraphingAstVisitor` on each production module:
all graphs, including extracted helpers, must have complexity at most 15.

The final regression selection is reproducible in PowerShell:

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$env:QT_QPA_FONTDIR = 'C:\Windows\Fonts'
$plotTests = @(
    'tests/unit/core/test_plotting_surfaces.py'
    'tests/unit/core/test_plotting_service.py'
    'tests/unit/ui/test_plot_display_registry.py'
    'tests/unit/ui/test_plot_display_host.py'
    'tests/unit/ui/test_plot_display_replacement.py'
    'tests/unit/ui/test_surface_canvas.py'
    'tests/unit/ui/widgets/test_plot_widget.py'
    'tests/unit/ui/widgets/test_plot_mouse_axes.py'
    'tests/unit/ui/widgets/test_plot_axis_removal.py'
    'tests/unit/plugins/command/test_plot_points_command.py'
    'tests/unit/plugins/command/test_plot_trace_command.py'
    'tests/unit/plugins/command/test_plot_markers_command.py'
    'tests/integration/sequence/test_plot_surface_commands.py'
    'tests/integration/sequence/test_plot_service_commands.py'
    'tests/integration/app/test_surface_displays.py'
    'tests/integration/app/test_plot_display_menu.py'
)
& $env:CONDA_EXE run -n stoner_measurement pytest @plotTests `
    --basetemp=.pytest-tmp-codacy-20261010d -p no:cacheprovider -q --tb=short
```

Result: 381 passed under Python 3.14.7 / PyQt5 5.15.11, Qt 5.15.15. Initial
regressions caught displaced decorators during extraction; decorators were
restored before the passing run. The final diff was reviewed for validation
order, state commit timing, cleanup, signal wiring and duplicate methods.

## Remaining work

The expected eight-issue remainder is a local disposition, not a remote result.
Push and reanalyze through the usual review workflow before claiming Codacy
clearance. Other Qt bindings, native OpenGL, live hardware and the full test
suite were not validated. The unrelated untracked `test.json` was preserved.
