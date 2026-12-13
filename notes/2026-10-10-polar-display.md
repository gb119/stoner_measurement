# Polar display and angle-dependent measurements

The bundled `polar` display factory sits alongside Cartesian XY in the plot
display registry and installed entry points. Select **View > Plot display >
Polar traces**, then **Polar (angle, radius)** in Plot Trace or Plot Points.

## Input and orientation

- First coordinate (`binding.x`) is angle: normally motor position and the
  independent variable. Second (`binding.y`) is radius: the measured response.
- Command defaults are degrees, zero at the top (`angular_origin=90`), and
  positive angles clockwise. Thus 90 degrees is right, 180 bottom, 270 left.
- Source radians are selectable. Changing units in the form converts the zero
  direction so the physical orientation remains unchanged. Origin and direction
  remain explicit adjustable source descriptors; generic coordinate-descriptor
  defaults retain their mathematical meaning for API callers.
- Plot Trace takes equal-length arrays and replaces one persistent series.
  Plot Points takes scalars and appends to one persistent series. Polar bindings,
  uncertainties, styles, title and ID expressions are independent saved fields.

## Renderer and integration

The native PyQtGraph canvas projects angle/radius only for rendering and keeps
immutable raw samples for export and replay. It supports lines, points, styles,
visibility, titles, removal, linear angle/radius labels, radial uncertainty
segments and angular uncertainty arcs. Series share an origin and direction.
Signed radius reflects through the origin. NaNs leave gaps; lines retain
acquisition order and close only through repeated endpoints.

Factories remain lazy. Producers discover public capabilities rather than
renderer internals. Incompatible switching uses the existing Clear and switch /
Cancel path, retaining unsupported saved forms visibly. Cartesian semantics and
cylindrical/spherical coordinate ordering are unchanged.

The circular grid keeps a square aspect ratio. Angle-label units are a separate
saved preference. Auto range follows samples; manual zoom/pan retains its range
through later updates and replay, and Reset view restores automatic ranging.
Scoped widget close releases graphics and disconnects scene signals.

## Follow-up: polar configuration height

The polar input scroll area now expands into available vertical space in both
Plot Points and Plot Trace, replacing the fixed 290-pixel height with a minimum.
The command and form panels request that space ahead of their bottom stretches.
The controls remain top-aligned at their natural spacing, including the existing
colour, line/point styles and size controls. XY forms retain their normal sizing.
Two real configuration-page resize cases verify the growth, unchanged control
spacing, disappearance of scrolling in a tall page, and switching back to XY.
Focused command, surface, polar canvas and integration regressions passed:
**177 passed** with offscreen PyQt5. Ruff and `git diff --check` passed, and the
resized Plot Points form was rendered and visually inspected. This follow-up
did not rerun the full suite or hosted CI.

## Verification

### Follow-up: startup with the polar display selected

Startup attaches commands before execution. Saved/default XY Plot Points and
Plot Trace commands previously attempted to configure Cartesian axis names on
the polar adapter. `ensure_plugin_axes` now checks for Cartesian 2D support
before that setup, using public capabilities. It retains saved commands and
their axes without sending incompatible requests or falling back to legacy
axis creation.

Two regression cases load saved XY commands and attach them with both
`plot_client` and the application's `LegacyPlotFacade` present, then select the
polar form. The original exception was reproduced before the fix. Focused
command, polar, surface and menu tests passed: **166 passed**. Ruff, formatting
and `git diff --check` passed. This follow-up does not claim a hosted CI run.

The 27 dedicated unit/integration cases passed with offscreen PyQt5, Windows
fonts, Python 3.14.7 and Qt 5.15.15. They cover projection, uncertainty geometry,
worker execution, input validation, persistence, display replay and switching,
manual ranges and idempotent teardown. Ruff and errors-only Pylint passed;
selected plugin docstrings passed the structural documentation audit. The final
canvas and command form were rendered and visually inspected.

The Sphinx HTML build succeeded; it reports existing autosummary-stub and
unrelated heading warnings. The new polar documentation has no heading warnings.
The complete suite with coverage passed: **4,002 passed, 2 skipped** in 198.10
seconds (`--basetemp=.pytest-runtime/polar-final`). No
physical motor, live acquisition, hosted CI or alternative Qt binding was
exercised by these local checks.
