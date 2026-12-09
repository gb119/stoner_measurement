# Mercury iPS connection and native-command audit

Evidence: Oxford Mercury iPS Operator's Manual, Issue 14, March 2016,
[chapter 10](https://www.manualslib.com/manual/2237399/Oxford-Instruments-Nanoscience-Mercuryips.html?page=116).
Printed pages 108–110 document newline framing, native colon-separated identity,
READ/SET replies, rejection tokens and SI scales. Pages 113–114 distinguish
individual supplies from axis groups and list their signals. Section 9.5 gives
front-panel local/remote selection. The earlier comparison in
`manget_power_supplies.md` is not an authoritative Mercury programming reference.

The magnet engine previously selected the legacy Oxford carriage-return
protocol for OxfordMercuryIPS. Direct driver construction instead selected a
generic SCPI protocol which polls the unsupported SYST:ERR? queue. Both now use
MercuryIPSProtocol: newline framing, native inline errors, direct response reads
without assumed IEEE-488.2 MAV/error bits. The iTC protocol is unchanged.

SET replies are now consumed and checked against the commanded path and value.
Rejected or mismatched acknowledgements stop a ramp sequence before ACTN; no
action is replayed. Native colon-separated model/firmware fields are parsed,
while existing comma-separated identities remain accepted. Connection failure
closes the transport without sending magnet commands.

The default is GRPZ, the conventional single-axis group. PSU.M1 names an
individual supply: ACTN, STAT and SWHT belong to a group. Other axes must use
their configured group UID through the driver constructor; automatic group
discovery and a vector-axis selector are outside this change. The driver does
not reconfigure hardware group membership, magnet calibration or remote access.

Field ramp rates use RFST, not the nonexistent RSET. Alarms use group STAT
hexadecimal flags, not SIG:STAF text. Defined alarm flags report a general FAULT;
undocumented bits are ignored (see the follow-up below). Numeric readbacks
validate units and apply documented SI prefixes instead of discarding them.
Multi-command ramps and status snapshots hold the shared instrument lock.

Disconnect no longer sends the undocumented PSU:CLOC command. Local/remote
selection remains on the front panel; disconnect does not ramp, change the
switch heater or disable the selected remote interface.

Connection failures now show a warning with the selected driver, transport,
address and exception reason. The main connection and polling log messages
also include exception details, retaining the traceback.

Verification: 217 tests passed on Python 3.14.10 / offscreen PyQt5 through
Miniforge Conda, covering engine-to-GPIB connection, native identity, failed
identity cleanup, acknowledgements, rejected ramps, SI units, alarm flags,
visible UI errors, magnet consumers, GPIB and adjacent iTC behaviour.
Ruff is unavailable in this environment; `git diff --check` passed.

Bench confirmation remains: restart and reconnect the single-axis iPS; compare
read-only field/current/voltage, RFST, STAT and heater readback with its front
panel. Verify the configured group is GRPZ. Only then test an operator-chosen
small target/rate and Hold under the laboratory's normal operating procedure.
No hardware commands were executed during this audit.

## Operator-confirmed switch heater activation

The scan and sweep read the group's `PSU:SWONT` setting before issuing the
checked `PSU:SIG:SWHT:ON` command. The command reference and switch settings
in [Mercury iPS Operator's Manual, Issue 18, §§4.4.17 and 11.3.5.2](https://twist.phys.virginia.edu/work/Drell-Yan/Manuals/MercurySCM_PS.pdf)
specify the delay in milliseconds and require it to elapse before ramping.

## 2026-11-20: Ignore undefined status bits

Firmware 2.2.6.20 returned group STAT `40000000` while reporting HOLD, heater
ON and readings near the zero target. The previous any-nonzero check incorrectly
classified this undefined bit as a fault.

The [ISIS Mercury IPS status reference](https://isiscomputinggroup.github.io/ibex_developers_manual/specific_iocs/cryogenics/Oxford-Instruments-Mercury-IPS.html)
explicitly requires ignoring undefined bits. Its defined alarms occupy bits
0–9 and 12–17, giving mask `0x0003F3FF`. Apply that mask before deciding whether
to report FAULT. Bit 30's meaning remains unknown; it is not assigned a meaning
by this change. Defined alarms still report a general fault, including when
combined with undefined bits. No hardware commands were executed.

## 2026-12-09 Field-sweep transitions

Oxford describes entering Hold before starting a ramp with To Set and returning to Hold automatically
at the end of the ramp. The software can reach its target tolerance earlier, while the group still reports
a ramp action. [Mercury iPS Operator's Manual, Issue 18, chapter 5, pp. 55–56][ips-ramp]

Before writing a new field target with `SIG:FSET` while the action is `RTOS` or `RTOZ`, the driver checks
the group alarm flags and requires an acknowledgement of `ACTN:HOLD`. The engine can then start the next
leg with `ACTN:RTOS`. Hold can reset a quenched group, so the driver blocks automatic Hold when a defined
alarm is set. [Group commands, §11.3.5.2, p. 120][ips-group] · [Quench, §5.4, pp. 59–60][ips-quench]

The new engine regression observed the missing Hold command on the previous driver. With the fix, 316 tests
passed under Conda with offscreen PyQt5, covering magnet drivers, target detection, the magnet engine, and
controller scan and sweep plugins. Bench confirmation is pending for two successive operator-approved
sweep legs on the affected controller.

### Hold action readback

The first retargeting fix checked the `SET:...:ACTN:HOLD` acknowledgement. The driver now also polls the
group's `READ:...:ACTN` until it reports `HOLD`, then writes `SIG:FSET`. It polls at 100 ms intervals
with a 2 s confirmation timeout and raises if the action still has not changed. [Group commands, §11.3.5.2][ips-group]

The scripted engine test models a successful Hold acknowledgement followed by an `RTOS` readback and then
`HOLD`. A second test verifies the timeout when the controller keeps reporting `RTOS`.

[ips-ramp]: https://twist.phys.virginia.edu/work/Drell-Yan/Manuals/MercurySCM_PS.pdf#page=64
[ips-group]: https://twist.phys.virginia.edu/work/Drell-Yan/Manuals/MercurySCM_PS.pdf#page=129
[ips-quench]: https://twist.phys.virginia.edu/work/Drell-Yan/Manuals/MercurySCM_PS.pdf#page=69
