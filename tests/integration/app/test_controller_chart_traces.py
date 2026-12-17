"""Record controller chart updates in the sequence and Data Manager."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from stoner_measurement.instruments.magnet_controller import MagnetState
from stoner_measurement.instruments.temperature_controller import SensorStatus
from stoner_measurement.magnet_control.types import MagnetEngineState, MagnetReading
from stoner_measurement.plugins.state_scan import CounterPlugin
from stoner_measurement.temperature_control.types import (
    TemperatureChannelReading,
    TemperatureEngineState,
)


def test_panels_publish_chart_updates_for_sequence(managed_measurement_app):
    app = managed_measurement_app()
    engine = app._engine
    magnet = app._magnet_panel
    temperature = app._temp_panel
    now = datetime.now(UTC)

    magnet._chart_recording.enabled.setChecked(True)
    temperature._chart_recording.enabled.setChecked(True)

    magnet._on_state_updated(
        MagnetEngineState(
            reading=MagnetReading(
                timestamp=now,
                field=0.25,
                current=1.5,
                voltage=0.1,
                heater_on=True,
                state=MagnetState.HOLDING,
                at_target=False,
            ),
            target_field=0.5,
        )
    )
    temperature._on_state_updated(
        TemperatureEngineState(
            readings={"A": TemperatureChannelReading("A", 250.0, now, status=SensorStatus.OK)},
            setpoints={1: 255.0},
            secondary=TemperatureEngineState(
                readings={"A": TemperatureChannelReading("A", 200.0, now, status=SensorStatus.OK)}
            ),
        )
    )
    magnet_trace = engine.evaluate_expression(engine.traces_catalog["Magnet chart"])
    assert magnet_trace.df[["Field", "Current", "Target"]].iloc[0].tolist() == [0.25, 1.5, 0.5]
    temp_trace = engine.evaluate_expression(engine.traces_catalog["Temperature chart"])
    assert temp_trace.df[["T_A", "SP_1", "secondary:T_A"]].iloc[0].tolist() == [250, 255, 200]


def test_chart_name_collision_preserves_both_catalogue_entries(engine):
    step = CounterPlugin()
    step.collect_data = True
    name = f"{step.instance_name}.data"
    owner = object()
    chart = engine.register_chart_trace(name, owner)
    engine.append_chart_sample(chart, 123.0, {("temperature", "K"): 200.0})
    engine.append_chart_sample(chart, 124.0, {("temperature", "°C"): -72.0})
    assert chart.df["temperature"].iloc[0] == 200.0
    assert chart.df["temperature"].isna().iloc[1]
    assert chart.units["temperature [2]"] == "°C"

    engine.update_step_plugin_catalog([step])
    assert engine.traces_catalog[name] == name
    chart_key = f"{name} (chart)"
    assert engine.chart_trace(name) is None
    assert engine.evaluate_expression(engine.traces_catalog[chart_key]) is chart
    with pytest.raises(ValueError, match="already exists"):
        engine.register_chart_trace(name.upper(), object())
    assert engine.register_chart_trace(name, owner) is chart

    engine.update_step_plugin_catalog([])
    assert engine.evaluate_expression(engine.traces_catalog[name]) is chart


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
