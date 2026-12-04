"""Exercise ITC503 export and Mercury transfer over simulated wire protocols."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
import yaml

from stoner_measurement.instruments.oxford import itc_transfer
from stoner_measurement.instruments.transport import BaseTransport, NullTransport

LOOP = "DEV:MB1.T1:TEMP:LOOP"
HEATER = "DEV:MB0.H1:HTR"
AUX = "DEV:DB4.G1:AUX"
RAM = bytes(range(256)) * 32


class ITC503Transport(NullTransport):
    """Serve selected ASCII and binary ITC503 replies."""

    def __init__(self):
        super().__init__()
        self.x = self.y = 0

    def write(self, data, slow=None):
        super().write(data, slow=slow)
        command = data.decode().rstrip("\r")
        code, arg = command[0], command[1:]
        if command == "Z8":
            assert self._read_terminator is None
            self.queue_response(RAM)
            return len(data)
        if code in ("x", "y"):
            setattr(self, code, int(arg))
        replies = {
            "V": "ITC503 Version 1.11",
            "X": "0A0C0S00H2L1",
            "R": {0: 4.25, 5: 50, 6: 6, 7: 12.3, 8: 0.3, 9: 4, 10: 0.5}.get(int(arg), 0)
            if code == "R"
            else 0,
            "q": {1: (5, 0.3, 4, 0.5), 2: (10, 0.4, 3, 0.2)}.get(self.x, (0, 0, 0, 0))[self.y - 1],
            "r": {(1, 1): 6, (1, 2): 10, (1, 3): 3, (16, 1): 7}.get((self.x, self.y), 0),
            "t": 2.7,
            "d": {1: 4, 2: 64, 3: 50, 4: 5, 5: 30, 6: 2}.get(self.x),
        }
        response = f"{code}{replies.get(code, '')}\r"
        if command == "R12":
            response = "?R12\r"
        self.queue_response(response.encode())
        return len(data)


class MercuryTransport(NullTransport):
    """Serve a paired Mercury loop and record writes with live readback."""

    def __init__(self, reject=None):
        super().__init__()
        self.reject = reject
        self.values = {
            f"{LOOP}:{key}": val
            for key, val in (
                ("HTR", "MB0.H1"),
                ("AUX", "DB4.G1"),
                ("ENAB", "OFF"),
                ("HSET", "0%"),
                ("SWMD", "FIX"),
                ("FAUT", "OFF"),
            )
        }
        self.values[HEATER + ":VLIM"] = "12V"

    def write(self, data, slow=None):
        super().write(data, slow=slow)
        command = data.decode().rstrip("\n")
        if command == "*IDN?":
            reply = "IDN:OXFORD INSTRUMENTS:MERCURY iTC:123:2.6.0"
        elif command == "READ:SYS:CAT":
            reply = "STAT:SYS:CAT:DEV:MB1.T1:TEMP:DEV:MB0.H1:HTR:DEV:DB4.G1:AUX"
        elif command.startswith("READ:"):
            path = command[5:]
            reply = f"STAT:{path}:{self.values.get(path, 'INVALID')}"
        else:
            path, value = command[4:].rsplit(":", 1)
            if path == self.reject:
                reply = f"STAT:SET:{path}:DENIED"
            else:
                self.values[path] = value
                reply = f"STAT:SET:{path}:VALID"
        self.queue_response((reply + "\n").encode())
        return len(data)


@pytest.fixture
def cli():
    """Load the script as invoked by the user."""
    path = Path(__file__).resolve().parents[4] / "scripts" / "transfer_itc503_to_mercury.py"
    spec = spec_from_file_location("transfer_itc503_to_mercury", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def source_snapshot(cli, tmp_path, monkeypatch):
    """Export a snapshot with one unavailable register and the optional RAM dump."""
    source = ITC503Transport()
    monkeypatch.setattr(itc_transfer, "SerialTransport", ITC503Transport)
    monkeypatch.setattr(BaseTransport, "from_uri", lambda _: source)
    path = tmp_path / "itc503.yaml"
    assert (
        cli.main(
            [
                "export",
                "--source",
                "serial://COM3",
                "--snapshot",
                str(path),
                "--ram-dump",
                "--heater-limit-v",
                "12",
            ]
        )
        == 0
    )
    return path, source


def test_export_retains_advanced_sections_and_converts_front_panel_rows(source_snapshot):
    path, transport = source_snapshot
    backup = yaml.safe_load(path.read_text(encoding="utf-8"))
    source = backup["itc503"]
    assert source["status"]["C"] == 0
    assert source["status"]["H"] == 2
    assert source["ram_dump_z8"] == RAM
    assert source["registers"]["sensor_b_frequency_div_4"] is None
    assert "R12" in source["read_errors"]
    assert len(source["auto_pid_table"]) == 32
    assert len(source["sweep_table"]) == 16
    assert [source["custom_target_heater_table"][i]["native_value"] for i in (0, 63)] == [2.7, 2.7]
    assert source["gas_configuration"]["valve_gearing"] == 4
    tables = backup["mercury_front_panel"]
    assert tables["auto_pid_rows"]["rows"][1]["from_k"] == 5.001
    assert tables["sweep_rows"]["itc503_final_setpoint_k"] == 7
    assert tables["sweep_rows"]["rows"] == [
        {"itc503_step": 1, "final_k": 6, "ramp_min": 10, "hold_min": 3}
    ]
    assert transport.write_log[-5:] == [b"y0\r", b"X\r", b"U9999\r", b"Z8\r", b"U0\r"]
    assert b"C3\r" not in transport.write_log
    assert transport._read_terminator == b"\r"


def _transfer_args(path):
    return [
        "transfer",
        "--snapshot",
        str(path),
        "--mercury",
        "tcp://controller:7020",
        "--sensor",
        "MB1.T1",
        "--pid-file",
        "migrated.pid",
        "--sweep-file",
        "migrated.txt",
        "--same-valve",
        "--heater-target-file",
        "cryostat.htt",
        "--gas-scaling-percent",
        "50",
    ]


def test_preview_and_apply_verify_native_writes(cli, source_snapshot, monkeypatch):
    path, _ = source_snapshot
    mercury = MercuryTransport()
    monkeypatch.setattr(BaseTransport, "from_uri", lambda _: mercury)
    args = _transfer_args(path)
    assert cli.main(args) == 0
    report_path = path.with_name("itc503-mercury.yaml")
    preview = yaml.safe_load(report_path.read_text(encoding="utf-8"))
    assert not any(command.startswith(b"SET:") for command in mercury.write_log)
    assert all(entry["status"] == "planned" for entry in preview["settings"])
    assert cli.main([*args, "--apply", "--restore-operation"]) == 0
    report = yaml.safe_load(report_path.read_text(encoding="utf-8"))
    assert all(entry["status"] == "verified" for entry in report["settings"])
    assert mercury.values[LOOP + ":TSET"] == "4.25"
    assert mercury.values[LOOP + ":PIDT"] == "ON"
    assert mercury.values[LOOP + ":SWFL"] == "migrated.txt"
    assert mercury.values[LOOP + ":SWMD"] == "FIX"
    assert mercury.values[LOOP + ":HSET"] == "25.0"
    assert mercury.values[LOOP + ":FSET"] == "12.3"
    assert mercury.values[AUX + ":GEAR"] == "4"
    assert mercury.values[AUX + ":GFSF"] == "50.0"
    assert AUX + ":TVES" not in mercury.values


def test_rejected_write_leaves_attempt_and_does_not_activate(cli, source_snapshot, monkeypatch):
    path, _ = source_snapshot
    mercury = MercuryTransport(reject=LOOP + ":I")
    monkeypatch.setattr(BaseTransport, "from_uri", lambda _: mercury)
    assert cli.main([*_transfer_args(path), "--apply", "--restore-operation"]) == 1
    report = yaml.safe_load(path.with_name("itc503-mercury.yaml").read_text(encoding="utf-8"))
    entries = {
        entry["path"]: entry["status"]
        for entry in report["settings"]
        if not entry["path"].endswith("PIDT")
    }
    assert entries[LOOP + ":P"] == "verified"
    assert entries[LOOP + ":I"] == "attempted"
    assert entries[LOOP + ":HSET"] == "planned"
    assert "DENIED" in report["error"]
    assert mercury.values[LOOP + ":HSET"] == "0%"
    assert mercury.values[LOOP + ":ENAB"] == "OFF"


def test_active_destination_receives_no_writes(cli, source_snapshot, monkeypatch):
    path, _ = source_snapshot
    mercury = MercuryTransport()
    mercury.values[LOOP + ":ENAB"] = "ON"
    monkeypatch.setattr(BaseTransport, "from_uri", lambda _: mercury)
    assert cli.main([*_transfer_args(path), "--apply"]) == 1
    assert not any(command.startswith(b"SET:") for command in mercury.write_log)


def test_boolean_status_is_rejected_before_connecting(cli, source_snapshot, monkeypatch, capsys):
    path, _ = source_snapshot
    snapshot = yaml.safe_load(path.read_text(encoding="utf-8"))
    snapshot["itc503"]["status"]["A"] = True
    path.write_text(yaml.safe_dump(snapshot), encoding="utf-8")
    monkeypatch.setattr(BaseTransport, "from_uri", lambda _: pytest.fail("Unexpected Mercury connection"))

    assert cli.main([*_transfer_args(path), "--apply", "--restore-operation"]) == 1
    assert "Invalid ITC503 status fields" in capsys.readouterr().err


def test_automatic_modes_are_restored_only_after_verified_setup(cli, source_snapshot, monkeypatch):
    path, _ = source_snapshot
    snapshot = yaml.safe_load(path.read_text(encoding="utf-8"))
    for field in ("status", "status_after"):
        snapshot["itc503"][field]["A"] = 3
    path.write_text(yaml.safe_dump(snapshot), encoding="utf-8")
    mercury = MercuryTransport()
    monkeypatch.setattr(BaseTransport, "from_uri", lambda _: mercury)
    assert cli.main([*_transfer_args(path), "--apply"]) == 0
    assert mercury.values[LOOP + ":ENAB"] == "OFF"
    assert mercury.values[LOOP + ":FAUT"] == "OFF"
    assert cli.main([*_transfer_args(path), "--apply", "--restore-operation"]) == 0
    assert mercury.write_log[-4:] == [
        b"SET:DEV:MB1.T1:TEMP:LOOP:ENAB:ON\n",
        b"READ:DEV:MB1.T1:TEMP:LOOP:ENAB\n",
        b"SET:DEV:MB1.T1:TEMP:LOOP:FAUT:ON\n",
        b"READ:DEV:MB1.T1:TEMP:LOOP:FAUT\n",
    ]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "--pdb"]))
