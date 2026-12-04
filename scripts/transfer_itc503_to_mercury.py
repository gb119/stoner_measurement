"""Export an Oxford ITC503 snapshot and migrate settings to a Mercury iTC.

Run from the checkout in the stoner_measurement environment. This command-line
utility uses the instrument drivers directly and does not launch the GUI.
See notes/itc503-to-mercury-transfer.md for examples and the mapping.
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from stoner_measurement.instruments.oxford.itc_transfer import (
    TRANSFER_ERRORS,
    ITC503SnapshotReader,
    MercurySetting,
    MercuryTransferController,
)
from stoner_measurement.instruments.transport import BaseTransport

SCHEMA = "oxford-itc503-migration/v1"
GAS_SETTINGS = {
    "valve_gearing": ("GEAR", 7, ""),
    "temperature_error_sensitivity": ("TES", 20, ""),
    "heater_voltage_error_sensitivity": ("TVES", 20, ""),
    "minimum_valve_percent": ("GMIN", 20, "%"),
}


def _save_yaml(path: Path, document: dict) -> None:
    """Replace the output atomically after creating a complete YAML file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as temporary:
        pending = Path(temporary.name)
    try:
        pending.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def _kelvin(value, unit):
    """Convert native source temperatures while keeping the snapshot raw."""
    if value is None:
        return None
    return round(value + 273.15, 3) if unit == "C" else value


def _front_panel(source, unit):
    """Produce Mercury entry rows from complete, active source rows."""
    tasks = {}
    rows = []
    previous = None
    pid_table = source["auto_pid_table"] or []
    pid_complete = len(pid_table) == 32
    for row in pid_table:
        upper = row["upper_temperature"]
        if upper == 0:
            pid_complete = True
            break
        lower = 0 if previous is None else round(previous + 0.001, 3)
        upper_k = _kelvin(upper, unit)
        if (
            upper_k is None
            or upper_k <= lower
            or any(row[key] is None for key in ("p", "i_min", "d_min"))
        ):
            pid_complete = False
            break
        rows.append(
            {
                "from_k": lower,
                "to_k": upper_k,
                "p_k": row["p"],
                "i_min": row["i_min"],
                "d_min": row["d_min"],
            }
        )
        previous = upper_k
    if rows or pid_table and not pid_complete:
        tasks["auto_pid_rows"] = {
            "path": "Home > Control > select sensor > PID Auto > PID Table > Save",
            "rows": rows,
            "source_rows_complete": pid_complete,
            "note": "Check coverage above the last breakpoint, where the ITC503 continues using its last row.",
        }
    sweep = source["sweep_table"] or []
    sweep_complete = len(sweep) == 16 and all(
        all(row[key] is not None for key in ("target_temperature", "ramp_min", "hold_min"))
        for row in sweep
    )
    active = [
        {
            "itc503_step": row["row"],
            "final_k": _kelvin(row["target_temperature"], unit),
            "ramp_min": row["ramp_min"],
            "hold_min": row["hold_min"],
        }
        for row in sweep
        if all(row[key] is not None for key in ("target_temperature", "ramp_min", "hold_min"))
        and (row["ramp_min"] or row["hold_min"])
    ]
    if active or sweep and not sweep_complete:
        tasks["sweep_rows"] = {
            "path": "Home > Control > select sensor > Sweep > Save",
            "rows": active,
            "source_rows_complete": sweep_complete,
            "itc503_final_setpoint_k": _kelvin(sweep[15]["target_temperature"], unit)
            if len(sweep) == 16
            else None,
            "note": "Check the final setpoint. ITC503 can finish at step 16 even if its timed steps end earlier.",
        }
    return tasks


def _show_front_panel(tasks):
    """Highlight manual table entry and its location in the snapshot."""
    for name, task in tasks.items():
        status = "" if task["source_rows_complete"] else ", incomplete source read"
        print(f"FRONT PANEL  {name} ({len(task['rows'])} rows{status})  {task['path']}")


