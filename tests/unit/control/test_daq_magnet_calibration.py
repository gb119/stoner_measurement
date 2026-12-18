"""Test NI MAX resolution and calibrated magnet operations without a device."""

import sys
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest

from stoner_measurement.daq_magnet_control.engine import (
    DaqMagnetService,
    FieldOperationState,
    FieldSettleTimeout,
)
from stoner_measurement.instruments.daq_magnet_backend import (
    NidaqmxMagnetBackend,
    SimulatedMagnetBackend,
    resolve_magnet_profile,
)
from stoner_measurement.instruments.daq_magnet_profile import FieldSegment, MagnetProfile
from stoner_measurement.instruments.daq_magnet_scale import MagnetScale
from stoner_measurement.instruments.daq_reservations import (
    DaqReservations,
    DaqResource,
    DaqResourceBusy,
)


def _linear(name, units, slope, *, prescaled="VOLTS", offset=0):
    return SimpleNamespace(
        name=name,
        pre_scaled_units=SimpleNamespace(name=prescaled),
        scaled_units=units,
        scale_type=SimpleNamespace(name="LINEAR"),
        lin_slope=slope,
        lin_y_intercept=offset,
    )


def _voltage(name, physical, *, scale=None, output=False):
    prefix = "ao" if output else "ai"
    return SimpleNamespace(
        name=name,
        chan_type=SimpleNamespace(name="ANALOG_OUTPUT" if output else "ANALOG_INPUT"),
        physical_channel=SimpleNamespace(name=physical),
        **{
            "ai_meas_type" if not output else "ao_output_type": SimpleNamespace(name="VOLTAGE"),
            f"{prefix}_voltage_units": SimpleNamespace(
                name="FROM_CUSTOM_SCALE" if scale else "VOLTS"
            ),
            f"{prefix}_custom_scale": scale,
            "ai_term_cfg": SimpleNamespace(name="DIFF"),
        },
    )


@pytest.fixture
def ni_profile():
    return {
        "backend": "nidaqmx",
        "commissioned": True,
        "calibration": "Test coil",
        "output": {"task": "Supply", "task_channel": "Coil demand"},
        "feedback": {"channel": "Dev1/ai0", "scale": "Pickoff"},
        "field": {"global_channel": "Hall"},
        "current": {"task": "Readbacks", "task_channel": "Actual current", "scale": "Current"},
        "voltage": {"task": "Readbacks", "task_channel": "Actual voltage", "scale": "Voltage"},
        "output_limits": [-4, 4],
        "field_limits": [-1, 1],
        "command_kind": "current",
        "supply_field_scale": "Coil",
        "maximum_rate": 10,
        "sample_rate": 100,
        "settle_tolerance": 0.005,
        "settle_dwell": 0.01,
        "max_sample_age": 1,
        "feedback_tolerance": 0.02,
        "safe_field": 0,
    }


@pytest.fixture
def max_resources():
    scales = {
        "Demand": _linear("Demand", "mA", 2000),
        "Pickoff": _linear("Pickoff", "V", 2),
        "Hall": _linear("Hall", "mT", 500),
        "Current": _linear("Current", "A", 4),
        "Voltage": _linear("Voltage", "V", 10),
        "Coil": _linear("Coil", "T", 0.25, prescaled="AMPS"),
    }
    opened = []
    closed = []

    @contextmanager
    def saved(name, *, ai=(), ao=()):
        opened.append(name)
        try:
            yield SimpleNamespace(ai_channels=(*ai, *ao), ao_channels=(*ai, *ao))
        finally:
            closed.append(name)

    @contextmanager
    def temporary():
        data = SimpleNamespace(ai_channels=())

        def add(channels):
            data.ai_channels = channels

        data.add_global_channels = add
        opened.append("global")
        try:
            yield data
        finally:
            closed.append("global")

    system = SimpleNamespace(
        tasks={
            "Supply": SimpleNamespace(
                load=lambda: saved(
                    "Supply",
                    ao=(
                        _voltage("Other output", "Dev1/ao1", output=True),
                        _voltage("Coil demand", "Dev1/ao0", scale=scales["Demand"], output=True),
                    ),
                )
            ),
            "Readbacks": SimpleNamespace(
                load=lambda: saved(
                    "Readbacks",
                    ai=(
                        _voltage("Actual current", "Dev2/ai3"),
                        _voltage("Actual voltage", "Dev2/ai4"),
                    ),
                )
            ),
        },
        global_channels={"Hall": _voltage("Hall", "Dev2/ai2", scale=scales["Hall"])},
    )
    return SimpleNamespace(
        resolve=lambda profile: resolve_magnet_profile(
            profile, system, temporary, scales.__getitem__
        ),
        system=system,
        opened=opened,
        closed=closed,
    )


