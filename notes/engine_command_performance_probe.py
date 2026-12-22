"""Command/engine scheduling probes with simulated hardware, never a live controller.

Run in the project Conda environment with offscreen Qt and Windows fonts.
"""

import json
import statistics
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from qtpy.QtCore import QObject, Signal, qInstallMessageHandler
from qtpy.QtWidgets import QApplication

from stoner_measurement.core.controller_polling import ControllerTimer, ControllerUpdates
from stoner_measurement.core.sequence_engine import SequenceEngine
from stoner_measurement.plugins.command import SetFieldCommand, SetTemperatureCommand
from stoner_measurement_motor.controller import MotorControllerEngine
from stoner_measurement_motor.plugins.scan import MotorControllerScanPlugin
from stoner_measurement_motor.plugins.set_position import SetPositionCommand
from stoner_measurement_pressure.controller import PressureControllerEngine
from stoner_measurement_xray.controller import XrayControllerEngine, XrayMotionMode
from stoner_measurement_xray.instruments import SimulatedXrayDiffractometer
from stoner_measurement_xray.plugins.set_angle import SetDiffractometerCommand


class SimulatedController:
    """Represent target arrival separately from synchronous snapshot cost."""

    connected_driver = object()

    def __init__(self, arrival_s, read_s, *, temperature=False):
        self.arrival_s = arrival_s
        self.read_s = read_s
        self.started = None
        self.reads = 0
        self.temperature = temperature

    def set_setpoint(self, _loop, _value):
        self.started = time.perf_counter()

    def ramp_to_field(self, _value):
        self.started = time.perf_counter()

    def move_to_angle(self, _value, *, direction):
        self.started = time.perf_counter()

    def read_controller_state(self):
        self.reads += 1
        time.sleep(self.read_s)
        return self.get_engine_state()

    def get_engine_state(self):
        reached = self.started is not None and time.perf_counter() - self.started >= self.arrival_s
        reading = SimpleNamespace(
            field=1.0,
            current=1.0,
            voltage=1.0,
            quench_detected=False,
            angle=1.0,
            angular_rate=0.0,
            value=1.0,
        )
        return SimpleNamespace(
            reading=reading,
            target_field=1.0,
            target_angle=1.0,
            at_target=reached,
            readings={"A": reading},
            setpoints={1: 1.0},
            heater_outputs={1: 0.0},
            input_channels={1: "A"},
            at_setpoint={1: reached},
            stable={1: reached} if self.temperature else reached,
        )


class ProbePublisher(QObject):
    state_updated = Signal(object)


def probe(command_type, sequence, *, wait, arrival_s, read_s, notify=False):
    elapsed, reads = [], []
    for index in range(3):
        fake = SimulatedController(
            arrival_s, read_s, temperature=command_type is SetTemperatureCommand
        )
        command = command_type()
        command._ensure_engine = lambda: fake
        command.wait_expr = str(wait)
        command.setpoint_expr = "1.0"
        name = f"probe_{command_type.__name__}_{index}"
        sequence.add_plugin(name, command)
        worker = None
        if notify:
            publisher = ProbePublisher()
            fake._state_updates = ControllerUpdates(publisher)

            def publish(controller=fake, bus=publisher):
                while controller.started is None:
                    time.sleep(0.001)
                time.sleep(arrival_s)
                bus.state_updated.emit(controller.read_controller_state())

            worker = threading.Thread(target=publish)
            worker.start()
        start = time.perf_counter()
        command.execute()
        elapsed.append((time.perf_counter() - start) * 1000)
        if worker is not None:
            worker.join()
        reads.append(fake.reads)
        sequence.remove_plugin(name)
    return {"median_ms": statistics.median(elapsed), "snapshot_reads_per_execution": reads}


class ConnectionStub:
    """Exercise only engine connection bookkeeping, without a transport."""

    is_connected = True

    def confirm_identity(self):
        pass

    def return_to_local(self):
        pass

    def disconnect(self):
        self.is_connected = False


