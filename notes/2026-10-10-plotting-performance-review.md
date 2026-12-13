# Plotting performance review — 10 October 2026

Inspected checkout `b13a071c9fb69d1e193e8e4428dad4bbf9ae8377` on `main`.
The initial audit left production code unchanged. The baseline measurements
and proposals below concern the backend migration and Codacy refactors.
The implementation and final validation are recorded at the end of this note.

## Findings and measurements

The service adds measurable per-request overhead. However, full-trace redraw
and autoscaling already existed before the migration, and surface preparation
has larger avoidable costs than ticket waiting. The architecture can be improved
without abandoning portable backends or immutable producer requests.

The [probe script](plotting_performance_probe.py) writes
[latest raw measurements](2026-10-10-plotting-performance-probe.json). The table
below preserves the initial audit baseline. Runs used Python
3.14.7 / PyQt5, offscreen Qt and Windows fonts. Cartesian timings are medians
of three batches of 100 appended points, starting with the stated trace length;
each batch extends the same trace. Snapshot/render medians use five repetitions.
Construction and preload are excluded. Direct and service paths both retain
ordinary autoscaling; service timings include immutable request construction.

| Probe | Median |
| --- | ---: |
| Direct Cartesian append, initial 1,000 points, 100 appends | 31.7 ms |
| Service Cartesian append, initial 1,000 points, 100 appends | 50.4 ms |
| Direct Cartesian append, initial 20,000 points, 100 appends | 134.4 ms |
| Service Cartesian append, initial 20,000 points, 100 appends | 157.3 ms |
| One service request containing 100 points, initial 20,000 points | 138.6 ms |
| Worker/service round trip with a no-op display | 0.186 ms |
| Same worker round trip, 95th percentile | 0.282 ms |
| Default regrid of ordered unique 1,000-sample X/Z data | 13.3 ms |
| Default regrid of ordered unique 20,000-sample X/Z data | 260.2 ms |
| Snapshot of a 10,000-cell intensity map | 3.2 ms |
| Graphics preparation of that intensity map | 101.9 ms |
| One-cell logical application to that map | 0.6 ms |

These are local CPU/dispatch probes, not historical end-to-end benchmarks.
They exclude screen presentation, native GPU frame timing, instruments, normal
application load and attached configuration pages. Repeat-run variation was
noticeable, especially for styled traces; use timings as indications of scale,
not universal overhead percentages. Source comparisons with `c525161^` confirmed
that `append_point`, `_update_trace_display` and
`_refresh_auto_ranges_for_view_box` are unchanged from the pre-service version.

## Priority 1: avoid redrawing the whole Cartesian trace per appended sample

[The bridge](../src/stoner_measurement/ui/plotting_bridge.py) loops over a batch
and calls `append_point` once per sample. Each call in
[PlotWidget](../src/stoner_measurement/ui/plot_widget.py) transforms the complete
retained X/Y lists, calls `setData`, and recalculates automatic ranges. Even
linear mapping converts the lists and copies the resulting arrays. Repeated
single-point appends therefore have approximately quadratic cumulative data
processing cost as a trace grows.

The bulk probe observed 300 redraws for three requests of 100 points. Batching
only the service request saves dispatch/description work, not the dominant
redraw cost. This bottleneck is inherited, rather than introduced by the host.

Proposed first fix: add a GUI-owned append-many operation that extends retained
data once, redraws once and autoscales once per batch. Then consider dirty-series
rendering at a bounded frame cadence, retaining all acquired points in logical
state while coalescing visual frames. Queue completion must still mean the
complete logical update was accepted; export, clear and switching need explicit
flush behaviour. Preserve standalone widget behaviour unless deliberately
introducing an opt-in deferred mode. Incremental extrema and chunked buffers
are later improvements; do not decimate or discard canonical acquisition data.

## Priority 1: fast-path already compatible surface trace grids

[The default regrid](../src/stoner_measurement/core/plotting/regrid.py) sorts,
creates an array per X group, and iterates every group in Python for each
channel, even when all coordinates are already ordered and unique. It also
computes reduced X values that are discarded when X has no uncertainties.
[Trace form execution](../src/stoner_measurement/plugins/command/plot_forms.py)
performs this before submission, so its cost directly delays the measurement
sequence. The 20,000-sample ordered-grid probe took 260 ms without duplicates
or any required interpolation.

