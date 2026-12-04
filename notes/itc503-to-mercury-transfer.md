# Transfer an ITC503 configuration to a Mercury iTC

Run the following from the checkout using the `stoner_measurement` Conda environment. The script
uses the instrument drivers directly. The ITC503 and Mercury can be connected at different times.

## Export and apply

1. Export the ITC503 settings. Substitute the VISA address for your controller.

   ```powershell
   $script = '.\scripts\transfer_itc503_to_mercury.py'
   $snapshot = '.\itc503.yaml'
   & $env:CONDA_EXE run -n stoner_measurement python $script export `
       --source 'GPIB0::24::INSTR' --snapshot $snapshot
   ```

   For a direct RS-232 connection use a source such as `serial://COM3?stop_bits=2` (9600 baud,
   8 data bits and no parity). Add `--ram-dump` on that connection to archive the `Z8` wire
   reply as a YAML binary field. A direct GPIB session can export all the documented structured
   queries. Use an exclusive connection while the table pointers are in use.

   The exported register values and table rows use the controller's native display values.
   Temperature values for the transfer assume a kelvin control channel. Pass
   `--temperature-unit C` if the **control channel** uses Celsius. Readings for other source
   sensors remain in their own native units. To include a fixed heater voltage limit, read
   it on the ITC503 using its LIMIT/HEATER controls (§5.1) and pass `--heater-limit-v 12`
   with the actual value.

2. Select the Mercury remote interface and **SCPI** command set on the Mercury. Pair the
   intended sensor with the heater and, if fitted, the needle valve. Use the Mercury's IP
   address in place of the example address and list the already paired sensor UIDs.

   ```powershell
   $mercury = 'tcp://192.0.2.10:7020'
   & $env:CONDA_EXE run -n stoner_measurement python $script transfer `
       --snapshot $snapshot --mercury $mercury
   ```

3. Select the UID for the **same physical sensor and heater** shown by the ITC503 control
   sensor status (`H1`, `H2` or `H3` in `itc503.status.H`). Preview the plan and read
   `itc503-mercury.yaml`. Use `--report` to give the plan or result a distinct filename.

   ```powershell
   $sensor = 'MB1.T1'
   & $env:CONDA_EXE run -n stoner_measurement python $script transfer `
       --snapshot $snapshot --mercury $mercury --sensor $sensor
   ```

4. Set the Mercury heater to **Manual at 0%**, its setpoint mode to **Fixed**, and any paired
   flow loop to **Manual**. Repeat the preview command with `--apply` to write settings and
   check readback. The report records verified settings and where a failed or interrupted
   transfer stopped. A failed transfer can leave earlier writes in place.

   Add `--same-valve` if the auxiliary board drives the same needle valve. Supply the names
   of controller-resident files using `--pid-file`, `--sweep-file` and
   `--heater-target-file` as appropriate. Use `--restore-operation` only if you want to
   resume the exported automatic heater or gas mode or apply manual demand immediately.
   Automatic gas requires `--same-valve` and a verified heater-target file. For a nonzero
   manual heater demand, use an identical resistive heater and a verified fixed voltage
   limit. The conversion squares the voltage fraction to obtain the power fraction.
   Verify the Mercury heater resistance and power limit before using this option.

## Front-panel settings from the export

The script prints `FRONT PANEL` for tables with rows to enter and writes the rows and menu
paths into `mercury_front_panel` in the YAML. The Mercury native and legacy command
references document file selection for these tables. Row input is available through the
Mercury touchscreen.

| ITC503 values | Mercury touchscreen | Remote selection once saved |
| --- | --- | --- |
| Auto-PID zones (`x/y/q`) | Control → select sensor → PID Auto → PID Table → Save. Enter the lower and upper temperatures and P/I/D for each row. Use the YAML's converted lower limits and check the range above the final zone. | `PIDF`, `PIDT` |
| Stored sweep steps (`x/y/r`) | Control → select sensor → Sweep → Save. Enter the final temperature, minutes to reach it and hold minutes for each timed step. Check the ITC503's final step-16 setpoint separately. | `SWFL` stages the file for later use. |

