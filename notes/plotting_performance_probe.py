"""Reproducible offscreen probes; timings exclude on-screen painting and hardware.

Run with the project Conda interpreter and QT_QPA_PLATFORM=offscreen.
Production modules are never changed by this probe.
"""

import json
import statistics
import threading
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from qtpy.QtCore import QCoreApplication, QEvent, QObject, QTimer
from qtpy.QtWidgets import QApplication

from stoner_measurement.core.plotting.contracts import PlotData, PlotRequest, ResultStatus
from stoner_measurement.core.plotting.producers import generalised_update, xy_update
from stoner_measurement.core.plotting.regrid import regrid_trace
from stoner_measurement.core.plotting.service import PlotService, submit_many_from_plugin
from stoner_measurement.core.sequence_engine import SequenceEngine
from stoner_measurement.qt_compat import pyqtSignal
from stoner_measurement.ui.plot_widget import PlotWidget
from stoner_measurement.ui.plotting.cartesian import CARTESIAN_CAPABILITIES
from stoner_measurement.ui.plotting.host import PlotDisplayHost


def dispose(widget):
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def cartesian_probe(app, *, portable, style, points, bulk=False):
    owner = PlotDisplayHost() if portable else PlotWidget()
    widget = owner.display_widget if portable else owner
    xs = np.arange(points, dtype=float)
    widget.set_trace("signal", xs, np.sin(xs / 100))
    QApplication.processEvents()
    counts = Counter()
    for name in ("_refresh_trace_and_axis_controls", "_update_trace_display"):
        original = getattr(widget, name)

        def counted(*args, _original=original, _name=name, **kwargs):
            counts[_name] += 1
            return _original(*args, **kwargs)

        setattr(widget, name, counted)
    if portable:
        owner.service.descriptions_changed.connect(lambda: counts.update(["descriptions_changed"]))
    samples = []
    for _ in range(3):
        start = time.perf_counter()
        if bulk:
            update = xy_update("signal", range(100), range(100), append=True)
            result = owner.service.apply_now(PlotRequest(update)).wait(0)
            assert result.status == ResultStatus.APPLIED, result
        else:
            for i in range(100):
                if portable:
                    update = xy_update("signal", [i], [i], style=style, append=True)
                    result = owner.service.apply_now(PlotRequest(update)).wait(0)
                    assert result.status == ResultStatus.APPLIED, result
                else:
                    widget.append_point("signal", i, i)
                    if style:
                        widget.set_trace_style("signal", **style)
        samples.append((time.perf_counter() - start) * 1000)
        QApplication.processEvents()
    dispose(owner)
    return {
        "median_ms_per_100_points": statistics.median(samples),
        "counts_for_300_points": dict(counts),
    }


class NullBridge(QObject):
    """Isolate queue/ticket overhead from graphics work."""

    changed = pyqtSignal()
    capabilities = CARTESIAN_CAPABILITIES

    def validate(self, payload):
        pass

    def apply(self, payload):
        pass

    def descriptions(self):
        return (), ()


class WorkerDone(QObject):
    finished = pyqtSignal()


def worker_probe(app):
    bridge = NullBridge()
    service = PlotService(bridge)
    done = WorkerDone()
    done.finished.connect(app.quit)
    pause = threading.Event()
    pause.set()
    engine = SimpleNamespace(
        plot_client=service,
        _thread=SimpleNamespace(_stop_event=threading.Event(), _pause_event=pause),
    )
    times, idle_times, group_times, errors = [], [], [], []
    plugin = SimpleNamespace(
        sequence_engine=engine,
        _wait_for_plot_ready=lambda **kwargs: service.wait_until_idle(timeout=1),
    )
    engine.wait_for_plot_ticket = lambda ticket: SequenceEngine.wait_for_plot_ticket(engine, ticket)

    def work():
        try:
            for i in range(300):
                start = time.perf_counter()
                ticket = service.submit(PlotRequest(xy_update("signal", [i], [i], append=True)))
                result = SequenceEngine.wait_for_plot_ticket(engine, ticket)
                assert result.status == ResultStatus.APPLIED, result
                times.append((time.perf_counter() - start) * 1000)
            for i in range(100):
                ticket = service.submit(PlotRequest(xy_update("signal", [i], [i], append=True)))
                start = time.perf_counter()
                assert service.wait_until_idle(timeout=1)
                assert ticket.wait(0).status == ResultStatus.APPLIED
                idle_times.append((time.perf_counter() - start) * 1000)
            for _ in range(100):
                start = time.perf_counter()
                submit_many_from_plugin(
                    plugin, [xy_update(f"signal-{i}", [i], [i], append=True) for i in range(8)]
                )
                group_times.append((time.perf_counter() - start) * 1000)
        except Exception as exc:
            errors.append(str(exc))
        finally:
            done.finished.emit()

    thread = threading.Thread(target=work)
    QTimer.singleShot(0, thread.start)
    app.exec()
    thread.join()
    service.shutdown()
    assert not errors, errors
    return {
        "median_round_trip_ms": statistics.median(times),
        "p95_round_trip_ms": float(np.percentile(times, 95)),
        "idle_condition_median_ms": statistics.median(idle_times),
        "eight_series_group_median_ms": statistics.median(group_times),
    }