Proposed first fix: detect strictly ordered, tolerance-separated X coordinates
and an identical target grid, and reuse the captured immutable data when signal
and uncertainty semantics permit. Handle non-finite values exactly as the
existing reducer does; do not blindly return infinity-valued channels or retain
uncertainties where the existing calculation produces NaN. Vectorize duplicate
reduction using group boundaries/counts rather than one NumPy call per sample.
Preserve mean/first/last policy, tolerance, NaN gaps, nearest/missing bounds and
uncertainty propagation. The existing strict mode is not a substitute for this
optimization because it deliberately changes duplicate handling.

## Priority 1 for surfaces: retain graphics and update changed data

[SurfaceCanvasDisplay](../src/stoner_measurement/ui/plotting/surface_canvas.py)
already separates logical acceptance from painting with a 40 ms single-shot
timer. That timer is not a compulsory 40 ms wait for measurement execution.
But refresh snapshots all visible surfaces and
[both graphics canvases](../src/stoner_measurement/ui/plotting/surface_graphics.py)
clear and recreate scene items, colour bars and geometry every frame. Intensity
rebuilds a picture with a Python loop over all cells. XYZ additionally rebuilds
axes/ticks, colour scales, point geometry and surface triangulation; surfaces
currently also add a scatter layer. Large frame preparation blocks the same
GUI thread needed to acknowledge subsequent measurement requests.

The 10,000-cell intensity graphics probe alone exceeded the 40 ms nominal frame
budget. Reducing the timer interval would increase GUI contention.

Proposed fix: persist graphics, axes and colour bars; track dirty series/rows;
cache ordered snapshots and topology by revision. Use an image path for regular
rectilinear intensity grids and a tiled/row picture cache for irregular or sparse
grids. Preserve exact cell edges, missing cells, manual view limits and source
readout. Reuse XYZ item instances and update their buffers; recompute topology
only where grid occupancy changes. An optional surface-vertex scatter overlay
could reduce work when the mesh suffices. Validate native OpenGL separately.

## Priority 2: reduce service metadata and repeated style work

[PlotService](../src/stoner_measurement/core/plotting/service.py) rebuilds and
emits descriptions after every operation. A display `changed` signal can trigger
another rebuild during the same operation. The styled probe observed 600
description notifications for 300 points; the plain probe observed 300.
Cached plugin configuration bindings compare snapshots and avoid rebuilding
their selectors, but still receive these notifications and calculate snapshots.

Repeated styles also run curve setters and invoke the controls-state comparison.
The controls table already has an equality cache: it does not rebuild rows for
identical styles. However, its state-change signal is emitted before that check,
so it still causes service metadata work. Axis-label accumulation and assigning
the same axis pair already have early returns. Legacy rendering signals are
disconnected when the portable client is present; there is no second full data
render from the plugin's observation signals.

Proposed fix: suppress unchanged styles before graphics setters, distinguish
data updates from description changes, and emit description notifications only
when public metadata actually changes. Retain notifications for series creation,
removal/title/visibility, axes and capability/display changes. Use revision-based
caches to avoid repeatedly traversing all series. Keep observation signals and
renderer preference notifications intact.

## Priority 2: consolidate surface validation and avoid redundant captures

A surface request validates its grid once in the service, twice through display
validation, and once again preparing display commit. The probe counted three
renderer validations, in addition to the service validation. Service and display
also keep separate canonical cell dictionaries. This is additional work/memory,
although ordinary cell application remains incremental rather than rebuilding
the whole table per incoming point.

Proposed fix: retain prepared grid transactions within each layer, tied to an
immutable request and current state revision, and consume them on successful
commit. Preserve safe direct display application, rejection before mutation and
failed-render rollback. Do not simply remove validation or hand out a mutable
cross-thread grid. Consider a GUI-owned canonical assembly shared through an
explicit internal interface after measuring memory at realistic scan sizes.

`PlotData` intentionally snapshots columns into immutable byte buffers.
Surface trace execution captures input, regrid output and the generalized
request again. Reuse already captured immutable storage through a trusted
construction path where possible. Merely setting a mutable array's write flag
is insufficient to guarantee isolation from acquisition buffers.

Non-surface XYZ appends and Cartesian uncertainty appends concatenate their
entire histories per update. The former affects custom line/point producers;
bundled surface point commands use incremental cell assembly. Use chunks or
amortized buffers and materialize only for paint/export, preserving errors.