def _export(args):
    """Capture the ITC503 before any Mercury commands are possible."""
    with ITC503SnapshotReader(BaseTransport.from_uri(args.source)) as source:
        data = source.snapshot(include_ram=args.ram_dump)
    if args.heater_limit_v is not None:
        data["heater_limit_v_from_panel"] = args.heater_limit_v
    front_panel = _front_panel(data, args.temperature_unit)
    snapshot = {
        "schema": SCHEMA,
        "exported_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "source_address": args.source,
        "control_temperature_unit": args.temperature_unit,
        "itc503": data,
        "mercury_front_panel": front_panel,
    }
    _save_yaml(args.snapshot, snapshot)
    print(f"Saved ITC503 snapshot to {args.snapshot}")
    _show_front_panel(front_panel)
    if errors := data["read_errors"]:
        print(
            f"{len(errors)} source reads failed. See itc503.read_errors in the YAML.",
            file=sys.stderr,
        )
    return int(args.ram_dump and data["ram_dump_z8"] is None)


def _load_snapshot(path):
    """Load a versioned source snapshot without trusting stored destination commands."""
    snapshot = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(snapshot, dict) or snapshot.get("schema") != SCHEMA:
        raise ValueError(f"{path} is not an {SCHEMA} snapshot.")
    try:
        source = snapshot["itc503"]
        status = source["status"]
        if status is None:
            raise ValueError(
                "The source status could not be read. Export again before transferring."
            )
        if "ITC503" not in source["identity"].upper() or snapshot[
            "control_temperature_unit"
        ] not in ("K", "C"):
            raise ValueError("Invalid ITC503 identity or temperature unit.")
        if any(
            not isinstance(status[key], int)
            or isinstance(status[key], bool)
            or not low <= status[key] <= high
            for key, low, high in (("A", 0, 7), ("H", 1, 3), ("L", 0, 1), ("S", 0, 32))
        ):
            raise ValueError("Invalid ITC503 status fields.")
        for key in ("registers", "gas_configuration"):
            if not isinstance(source[key], dict):
                raise ValueError(f"Invalid ITC503 {key} mapping.")
        tasks = snapshot.get("mercury_front_panel", {})
        if not isinstance(tasks, dict) or any(
            not isinstance(task, dict)
            or not isinstance(task.get("rows"), list)
            or not isinstance(task.get("path"), str)
            or not isinstance(task.get("source_rows_complete"), bool)
            for task in tasks.values()
        ):
            raise ValueError("Malformed Mercury front-panel entries in the source YAML.")
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"Malformed ITC503 snapshot: {error}") from error
    return snapshot


def _in_range(value, low, high):
    """Accept only finite numeric settings within the documented range."""
    return type(value) in (float, int) and math.isfinite(value) and low <= value <= high