Oxford also documents importing compatible files from a USB stick under **Settings →
File Transfer**. The YAML is the source archive and entry guide. A custom ITC503 target
heater-voltage table (`x/t`) remains in the archive. Mercury **Gas Cfg → HTT** and
`THTF` select an existing compatible file. The Mercury manual directs users to Oxford for
replacement HTT files and gives no editor for the individual HTT values.

## Command coverage

| ITC503 source | Destination or recorded result |
| --- | --- |
| `V`, `X`, `R0`–`R13` | Identity, switch/status fields, setpoint, three sensor readings, temperature error, heater and gas outputs, PID and frequency diagnostics. Fixed setpoint and P/I/D map to `TSET` and `P/I/D`. Live readings stay in the archive. |
| `X` heater sensor and modes | Use the discovered Mercury sensor UID for the physical sensor. Heater/auxiliary pairing is specific to the Mercury installation. `ENAB` and `FAUT` can restore automatic modes when their prerequisites are supplied. |
| `R5`, `R6`, `R7` and source maximum heater limit | `HSET` needs a matched fixed limit and resistive heater. `FSET` can copy the opening with a confirmed matching needle valve. `R6` is approximate present heater voltage. A front-panel fixed limit can be transferred with `VLIM` when it is within 0–40 V and at or below the currently configured Mercury limit. ITC503 dynamic limiting is source-specific. |
| `x/d` with selectors 1–6, plus `m/n/o` when gas is automatic | Archives gearing, feature bits, native scaling, sensitivities, minimum valve opening and diagnostics. `GEAR`, `TES`, `TVES` and `GMIN` map in the documented Mercury range. `GFSF` accepts an explicitly verified percentage with `--gas-scaling-percent`. Review the physical VTI/Siphon setup on Mercury because the ITC503 feature byte also encodes older behaviours and table choices. |
| `U9999`, `Z8`, `U0` | Optional direct-serial archival dump. The utility unlocks for the dump and then re-locks the ITC503. Oxford does not document a field-by-field ITC503 RAM layout in its operator handbook. The utility keeps the bytes opaque, so embedded calibration, sensor range and limit data are archival. |

The `M` source command sets a limit. The source handbook has no standalone read
command for that limit, its per-sensor temperature limits, or its calibration constants.
Read those values using the ITC503 front panel or Oxford's ObjectBench when you need them
for commissioning. The Mercury needs calibration and temperature limits appropriate for
the fitted sensors. The source firmware's support for specialist commands can vary.
Firmware rejections and incomplete reads appear in the snapshot and transfer report.

The other protected ITC503 system commands are `Y` for loading RAM, `~` for storing RAM to
EEPROM and `!` for changing the ISOBUS address. They modify the source and are outside the
export workflow.

## Manufacturer references

- [ITC503 Operator's Handbook, Issue 4](https://groups.spa.umn.edu/zudovlab/manuals/cryogenics/ITC503.pdf),
  §§3.3, 5–7, 8.2–8.6 and Chapter 10 for interfaces, native units, tables, gas settings and system commands.
- [Mercury iTC Operator's Manual, Issue 18](https://lmu.web.psi.ch/docu/manuals/bulk_manuals/OxfordInstruments/HlxFLAME_Mark_III/Mercury%20iTC%20manual%20-%20Issue%2018.pdf),
  §§4.5–4.8, 7.5, 8.3, 9.3–9.4 and 15.3 for editing, transport, file selection and gas-flow theory.
- [ObjectBench manual](https://groups.spa.umn.edu/zudovlab/manuals/cryogenics/OBManual.pdf),
  §§6.3.2 and 6.3.4 for ITC503 configuration and RAM setup.
