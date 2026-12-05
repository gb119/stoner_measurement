"""A failed parallel 2182A read leaves the sequence and primary data usable."""

from unittest.mock import MagicMock, call, patch

import numpy as np
import pytest

from stoner_measurement.instruments.keithley import Keithley2182A
from stoner_measurement.plugins.command import PlotPointsCommand, SaveCommand
from stoner_measurement.plugins.trace import Keithley6221_2182APlugin


def test_secondary_mav_timeout_allows_plot_save_and_next_sweep(engine, qtbot, tmp_path):
    iv = Keithley6221_2182APlugin()
    iv.instance_name = "iv"
    iv._secondary_enabled = True
    iv._secondary_resource = "GPIB0::15::INSTR"
    iv._set_report_channel_statistics(True)
    iv._sweep_values = np.array([1.0, 2.0])
    source = iv._k6221 = MagicMock()
    source.wait_for_sweep_complete_srq.return_value = True
    primary = iv._k2182a = MagicMock()
    primary.read_buffer.return_value = (0.1, 0.2)
    secondary = iv._secondary_nanovoltmeter = MagicMock(spec=Keithley2182A)
    secondary.read_buffer.side_effect = [
        (0.3, 0.6),
        TimeoutError("Timeout waiting for MAV from GPIB address 15; last STB=0."),
        (0.4, 0.8),
    ]

    plot = PlotPointsCommand()
    plot.x_key = "motor:Angle"
    plot.y_entries = [
        {"key": "iv:IV R mean", "label": "R_xx", "error_key": "iv:IV R std"},
        {"key": "iv:IV secondary R mean", "label": "R_xy", "error_key": "iv:IV secondary R std"},
    ]
    save = SaveCommand()
    save.path_expr = "paths[angle]"
    save.incremental_save = True
    paths = [tmp_path / f"point{index}.txt" for index in range(3)]
    engine.add_plugin("iv", iv)
    engine.add_plugin("plot", plot)
    engine.add_plugin("save", save)
    engine.update_step_plugin_catalog([iv, plot, save])
    iv.engine_namespace["_values"]["motor:Angle"] = "angle"
    iv.engine_namespace.update(paths=[str(path) for path in paths], points=[])

    plotted, finished, failures = [], [], []
    plot.plot_point_with_errors.connect(lambda label, x, *_: plotted.append((label, x)))
    engine.script_finished.connect(lambda: finished.append(True))
    engine.script_failed.connect(failures.append)
    code = [
        "for angle in range(3):",
        *iv.generate_action_code(1, [], lambda *_: []),
        "    plot()",
        "    save()",
        "    points.append((iv.data['IV'].df, iv.channel_statistics))",
    ]
    with patch("stoner_measurement.plugins.trace.k6221_2182a.time.sleep"):
        engine.run_script("\n".join(code), customised=False)
        qtbot.waitUntil(lambda: bool(finished or failures), timeout=5000)

    assert not failures
    first, failed, recovered = engine.namespace["points"]
    assert first[0]["secondary V"].tolist() == [0.3, 0.6]
    frame, stats = failed
    assert frame["V"].tolist() == [0.1, 0.2]
    assert frame[["secondary V", "secondary R", "secondary P"]].isna().all().all()
    assert stats["IV R"]["mean"] == pytest.approx(0.1)
    assert np.isnan(stats["IV secondary R"]["mean"])
    assert np.isnan(stats["IV secondary R"]["std"])
    assert recovered[0]["secondary V"].tolist() == [0.4, 0.8]
    assert plotted == [("R_xx", 0), ("R_xy", 0), ("R_xx", 1), ("R_xx", 2), ("R_xy", 2)]
    failed_save = paths[1].read_text(encoding="utf-8").splitlines()
    header, *rows = [line.split("\t") for line in failed_save]
    data_rows = [row for row in rows if any(row[1:])]
    primary_col = header.index("iv:IV:V (V)")
    secondary_col = header.index("iv:IV:secondary V (V)")
    assert [float(row[primary_col]) for row in data_rows] == [0.1, 0.2]
    assert [row[secondary_col] for row in data_rows] == ["nan", "nan"]
    assert paths[0].exists() and paths[2].exists()
    assert secondary.method_calls == [
        call.set_buffer_feed_continuous_next(),
        call.initiate(),
        call.read_buffer(count=2),
        call.set_buffer_feed_continuous_next(),
        call.initiate(),
        call.read_buffer(count=2),
        call.recover_buffered_acquisition(),
        call.set_buffer_feed_continuous_next(),
        call.initiate(),
        call.read_buffer(count=2),
    ]
    source.enable_output.assert_not_called()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