def test_resolved_max_aliases_and_scales_verify_a_real_field_operation(
    qapp, ni_profile, max_resources
):
    configured = MagnetProfile.from_settings(ni_profile)
    reservations = DaqReservations()

    class FakeProductionIO(SimulatedMagnetBackend):
        commanded = []

        def resolve_profile(self):
            self.profile = max_resources.resolve(configured)
            return self.profile

        def open(self):
            with pytest.raises(DaqResourceBusy):
                reservations.acquire("other output", [DaqResource.physical("Dev1/ao0")])
            with pytest.raises(DaqResourceBusy):
                reservations.acquire("other input", [DaqResource.physical("Dev2/ai2")])
            assert not self.commanded

        def read(self):
            return (
                self.command / 2,
                self.command + self.field_offset,
                self.command / 2,
                self.command * 0.75,
            )

        def waveform(self, volts, cancelled):
            self.commanded.extend(volts)
            yield from super().waveform(volts, cancelled)

    backend = FakeProductionIO(configured)
    service = DaqMagnetService(configured, backend, reservations=reservations)
    try:
        service.connect().result(2)
        assert service.profile.field.terminal == "DIFF"
        assert sorted(max_resources.opened) == sorted(max_resources.closed)
        assert max_resources.opened.count("Readbacks") == 1
        assert service.profile.demand_from_voltage(0.8, 1) == pytest.approx(0.4)
        sample = service.begin([FieldSegment(0.4, 8)]).result(2)
        assert backend.commanded[-1] == pytest.approx(0.8)
        assert sample.output_voltage == pytest.approx(0.8)
        assert sample.supply_current == pytest.approx(1.6)
        assert sample.supply_voltage == pytest.approx(6.0)
        assert sample.field == pytest.approx(0.4)
        backend.field_offset = 0.1
        unsettled = service.begin([FieldSegment(0.5, 8)], settle_timeout=0.04)
        with pytest.raises(FieldSettleTimeout):
            unsettled.result(2)
        assert unsettled.state is FieldOperationState.UNSETTLED
        assert service.state.output_confirmed
    finally:
        service.shutdown()
    reservations.acquire("other output", [DaqResource.physical("Dev1/ao0")]).release()


def test_resolved_duplicate_input_and_ambiguous_output_are_rejected(ni_profile, max_resources):
    bad = {**ni_profile, "output": {"task": "Supply"}}
    with pytest.raises(ValueError, match="one AO channel"):
        max_resources.resolve(MagnetProfile.from_settings(bad))
    bad = {**ni_profile, "feedback": {"channel": "Dev2/ai2"}}
    with pytest.raises(ValueError, match="input channels must be distinct"):
        max_resources.resolve(MagnetProfile.from_settings(bad))
    assert sorted(max_resources.opened) == sorted(max_resources.closed)


def test_output_scale_inverts_table_and_polynomial_without_clipping():
    table = MagnetScale.from_ni(
        SimpleNamespace(
            name="table",
            pre_scaled_units=SimpleNamespace(name="VOLTS"),
            scaled_units="T",
            scale_type=SimpleNamespace(name="TABLE"),
            table_pre_scaled_vals=(-2, 0, 2),
            table_scaled_vals=(1, 0, -2),
        )
    )
    table.validate_inverse((-1, 1))
    assert table.inverse(-0.5, (-1, 1)) == pytest.approx(0.5)
    with pytest.raises(ValueError, match="outside"):
        table.value(2.1)
    polynomial = MagnetScale("polynomial", "V", "T", (0, 1, 0, 1))
    polynomial.validate_inverse((-2, 2))
    assert polynomial.inverse(2, (-2, 2)) == pytest.approx(1)
    folded = MagnetScale("folded", "V", "T", (0, 0, 1))
    with pytest.raises(ValueError, match="not invertible"):
        folded.validate_inverse((-1, 1))


def test_ni_tasks_keep_raw_volts_and_use_resolved_output_clock(
    ni_profile, max_resources, monkeypatch
):
    profile = max_resources.resolve(MagnetProfile.from_settings(ni_profile))
    inputs = []
    outputs = []
    clocks = []
    started = []
    transfers = []

    class Task:
        def __init__(self):
            self.ai_channels = SimpleNamespace(
                add_ai_voltage_chan=lambda name, **options: inputs.append((name, options))
            )
            self.ao_channels = SimpleNamespace(add_ao_voltage_chan=self.configure_output)
            self.timing = SimpleNamespace(
                cfg_samp_clk_timing=lambda *_, **options: clocks.append(options)
            )
            self.out_stream = SimpleNamespace()
            self.in_stream = SimpleNamespace(avail_samp_per_chan=2)
            self.role = "AI"

        def __enter__(self):
            return self

        def __exit__(self, *_error):
            self.close()

        def configure_output(self, name, **options):
            self.role = "AO"
            outputs.append((name, options))

        def control(self, _action):
            pass

        def close(self):
            pass

        def start(self):
            started.append(self.role)

        def stop(self):
            pass

        def write(self, values, *, auto_start, timeout):
            assert not auto_start and timeout > 0
            transfers.extend(values)

        def read(self, count, *, timeout):
            assert count == 2 and timeout > 0
            return [[0.0, 0.4], [0.0, 0.8], [0.0, 0.4], [0.0, 0.6]]

        def wait_until_done(self, *, timeout):
            assert timeout > 0

    constants = SimpleNamespace(
        TerminalConfiguration=SimpleNamespace(DEFAULT="default", DIFF="differential"),
        AcquisitionType=SimpleNamespace(FINITE="finite"),
        TaskMode=SimpleNamespace(TASK_VERIFY="verify", TASK_COMMIT="commit"),
        RegenerationMode=SimpleNamespace(DONT_ALLOW_REGENERATION="no regeneration"),
    )
    monkeypatch.setitem(sys.modules, "nidaqmx", SimpleNamespace(Task=Task, constants=constants))
    backend = NidaqmxMagnetBackend(profile)
    backend.open()
    try:
        assert not transfers
        volts = np.array([profile.command_voltage(0), profile.command_voltage(0.4)])
        [(index, _timestamp, readback)] = backend.waveform(volts, Event())
    finally:
        backend.close()
    assert index == 0
    assert transfers == pytest.approx([0, 0.8])
    assert readback[1].tolist() == pytest.approx([0.4, 0.8, 0.4, 0.6])
    assert inputs[1] == (
        "Dev2/ai2",
        {
            "min_val": -10.0,
            "max_val": 10.0,
            "terminal_config": "differential",
        },
    )
    assert outputs == [("Dev1/ao0", {"min_val": -4.0, "max_val": 4.0})]
    assert started == ["AI", "AO"]
    assert clocks[1]["source"] == "/Dev1/ao/SampleClock"
