"""Tests for the published resistance statistics from Keithley IV traces."""

from math import sqrt

import numpy as np
import pytest

from stoner_measurement.plugins.trace import Keithley6221_2182APlugin


def test_current_reversals_cancel_each_meters_voltage_offset(qapp, monkeypatch):
    plugin = Keithley6221_2182APlugin()
    plugin._secondary_enabled = True
    plugin._secondary_prefix = "auxiliary"
    plugin._secondary_voltages = (0.5, 0.0, 0.5, 0.0)
    plugin._set_report_channel_statistics(True)
    plugin._set_transpose(True)
    pairs = [(0.001, 0.3), (-0.001, 0.1), (0.001, 0.3), (-0.001, 0.1)]
    monkeypatch.setattr(plugin, "_acquire_pairs", lambda _: pairs)

    trace = plugin.measure({})["IV"]

    np.testing.assert_allclose(trace.df["R"], [300.0, -100.0, 300.0, -100.0])
    assert plugin.get_channel_statistic("IV R", "mean") == pytest.approx(100.0)
    assert plugin.get_channel_statistic("IV R", "std") == pytest.approx(0.0)
    assert plugin.get_channel_statistic("IV R", "sem") == pytest.approx(0.0)
    assert plugin.get_channel_statistic("IV auxiliary R", "mean") == pytest.approx(250.0)
    assert plugin.get_channel_statistic("IV auxiliary R", "sem") == pytest.approx(0.0)
    assert plugin.reported_value_units()[f"{plugin.instance_name}:IV auxiliary R sem"] == "Ω"

    measured_statistics = plugin.channel_statistics
    plugin._differential_mode = True
    plugin._secondary_prefix = "renamed"
    plugin._set_report_channel_statistics(False)
    plugin._set_report_channel_statistics(True)
    assert plugin.channel_statistics == measured_statistics


def test_uses_signed_cyclic_slopes_and_filters_small_current_steps(qapp, monkeypatch):
    plugin = Keithley6221_2182APlugin()
    plugin._set_report_channel_statistics(True)
    scale = 2.0**-20
    current = np.array([0, 80, 81, 81.875, -18.125, -18.125]) * scale
    voltage = np.array([0, 160, 164, 214, -386, -145]) * scale
    pairs = list(zip(current, voltage, strict=True))
    monkeypatch.setattr(plugin, "_acquire_pairs", lambda _: pairs)

    plugin.measure({})

    # The 1%-boundary step gives 4 Ω, and the last-to-first pair gives 8 Ω.
    assert plugin.get_channel_statistic("IV R", "mean") == pytest.approx(5.0)
    assert plugin.get_channel_statistic("IV R", "std") == pytest.approx(sqrt(5))
    # Reference uncertainty from the covariance matrix of the four slopes.
    assert plugin.get_channel_statistic("IV R", "sem") == pytest.approx(1.2796797234)


@pytest.mark.parametrize(
    ("signs", "signed_noise_mv", "expected_sem"),
    [
        ((1, -1, -1, 1, 1, -1, -1, 1), (-1, -1, 1, 1, -1, -1, 1, 1), 1 / sqrt(3)),
        ((1, -1, 1, -1, 1, -1, 1, -1), (1, 1, 1, 1, -1, -1, -1, -1), 0.5),
    ],
    ids=["four-disjoint-pairs", "eight-overlapping-pairs"],
)
def test_resistance_sem_accounts_for_shared_voltage_readings(
    qapp, monkeypatch, signs, signed_noise_mv, expected_sem
):
    plugin = Keithley6221_2182APlugin()
    plugin._set_report_channel_statistics(True)
    current = np.asarray(signs) * 1e-3
    voltage = (50.0 + np.asarray(signed_noise_mv)) * current + 0.003
    pairs = list(zip(current, voltage, strict=True))
    monkeypatch.setattr(plugin, "_acquire_pairs", lambda _: pairs)

    plugin.measure({})

    # The disjoint slopes are 49, 51, 49, 51. The overlapping slopes are
    # 50, 51, 51, 51, 50, 49, 49, 49, with half-correlated neighbours.
    assert plugin.get_channel_statistic("IV R", "mean") == pytest.approx(50.0)
    assert plugin.get_channel_statistic("IV R", "sem") == pytest.approx(expected_sem)


@pytest.mark.parametrize("pairs", [[], [(0.001, 0.1)], [(0.0, 0.1), (0.0, 0.2)]])
@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_resistance_statistics_are_nan_without_a_valid_step(qapp, monkeypatch, pairs):
    plugin = Keithley6221_2182APlugin()
    plugin._set_report_channel_statistics(True)
    monkeypatch.setattr(plugin, "_acquire_pairs", lambda _: pairs)

    plugin.measure({})

    assert np.isnan(plugin.get_channel_statistic("IV R", "mean"))
    assert np.isnan(plugin.get_channel_statistic("IV R", "std"))
    assert np.isnan(plugin.get_channel_statistic("IV R", "sem"))


def test_resistance_statistics_do_not_pair_across_missing_readings(qapp, monkeypatch):
    plugin = Keithley6221_2182APlugin()
    plugin._set_report_channel_statistics(True)
    pairs = [(0.0, float("nan")), (0.001, 0.1), (0.002, float("nan")), (0.003, 0.4), (0.004, 0.6)]
    monkeypatch.setattr(plugin, "_acquire_pairs", lambda _: pairs)

    plugin.measure({})

    assert plugin.get_channel_statistic("IV R", "mean") == pytest.approx(200.0)
    assert plugin.get_channel_statistic("IV R", "std") == pytest.approx(0.0)
    assert np.isnan(plugin.get_channel_statistic("IV R", "sem"))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