def _configuration(source, unit, args, target, paths, notes):
    """Build the Mercury configuration before any settings are written."""
    loop, heater, auxiliary = (paths[key] for key in ("loop", "heater", "auxiliary"))
    registers, status, gas = (source[key] for key in ("registers", "status", "gas_configuration"))
    settings = []
    pid = [registers.get(key) for key in ("p_temperature_band", "i_min", "d_min")]
    manual_pid = all(_in_range(value, 0, math.inf) for value in pid)
    if manual_pid:
        settings.append(MercurySetting(loop + ":PIDT", "OFF"))
        settings.extend(
            MercurySetting(loop + ":" + term, value, unit)
            for term, value, unit in zip(("P", "I", "D"), pid, ("K", "min", "min"), strict=True)
        )
    else:
        notes.append("Current PID terms were incomplete or invalid.")

    raw_setpoint = registers.get("setpoint")
    setpoint = _kelvin(raw_setpoint, unit) if _in_range(raw_setpoint, -273.15, math.inf) else None
    have_setpoint = not status["S"] and _in_range(setpoint, 0, 2000)
    if have_setpoint:
        settings.append(MercurySetting(loop + ":TSET", setpoint, "K"))
    else:
        notes.append(
            "Fixed setpoint omitted because the source sweep was active or the setpoint was unavailable."
        )

    heater_limit = source.get("heater_limit_v_from_panel")
    # The source R6 register measures voltage at the current output, not the configured limit.
    if _in_range(heater_limit, 0.001, 40):
        current_limit = target.read_setting(heater + ":VLIM", "V")
        if heater_limit <= current_limit:
            settings.insert(0, MercurySetting(heater + ":VLIM", heater_limit, "V"))
        else:
            notes.append(
                "Source heater limit exceeds the configured Mercury limit. Review Heater > Lim (V)."
            )
            heater_limit = None
    else:
        heater_limit = None
        notes.append(
            "Enter a verified fixed source limit at export to migrate it with VLIM. Dynamic limiting is source-specific."
        )

    for filename, command in ((args.pid_file, "PIDF"), (args.sweep_file, "SWFL")):
        if filename:
            settings.append(MercurySetting(loop + ":" + command, filename))
    restore_pid_table = bool(status["L"] and args.pid_file)
    if restore_pid_table:
        settings.append(MercurySetting(loop + ":PIDT", "ON"))
    elif status["L"]:
        notes.append(
            "Auto-PID requires the migrated PID file. Save it on the Mercury and pass --pid-file."
        )

    gas_ready = _gas_settings(args, auxiliary, loop, gas, settings, notes)
    if args.restore_operation:
        automatic_ready = have_setpoint and (restore_pid_table or (manual_pid and not status["L"]))
        settings.extend(
            _heater_operation_settings(
                loop,
                automatic=bool(status["A"] & 1),
                automatic_ready=automatic_ready,
                heater_limit=heater_limit,
                demand=registers.get("heater_percent_of_voltage_limit"),
                notes=notes,
            )
        )
        if gas_ready and not status["A"] & 4:
            if status["A"] & 2 and have_setpoint and args.heater_target_file:
                settings.append(MercurySetting(loop + ":FAUT", target.flow_mode(True)))
            elif status["A"] & 2:
                notes.append(
                    "Automatic gas needs a fixed setpoint and a verified Mercury heater-target file."
                )
            elif _in_range(registers.get("gas_output"), 0, 99.9):
                settings.append(MercurySetting(loop + ":FSET", registers["gas_output"], "%"))
        elif status["A"] & 4:
            notes.append("ITC503 gas calibration was active. Gas operation was omitted.")
    else:
        notes.append("Use --restore-operation to copy live heater and gas modes or manual demand.")
    return settings


def _heater_operation_settings(loop, *, automatic, automatic_ready, heater_limit, demand, notes):
    """Plan heater activation or a verified manual heater demand."""
    if automatic:
        if automatic_ready:
            return [MercurySetting(loop + ":ENAB", "ON")]
        notes.append("Heater activation requires a fixed source setpoint and its PID configuration.")
    elif heater_limit is not None and _in_range(demand, 0, 99.9):
        # A resistive load's power fraction is the square of its voltage fraction.
        return [MercurySetting(loop + ":HSET", round(demand**2 / 100, 3), "%")]
    elif demand != 0:
        notes.append("Manual heater output requires a verified, matching fixed heater voltage limit.")
    return []


