# Cartesian bottom-axis clipping

The Cartesian display moved its default bottom axis from PyQtGraph's reserved
row 3 to row 4 when laying out named axes. It now keeps the default in row 3;
additional bottom axes occupy subsequent rows.

PyQtGraph reserves 80% of the bottom label's bounding height and positions it
with a five-pixel outward nudge. The local themed reproduction measured the
label extending 4.8 pixels beyond the graphics viewport at several window
heights. `_SelectableAxisItem` now reserves the full label height when its
height is automatic and places the label within the allocated axis. Explicit
axis heights and visibility remain respected. The local reproduction exposed
partial label clipping rather than reproducing complete absence of the axis.

Added four parameterized viewport-containment cases to the existing plot-widget
test module: 11/18-point labels, one/two bottom axes, extra top/right axes,
an expanded legend and repeated 700/400/900-pixel window heights. Rendering
inspection shows the bottom ticks and label inside the plot viewport.

Validation through the project Conda environment, Python 3.14.7 / PyQt5 5.15.11:

- Plot/axis widgets, display host/replacement, service and sequence integration:
  171 passed, offscreen Qt with Windows fonts.
- The four new cases also passed separately with `QT_SCALE_FACTOR=1.5`.
- Ruff check/format, error-level Pylint for `plot_widget.py` and
  `git diff --check` passed.

No plotting-data, range, backend or saved-preference behavior was changed.
Other Qt bindings and the user's running application were not exercised.