def flow_snapshot_probe():
    engine = PressureControllerEngine()
    engine.set_polling_rate(0)
    engine._driver = SimpleNamespace(
        read_all_pressures=lambda: time.sleep(0.05) or {},
        get_capabilities=lambda: SimpleNamespace(interlocks=False),
    )
    engine._mfc_driver = SimpleNamespace(
        get_capabilities=lambda: SimpleNamespace(channel_count=1),
        read_actual_value=lambda **kwargs: time.sleep(0.01) or 2.5,
        read_setpoint=lambda **kwargs: 2.5,
        read_unit=lambda **kwargs: "sccm",
    )
    result = {}
    try:
        for name, read in (
            ("full_pressure_snapshot_ms", engine.read_controller_state),
            ("flow_only_snapshot_ms", engine.read_flow_state),
        ):
            times = []
            for _ in range(3):
                start = time.perf_counter()
                assert read().flow_actual == {1: 2.5}
                times.append((time.perf_counter() - start) * 1000)
            result[name] = statistics.median(times)
    finally:
        engine._driver = engine._mfc_driver = None
        engine.shutdown()
    return result


def xray_move_probe(sequence):
    controller = XrayControllerEngine()
    driver = SimulatedXrayDiffractometer()
    controller.connect_instrument(driver)
    controller.set_polling_rate(0)
    original = driver.move_theta

    def move(*args, **kwargs):
        time.sleep(0.1)
        return original(*args, **kwargs)

    driver.move_theta = move
    result = {}
    try:
        for wait in (False, True):
            command = SetDiffractometerCommand()
            command.axes = XrayMotionMode.THETA
            command.wait_expr = str(wait)
            command._ensure_engine = lambda: controller
            sequence.add_plugin("xray_probe", command)
            start = time.perf_counter()
            command.execute()
            elapsed = (time.perf_counter() - start) * 1000
            result[f"wait_{wait}_command_ms"] = elapsed
            result[f"wait_{wait}_at_target_output"] = command.output_value("At Target")
            assert command.operation.done.wait(2)
            assert command.operation.result().at_target
            sequence.remove_plugin("xray_probe")
    finally:
        controller.shutdown()
    return result


def scan_fallback_probe():
    class Controller(SimulatedController):
        def __init__(self):
            super().__init__(0.05, 0.01)
            self.publisher = ProbePublisher()
            self._state_updates = ControllerUpdates(self.publisher)
            self.cached = super().get_engine_state()
            self.read_at = None

        def get_engine_state(self):
            return self.cached

        @property
        def state_cache_age_seconds(self):
            return float("inf") if self.read_at is None else time.perf_counter() - self.read_at

        def read_controller_state(self):
            self.reads += 1
            time.sleep(self.read_s)
            self.cached = super().get_engine_state()
            self.read_at = time.perf_counter()
            self.publisher.state_updated.emit(self.cached)
            return self.cached

    controller = Controller()
    plugin = MotorControllerScanPlugin()
    plugin._engine = lambda: controller
    plugin.set_state = lambda value: controller.move_to_angle(value, direction=None)
    start = time.perf_counter()
    plugin.ramp_to(1)
    return {
        "50ms_target_without_automatic_poll_ms": (time.perf_counter() - start) * 1000,
        "snapshot_reads": controller.reads,
    }


def gui_poll_probe():
    engine = MotorControllerEngine()
    engine.set_polling_rate(0)
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def read():
        calls.append(True)
        entered.set()
        release.wait(2)

    engine.read_controller_state = read
    timer = ControllerTimer()
    ticks = []
    timer.timeout.connect(lambda: ticks.append(True))
    try:
        start = time.perf_counter()
        engine._poll()
        schedule_ms = (time.perf_counter() - start) * 1000
        assert entered.wait(1)
        for _ in range(20):
            engine._poll()
        timer.start(10)
        deadline = time.perf_counter() + 0.05
        while time.perf_counter() < deadline:
            QApplication.processEvents()
            time.sleep(0.001)
        return {
            "schedule_ms": schedule_ms,
            "hardware_reads_for_21_requests": len(calls),
            "gui_heartbeat_callbacks_while_read_blocked": len(ticks),
        }
    finally:
        timer.stop()
        release.set()
        engine.shutdown()