def _gas_settings(args, auxiliary, loop, gas, settings, notes):
    """Map compatible gas parameters only for a confirmed shared valve."""
    if not auxiliary:
        notes.append("The selected Mercury sensor has no paired auxiliary board.")
        return False
    if not args.same_valve:
        notes.append("Pass --same-valve to migrate gas settings for the matching needle valve.")
        return False
    feature_bits = gas.get("target_table_and_features")
    if (
        not _in_range(feature_bits, 0, 255)
        or feature_bits != int(feature_bits)
        or not int(feature_bits) & 192
    ):
        notes.append(
            "ITC503 gas configuration did not identify a needle-valve mode. Gas settings were omitted."
        )
        return False
    for key, (command, maximum, unit) in GAS_SETTINGS.items():
        value = gas.get(key)
        if _in_range(value, 0, maximum) and (command != "GEAR" or value == int(value)):
            if command == "GEAR":
                value = int(value)
            settings.append(MercurySetting(auxiliary + ":" + command, value, unit))
        elif value is not None:
            notes.append(f"{key}={value} is outside the documented Mercury range 0–{maximum}.")
    if args.gas_scaling_percent is not None:
        settings.append(MercurySetting(auxiliary + ":GFSF", args.gas_scaling_percent, "%"))
    elif gas.get("gas_flow_scaling") is not None:
        notes.append(
            f"ITC503 gas scaling is {gas['gas_flow_scaling']} in native units. "
            "Supply a verified Mercury percentage with --gas-scaling-percent."
        )
    if args.heater_target_file:
        settings.append(MercurySetting(loop + ":THTF", args.heater_target_file))
    else:
        notes.append(
            "Choose a compatible Mercury heater-target file in Gas Cfg > HTT or use --heater-target-file."
        )
    return True


def _check_target(target, paths):
    """Require an idle heater and manual flow before writing the selected loop."""
    loop = paths["loop"]
    if (
        target.read_setting(loop + ":ENAB") != "OFF"
        or target.read_setting(loop + ":HSET", "%") != 0
    ):
        raise ValueError(
            "Set the selected Mercury heater to Manual at 0% before applying settings."
        )
    if target.read_setting(loop + ":SWMD") != "FIX":
        raise ValueError("Select Fixed setpoint mode on the Mercury before applying settings.")
    if paths["auxiliary"] and target.read_setting(loop + ":FAUT") not in (
        "OFF",
        "Manual",
        "MANUAL",
    ):
        raise ValueError(
            "Set the selected Mercury flow control to Manual before applying settings."
        )


def _transfer(args):
    """Discover, plan and optionally apply the selected sensor-loop migration."""
    snapshot = _load_snapshot(args.snapshot)
    source = snapshot["itc503"]
    report_path = args.report or args.snapshot.with_name(args.snapshot.stem + "-mercury.yaml")
    if report_path.resolve() == args.snapshot.resolve():
        raise ValueError("The report must have a different path from the source snapshot.")
    report = {
        "source_snapshot": str(args.snapshot),
        "mercury_address": args.mercury,
        "apply_requested": args.apply,
        "mercury_front_panel": snapshot.get("mercury_front_panel", {}),
        "source_read_errors": source.get("read_errors", {}),
        "notes": [],
        "settings": [],
    }
    try:
        with MercuryTransferController(BaseTransport.from_uri(args.mercury)) as target:
            report["mercury_identity"] = target.identify()
            report["available_loops"] = target.available_loops()
            print(f"Mercury sensor UIDs and paired boards: {report['available_loops']}")
            if not args.sensor:
                return 0
            paths = target.transfer_paths(args.sensor)
            report["selected_sensor"] = args.sensor
            settings = _configuration(
                source, snapshot["control_temperature_unit"], args, target, paths, report["notes"]
            )
            report["settings"] = [{**asdict(setting), "status": "planned"} for setting in settings]
            if args.apply:
                final = source.get("status_after")
                if final is None or any(
                    source["status"][key] != final.get(key) for key in ("A", "H", "L", "S")
                ):
                    raise ValueError(
                        "ITC503 operating status changed or the final status read failed. Export again."
                    )
                _check_target(target, paths)
                _save_yaml(report_path, report)
                for setting, entry in zip(settings, report["settings"], strict=True):
                    entry["status"] = "attempted"
                    _save_yaml(report_path, report)
                    entry["readback"] = target.apply_setting(setting)
                    entry["status"] = "verified"
                print(f"Verified {len(settings)} settings on {args.sensor}.")
            else:
                print(f"Planned {len(settings)} settings for {args.sensor}.")
            return 0
    except TRANSFER_ERRORS as error:
        report["error"] = str(error)
        raise
    finally:
        _save_yaml(report_path, report)
        _show_front_panel(report["mercury_front_panel"])
        print(f"Saved Mercury report to {report_path}")