## Priority 2/3: scheduling, backpressure and long-run memory

`submit_from_plugin` awaits each complete request before proceeding, including
each Y/Z series separately. This protects error reporting and ordering but
serializes GUI handovers. A composite operation or bounded group submission
with one group barrier can improve multi-series updates; keep cancellation,
partial failures and no-drop acquisition semantics explicit. An asynchronous
streaming mode is a larger contract change, not a safe global toggle.

`wait_for_plot_ticket` waits on a condition that wakes immediately on completion.
The no-op-display worker probe confirms the 10 ms wait argument is not a fixed
sleep or 100 Hz limit. The separate `wait_for_plot_ready` loop does sleep in
10 ms increments while any request is pending; this polling predates the
migration. Use a service idle condition for that path while retaining pause/stop
checks. Do not remove the precheck without considering concurrent producers.

The queue accepts up to 128 pending requests and raises when full. Its drain
loop has no time/request budget, and every submission posts a wake event,
including synchronous GUI calls that immediately drain themselves. Under
sustained asynchronous producers, a long drain can delay timers and interaction;
the pending cap does not bound the total work in a continuously refilled drain.
Coalesce wakes and yield after a small dispatch budget, preserving order and
terminal acknowledgement. Keep synchronous `apply_now` and re-entry guarantees.
Define explicit backpressure rather than increasing the cap or silently dropping
requests. A capacity failure is not the first suspect for ordinary serial plugins.

Completed UUIDs remain in `_seen` for the service lifetime, and Cartesian appends
retain one immutable `PlotData` chunk per request. Both increase memory overhead
in long runs. Compact chunks periodically into larger immutable blocks. Changing
deduplication retention needs an explicit identity/contract decision: silently
evicting `_seen` entries would violate lifetime request-ID rejection.

## Suggested implementation order and verification

1. Add append-many rendering, unchanged-style guards and description deduplication.
2. Add the safe regrid fast path and vectorized duplicate reduction.
3. Persist intensity/XYZ graphics and introduce dirty revision caches.
4. Consolidate prepared validation and captured buffers where measurements justify it.
5. Add bounded multi-series submission and event-driven readiness; improve wake/drain scheduling.

Use deterministic operation-count checks to establish one redraw per batch,
no unnecessary description notification and reuse of unchanged topology. Keep
timing probes separate from brittle CI timing assertions. Regression cases
must cover immediate logical state, append/replace errors, clear/reset, replay,
metadata/capability changes, stop/pause and queued failure recovery. Compare
multiple trace lengths and map sizes, then measure request latency and actual
native frame times during realistic measurement workloads on supported bindings.

Reproduce the probes through `CONDA_EXE run -n stoner_measurement python
notes/plotting_performance_probe.py` with `QT_QPA_PLATFORM=offscreen` and
`QT_QPA_FONTDIR=C:\Windows\Fonts`.

## Implementation and validation

Implemented the five batches in the proposed order, preserving the public XY
semantics, capability checks, immutable acquisition snapshots, duplicate-cell
policies and synchronous GUI completion. Each batch ran plotting tests and the
probe script before moving on.

1. Cartesian bulk append now converts all samples before mutation, extends
   the retained lists once and redraws/autoscales once. Identical styles return
   after validation, and identical public descriptions do not emit another
   notification. The batch selection passed 265 tests; three 100-point requests
   now produce three redraws rather than 300.
2. Regridding returns captured data directly only for a matching, ordered,
   tolerance-separated, finite grid without uncertainties. Other cases retain
   interpolation and use vectorized duplicate reduction, including acquisition
   order for first/last and independent-error propagation for means. The batch
   selection passed 73 tests, including NaN/error and duplicate-policy cases.
3. Surface snapshots cache their immutable assembly until commit or template
   change. Intensity retains scene items and colour bars; sufficiently dense,
   exactly uniform grids use an owned RGBA image, while irregular/sparse grids
   retain exact cell pictures. XYZ retains native mesh/point/line items and
   connectivity until coordinates or finite-cell occupancy change. Physical
   axis bounds still invalidate dependent geometry. The batch selection passed
   86 tests; later checks also cover retained colour-bar ordering and native
   GPU painting after updating an existing mesh.
