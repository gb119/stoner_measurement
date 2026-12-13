# Per-sequence display preferences

Each sequence document stores its authored display factory ID in the top-level
`display_plugin` JSON field. The shared live `SequenceEngine` exposes the active
document's `preferred_display_plugin`; inactive tabs retain theirs in their
serialized documents. The existing document digest includes this field, so
changing the preference marks the sequence as modified. Older documents default
to `cartesian` and remain clean when initially loaded.

Successful View-menu display selection updates the active sequence. Copied
steps carry the active sequence's preference, while pasting steps into an
existing sequence keeps that destination's preference. Saved measurement
metadata carries the preference through Import Sequence from Data. The
`display_plugin` metadata key and `select_display_plugin` script helper are
reserved instance names; existing reserved-name migration handles older names.
Identifier renaming never rewrites the display factory ID.

## Tab mismatch choices

Selecting a document with a different requested display presents three choices:

- **Use current display for sequence** changes its saved preference and dirty
  state without replacing the display.
- **Switch to sequence display** selects its requested factory, clearing plotted
  state only after the replacement successfully initializes.
- **Ignore** retains the document preference and current display. This is the
  Escape/window-close action. The generated script still selects the preference
  when run.

Matching preferences need no dialog. A failed requested replacement retains the
outgoing sequence, display, and selected tab. Missing factories are reported,
rather than silently substituting another renderer. The startup/default-template
path retains its existing template-loading policy.

## Script selection

Generated scripts call `select_display_plugin(factory_id)` before instantiation,
connection, or configuration. `SequenceEngine.select_display_plugin` is also
available to direct callers. If the requested factory is already active, it
returns immediately without waiting, recreating the widget, clearing plots, or
changing axes/settings.

For a different factory, the script worker waits for accepted plotting work,
then hands replacement to the GUI thread and waits for completion. This required
selection bypasses the measurement-engine idle restriction because the worker
itself is waiting for it; the plot-service replacement guard remains active.
Manual menu switching retains its existing idle/replay/reset-dialog behavior.
Stopped workers cancel outstanding handovers so shutdown does not wait forever
for an undelivered GUI request. Acquired plugin data is retained across resets.

## Validation

On Python 3.14.7 / PyQt5 5.15.11, offscreen with Windows fonts:

- 353 passed, 2 skipped across `tests/integration/app`,
  `tests/integration/sequence`, the serializer and sequence-engine suites,
  SaveCommand, the display host, and clipboard tests.
- New integration coverage checks per-tab persistence, clipboard JSON, all
  three mismatch choices, same-display preservation, worker replacement while
  the engine is busy, rollback, cancellation, and saved-data metadata.
- Ruff and `git diff --check` passed.
- Targeted mypy reports 23 existing errors. A `--shadow-file` comparison with
  the six untouched `HEAD` modules reports the same errors; none were introduced.

Run tests through `conda run -n stoner_measurement pytest`, using
`--basetemp=.pytest-display-preference-final2 --timeout=30` for this selection.
Keep temporary test files outside `.pytest-runtime`, which individual tests may
clean. Windows blocked sandboxed Conda startup with a DLL relocation error, so
the checks ran with approved execution outside the sandbox. Other Qt bindings,
native OpenGL rendering, hardware, and hosted CI were not validated here.