def _filename(value):
    """Accept a single Mercury filename argument without command separators."""
    if (
        not value
        or len(value) > 240
        or not value.isascii()
        or not value.isprintable()
        or ":" in value
    ):
        raise argparse.ArgumentTypeError("Supply a Mercury filename of up to 240 ASCII characters.")
    return value


def _parser():
    """Build the export and transfer command lines."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="Read the ITC503 and save a YAML snapshot.")
    export.add_argument(
        "--source", required=True, help="e.g. GPIB0::24::INSTR or serial://COM3?stop_bits=2"
    )
    export.add_argument("--snapshot", required=True, type=Path)
    export.add_argument(
        "--temperature-unit", choices=("K", "C"), default="K", help="ITC503 control sensor units"
    )
    export.add_argument(
        "--heater-limit-v", type=float, help="Fixed voltage limit read on the ITC503 front panel"
    )
    export.add_argument(
        "--ram-dump", action="store_true", help="Include the serial-only 8 KiB Z8 RAM backup"
    )

    transfer = commands.add_parser(
        "transfer", help="Preview or apply a snapshot on the Mercury using native SCPI."
    )
    transfer.add_argument("--snapshot", required=True, type=Path)
    transfer.add_argument(
        "--mercury", required=True, help="Mercury transport address, e.g. tcp://HOST:7020"
    )
    transfer.add_argument(
        "--sensor", help="Mercury temperature board UID. Omit to list the existing heater pairs."
    )
    transfer.add_argument(
        "--report", type=Path, help="Defaults to the snapshot name with -mercury.yaml appended"
    )
    transfer.add_argument(
        "--apply", action="store_true", help="Send the planned writes and verify their readback"
    )
    transfer.add_argument(
        "--restore-operation",
        action="store_true",
        help="Copy live control or manual demand after staging. Use with the original load.",
    )
    transfer.add_argument(
        "--same-valve", action="store_true", help="Transfer gas settings for the same needle valve"
    )
    transfer.add_argument(
        "--gas-scaling-percent", type=float, help="Verified Mercury GFSF percentage (0–99)"
    )
    transfer.add_argument(
        "--pid-file", type=_filename, help="Name of the migrated PID file already on the Mercury"
    )
    transfer.add_argument(
        "--sweep-file",
        type=_filename,
        help="Name of the migrated sweep file already on the Mercury",
    )
    transfer.add_argument(
        "--heater-target-file", type=_filename, help="Name of a compatible HTT file on the Mercury"
    )
    return parser


def main(argv=None):
    """Run a CLI operation and return its exit status."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "transfer" and args.apply and not args.sensor:
        parser.error("--apply requires an explicit --sensor UID")
    if (
        args.command == "transfer"
        and args.gas_scaling_percent is not None
        and (not args.same_valve or not _in_range(args.gas_scaling_percent, 0, 99))
    ):
        parser.error("--gas-scaling-percent requires --same-valve and a value from 0 to 99")
    if (
        args.command == "export"
        and args.heater_limit_v is not None
        and not _in_range(args.heater_limit_v, 0, math.inf)
    ):
        parser.error("--heater-limit-v must be a finite, non-negative voltage")
    try:
        return _export(args) if args.command == "export" else _transfer(args)
    except (*TRANSFER_ERRORS, ImportError, yaml.YAMLError) as error:
        print(f"Transfer error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