4. Surface displays reuse prepared validation only for the same immutable
   payload and unchanged state revision. Successful application consumes it;
   another validation clears it. `PlotData` reuses only contiguous, read-only
   arrays whose direct base is immutable bytes. Read-only views over mutable
   acquisition arrays are still copied. The batch selection passed 168 tests.
5. Workers can submit captured surface updates in groups of at most 16,
   additionally capped by the service queue capacity. Requests retain individual
   tickets and ordering. Failure/unsupported/cancellation cancels the group's
   remaining queued members; unrelated producers continue. Capacity/duplicate
   rejection happens before group acceptance. GUI/compatibility producers stay
   synchronous, and ordinary XY expression evaluation stays sequential.
   Readiness uses a condition that wakes on completion while retaining bounded
   pause/stop checks. Queue wakes coalesce, synchronous calls avoid redundant
   wakes, and asynchronous drains yield after 16 applied requests or 5 ms.
   The initial batch selection passed 160 tests. Additional tests verify group
   capacity rejection, failure isolation, dispatch yielding and engine use of
   the idle condition.

| Probe | Audit baseline | Final median |
| --- | ---: | ---: |
| One 100-point service append, initial 20,000-point trace | 138.6 ms | 1.80 ms |
| Ordered unique 20,000-sample regrid | 260.2 ms | 0.092 ms |
| 10,000-cell intensity snapshot | 3.2 ms | 0.0004 ms |
| Changed 10,000-cell intensity frame preparation | 101.9 ms | 6.39 ms |
| Unchanged intensity frame preparation | 101.9 ms | 0.28 ms |
| No-op-display worker ticket round trip | 0.186 ms | 0.196 ms |
| Idle-condition wake | Not separately measured | 0.073 ms |
| Eight captured series through one worker group | Not separately measured | 0.55 ms |

Per-batch raw results: [batch 1](2026-10-10-plotting-performance-batch1.json),
[batch 2](2026-10-10-plotting-performance-batch2.json),
[batch 3](2026-10-10-plotting-performance-batch3.json),
[batch 4](2026-10-10-plotting-performance-batch4.json),
[batch 5/final](2026-10-10-plotting-performance-batch5.json).
The probe gained changed-frame, idle-condition and worker-group measurements
during implementation. In batches 3/4, the original frame-preparation probe
alternated old/new data and therefore included regeneration. The final probe
measures unchanged frames separately. The final timing run had no concurrent
test process. Timings remain local preparation/dispatch measurements; the native
framebuffer check proves GPU correctness, not on-screen frame throughput.

Final regression selection: **560 passed** with `-vv`, offscreen Qt, Windows
fonts, `-p no:cacheprovider` and a fresh `--basetemp`. It includes all plotting
contracts/regrid/surface/service modules; registry/host/replacement/canvas;
plot/axis widgets; points/trace/marker commands; surface/service sequence and
display integration; display menus/examples; and `tests/test_sequence_engine.py`.
The final log is `.pytest-runtime/plot-perf-final-combined.log` (ignored runtime
output). Native `QT_QPA_PLATFORM=windows` framebuffer validation passed **1 test**,
including reuse and GPU painting of an updated mesh. Python 3.14.7, PyQt5 5.15.11
and Qt 5.15.15 were validated; other bindings and measurement hardware were not.

Ruff check/format and `git diff --check` pass. Error-level Pylint passes for
the other nine changed production files; `regrid.py` still reports its inherited
NumPy `finfo.eps` inference false positive on line 10. The changed service,
regrid and graphics helpers have McCabe complexity at most 15; XYZ rendering
uses cohesive cleanup, bounds, series and colour-bar helpers.

A quiet combined run reproduced a Windows Qt access violation during a surface
worker wait. This pattern was documented before these changes. The relevant
host/pages already use scoped managed fixtures, and verbose combined plus
focused quiet runs pass. The quiet-run failure remains unresolved; no global
cleanup or exception suppression was added. The initial native test extension
also correctly rejected duplicate cells until its fixture explicitly selected
the existing Replace policy.

Remaining limits: individual XY point submissions still redraw/autoscale the
whole retained trace. Non-surface XYZ and Cartesian uncertainty appends retain
their history concatenation paths. Canonical service/display cell stores remain
separate, and completed request IDs retain their lifetime reservation. Chunk
compaction, asynchronous XY streaming and deduplication retention changes need
separate contracts and workload evidence.