def intensity_probe():
    host = PlotDisplayHost(factory_id="intensity")
    xs, ys = np.meshgrid(np.arange(100, dtype=float), np.arange(100, dtype=float))
    update = generalised_update(
        "map",
        xs.ravel(),
        ys.ravel(),
        xs.ravel(),
        form="xy_intensity",
        append=True,
        duplicates="replace",
    )
    result = host.service.apply_now(PlotRequest(update)).wait(0)
    assert result.status == ResultStatus.APPLIED, result
    display = host.display
    display.refresh()
    QApplication.processEvents()
    times = []
    for _ in range(5):
        start = time.perf_counter()
        snapshot = display._surfaces["map"].snapshot()
        times.append((time.perf_counter() - start) * 1000)
    render_times = []
    changed_render_times = []
    for _ in range(5):
        start = time.perf_counter()
        display.canvas.render([snapshot], display.descriptions()[0], "viridis")
        render_times.append((time.perf_counter() - start) * 1000)
    for _ in range(5):
        changed = replace(
            snapshot,
            data=PlotData(
                {**snapshot.data.channels, "z": snapshot.data.channels["z"] + 1},
                snapshot.data.metadata,
            ),
        )
        start = time.perf_counter()
        display.canvas.render([changed], display.descriptions()[0], "viridis")
        changed_render_times.append((time.perf_counter() - start) * 1000)
    validation_counts = Counter()
    original = display._surfaces["map"].validate

    def validate(payload):
        validation_counts["renderer_surface_validations"] += 1
        return original(payload)

    display._surfaces["map"].validate = validate
    start = time.perf_counter()
    update = generalised_update(
        "map", [0], [0], [1], form="xy_intensity", append=True, duplicates="replace"
    )
    result = host.service.apply_now(PlotRequest(update)).wait(0)
    assert result.status == ResultStatus.APPLIED, result
    apply_ms = (time.perf_counter() - start) * 1000
    service_cells = host.service._surfaces["map"].cells
    display_cells = display._surfaces["map"].cells
    dispose(host)
    return {
        "cells": 10000,
        "snapshot_median_ms": statistics.median(times),
        "render_preparation_median_ms": statistics.median(render_times),
        "changed_frame_preparation_median_ms": statistics.median(changed_render_times),
        "one_cell_apply_ms": apply_ms,
        "validation_counts": dict(validation_counts),
        "separate_service_and_display_cell_stores": service_cells is not display_cells,
    }


def regrid_probe():
    results = {}
    for size in (1000, 20000):
        xs = np.arange(size, dtype=float)
        data = PlotData({"x": xs, "z": np.sin(xs / 100)})
        times = []
        for _ in range(3):
            start = time.perf_counter()
            result = regrid_trace(data, xs, policy="mean", bounds="nearest")
            times.append((time.perf_counter() - start) * 1000)
            np.testing.assert_array_equal(result.channels["z"], data.channels["z"])
        results[str(size)] = {"already_ordered_unique_grid_median_ms": statistics.median(times)}
    return results


if __name__ == "__main__":
    app = QApplication.instance() or QApplication([])
    results = {
        "qt_binding": __import__("qtpy").API_NAME,
        "scope": "Offscreen logical apply and graphics preparation; no frame presentation or hardware.",
    }
    for points in (1000, 20000):
        for portable, style in (
            (False, {}),
            (True, {}),
            (False, {"line_width": 2}),
            (True, {"line_width": 2}),
        ):
            results[
                f"{points}_points_{'service' if portable else 'direct'}_{'styled' if style else 'plain'}"
            ] = cartesian_probe(app, portable=portable, style=style, points=points)
    results["20000_points_service_bulk_100"] = cartesian_probe(
        app, portable=True, style={}, points=20000, bulk=True
    )
    results["worker_ticket"] = worker_probe(app)
    results["intensity"] = intensity_probe()
    results["regrid"] = regrid_probe()
    output = Path("notes/2026-10-10-plotting-performance-probe.json")
    output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))