def timer_affinity_probe():
    engine = MotorControllerEngine()
    engine.set_polling_rate(10)
    engine.read_controller_state = lambda: None
    messages = []
    ticks = []
    engine._timer.timeout.connect(lambda: ticks.append(True))
    old_handler = qInstallMessageHandler(lambda _kind, _context, message: messages.append(message))
    try:
        worker = threading.Thread(target=engine.connect_instrument, args=(ConnectionStub(),))
        worker.start()
        worker.join(timeout=2)
        assert not worker.is_alive()
        deadline = time.perf_counter() + 0.35
        while time.perf_counter() < deadline:
            QApplication.processEvents()
            time.sleep(0.001)
        worker_ticks = len(ticks)
        worker_active = engine._timer.isActive()
        engine._timer.stop()
        ticks.clear()
        engine._timer.start()
        deadline = time.perf_counter() + 0.35
        while time.perf_counter() < deadline:
            QApplication.processEvents()
            time.sleep(0.001)
        return {
            "timer_active_after_worker_connect": worker_active,
            "configured_poll_rate_hz": engine.polling_rate_hz,
            "qt_messages": messages,
            "worker_started_timer_callbacks_in_350ms": worker_ticks,
            "gui_started_timer_callbacks_in_350ms": len(ticks),
        }
    finally:
        qInstallMessageHandler(old_handler)
        engine.shutdown()


def tracing_probe(sequence):
    def state_bookkeeping():
        value = 0
        for index in range(10000):
            value += index
        return value

    result = {}
    original = sys.gettrace()
    try:
        for enabled in (False, True):
            times = []
            for _ in range(5):
                sys.settrace(sequence._thread._make_tracer("") if enabled else None)
                start = time.perf_counter()
                assert state_bookkeeping() == 49995000
                times.append((time.perf_counter() - start) * 1000)
                sys.settrace(original)
            result["traced_ms" if enabled else "untraced_ms"] = statistics.median(times)
    finally:
        sys.settrace(original)
    return result


if __name__ == "__main__":
    app = QApplication.instance() or QApplication([])
    sequence = SequenceEngine()
    results = {
        "scope": "Actual commands with simulated target/read timing, synthetic tracer CPU, and transport-free timer bookkeeping; no hardware.",
        "qt_binding": __import__("qtpy").API_NAME,
    }
    try:
        results["gui_engine_worker_connect"] = timer_affinity_probe()
        results["synthetic_python_bookkeeping"] = tracing_probe(sequence)
        results["slow_gauge_independent_flow"] = flow_snapshot_probe()
        results["100ms_xray_move"] = xray_move_probe(sequence)
        results["scan_fallback"] = scan_fallback_probe()
        results["gui_poll_scheduling"] = gui_poll_probe()
        for command_type in (SetFieldCommand, SetTemperatureCommand, SetPositionCommand):
            results[command_type.__name__] = {
                "already_reached_no_read_delay": probe(
                    command_type, sequence, wait=True, arrival_s=0, read_s=0
                ),
                "wait_false_10ms_snapshot": probe(
                    command_type, sequence, wait=False, arrival_s=0.05, read_s=0.01
                ),
                "50ms_target_10ms_snapshot": probe(
                    command_type, sequence, wait=True, arrival_s=0.05, read_s=0.01
                ),
                "50ms_target_notified_10ms_snapshot": probe(
                    command_type, sequence, wait=True, arrival_s=0.05, read_s=0.01, notify=True
                ),
            }
    finally:
        sequence.shutdown()
    output = Path("notes/2026-10-10-engine-command-performance-probe.json")
    output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))
