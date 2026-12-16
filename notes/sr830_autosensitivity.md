# SR830 auto-sensitivity behavior

The Keithley 6221 + multiple SR830 trace plugin treats sensitivity as an
explicit per-lock-in mode:

* `Auto` is the first startup sensitivity choice. Configuration normally
  sends the SR830 `AGAN` command, waits for the Instrument Finished Command
  (IFC) status bit, then stores the range read back. With per-point auto-ranging
  enabled, configuration skips `AGAN` and starts at the largest allowed range
  when the harmonic exceeds 1 or the bounds restrict the available ranges.
* Selecting a numeric range applies that starting range directly. The startup
  setting is saved and reapplied each time the step is configured. With
  auto-ranging enabled, configuration adjusts the range on the settled startup
  waveform before calculating automatic offsets. Acquisition then continues
  to auto-range before each reading, subject to the offset guard.
* After all configuration and offset operations, the plugin sends `*CLS` to
  each SR830, waits 100 ms for fresh status, then reads `LIAS?`. Only overload
  flags that reassert after the clear trigger a settling retry. If the first
  check is clear, configuration finishes without a cooldown wait. Otherwise,
  wait for the longer of three time constants and the configured read cooldown,
  send `*CLS` again, wait 100 ms, and recheck. Only a persistent overload aborts
  configuration.
* Each lock-in has a **Reset Lockin** checkbox (`reset_lockin`), defaulting to
  true, including for older saved sequences. It controls driver resets during
  both connect and configure (`*RST` on SR830; native `ADF 1` on 7265).
  Temporary settings readback and auto-offset connections do not reset devices.

## 6221 source ranging

**Best Fixed** calculates the maximum of `abs(offset) + amplitude` over
startup and the scan. `SOUR:CURR:RANG` requests the lowest range that can
supply that peak. In **Fixed**, the same command receives the selected
nominal range and configuration checks its capacity including the documented
5% overrange. Both policies use `SOUR:WAVE:RANG FIXED` before arming. Older
saves of **Fixed (calculated)** load as **Best Fixed**.

**Auto** selects `SOUR:WAVE:RANG BEST`, which chooses the range at arming.
At each scan point the plugin aborts the waveform, applies the next setting
and compliance, re-arms and starts the waveform, then enables the output
and starts the read cooldown. The instrument turns its output off on abort.
See sections 3 and 7 and tables 3-1 and 7-4 of the
[6220/6221 Reference Manual](https://download.tek.com/manual/622x-901-01%20%28C%20-%20Oct%202008%29%28Ref%29.pdf).

## Per-point lock-in ranging

The **Lock-ins** table has an **Auto-ranging** checkbox, low and high ratios,
and minimum and maximum ranges for each instrument. Bounds default to its
hardware limits. The startup sensitivity mode and the per-point checkbox are
independent. A range change precedes the recorded reading and is followed
by a wait of five time constants or the read cooldown, whichever is longer.
The comparison then repeats with a fresh reading. When neighbouring ranges
straddle both ratios the larger range is used for that point. An SR830 input,
reserve, filter or output overload, or a 7265 overload without other errors,
counts as above the high ratio. The SR830's serial-poll summary only reflects
enabled status bits, so the plugin queries `LIAS?` directly when the driver's
measurement poll captured no status. If an overloaded SR830 changes range,
the plugin sends `*CLS` after the range cooldown, then waits 100 ms for the
status to refresh before the next reading. The 7265 reports fresh live status
with the next measurement. See the [SR830 manual, sections 5-20 to
5-23](https://www.thinksrs.com/downloads/PDFs/Manuals/SR830m.pdf).

Per-point auto-ranging skips each SR830 with a nonzero manual offset or any
nonzero stored automatic channel offset. Its sensitivity and offset/expand
settings remain fixed while other eligible lock-ins continue to range. This
guard applies even when software offset addition is disabled. Zero offsets and
expansion alone do not block ranging. Configuration selects the starting range
before applying output offsets.

Older sequences copy the common ratios into each instrument's settings. Their
per-point checkbox is enabled for instruments where both the old master
checkbox and the old **Sensitivity → Auto** were enabled.

## Per-lock-in input and filter settings (2026-09-14)

Filter slope, input coupling, line filtering, and input source are stored on
each `LockInEntry` and edited in its table column. Old saves with common filter
settings migrate those values to every entry; explicit per-entry values win.
Reading instrument settings updates the selected entries independently.

SR830 inputs are A, A-B, current at 1 MΩ, and current at 100 MΩ. The SR7265
also offers inverted B voltage input, and labels its current modes as wide
bandwidth and low noise. The input choice determines the available sensitivity
ranges and whether signal units are volts or amperes. Resistance conversion
adds channels only for voltage inputs. The SR830 driver's existing sensitivity
API uses voltage-table indices; the plugin converts current ranges at that
boundary. Range matching tolerates floating-point conversion rounding.

The SR7265 retains its native status check: it does not support `*CLS`.
An initial overload gets the same conditional settling wait and a fresh native
status read before the driver checks for remaining measurement errors.
Protocol references: [SR830 manual, sections 5-5 and 5-20 to 5-23](https://www.thinksrs.com/downloads/PDFs/Manuals/SR830m.pdf)
and [manufacturer's 7265 manual, sections 6.4.01 and 6.3](https://manualzz.com/doc/25586510/signal-recovery-7265-lock-in-amplifier-instruction-manual).
The 100 ms fresh-status interval is an implementation choice that still needs
bench verification; fake-instrument tests do not establish real overload
reassertion timing.

## Offset and expand timing

The SR830 driver waits for the Instrument Finished Command status after every
`AOFF` auto-offset operation. The multiple-SR830 plugin also waits for command
completion after applying each `OEXP` offset/expand setting.

With reset disabled, trace configuration reads X/Y/R `OEXP?`, removes all
expansion while preserving the original offsets, then clears the offsets at
unity gain. The standalone auto-offset action follows this order on the
selected channels and restores their original expansion after `AOFF`.
Both paths check for overload after settling and before setting new offsets.
Configuration also checks status after applying the final output settings.
[SR830 manual, OEXP and AOFF, p. 5-8][sr830-offset-command]

The SR830 waits for IFC after reset. The 7265 uses its native completion
check for `ADF 1`. Before automatic gain, phase or offset, SR830 settling
uses the read-back time constant and filter slope. The manual's times to 99%
are 5, 7, 9 and 10 time constants for 6, 12, 18 and 24 dB/octave respectively.
The configured read cooldown can extend the wait. The 7265 setup uses a
minimum of five time constants. [SR830 settling table, p. 3-21][sr830-filter-settling]
· [SR830 reset and status commands, pp. 5-19–5-21][sr830-reset]

[sr830-offset-command]: https://www.thinksrs.com/downloads/pdfs/manuals/SR830m.pdf#page=92
[sr830-filter-settling]: https://www.thinksrs.com/downloads/pdfs/manuals/SR830m.pdf#page=49
[sr830-reset]: https://www.thinksrs.com/downloads/pdfs/manuals/SR830m.pdf#page=103

## Auto-function completion timeouts (2026-10-01)

`SRS830.auto_gain()`, `auto_phase()` and `auto_reserve()` use a completion
deadline separate from the transport's normal I/O timeout. The default is the
longest of 120 seconds, 30 times the active output-filter time constant and
the transport timeout. The driver queries `OFLT?` before each auto command so
front-panel changes and settings inherited from an earlier session are included.
The query, command and completion poll share the instrument resource lock.

The driver still returns immediately when the Serial Poll Status Byte IFC bit
(bit 1) reports completion; this allowance is a maximum wait, not a fixed delay.
Callers can override it in seconds, for example `lia.auto_gain(timeout=300.0)`.
An override skips the time-constant query. Normal communication failures still
propagate, and the transport timeout is left unchanged. Generic `wait_for_ifc()`
and auto-offset waits retain their existing deadlines.

The [manufacturer's SR830 manual](https://www.thinksrs.com/downloads/PDFs/Manuals/SR830m.pdf),
sections 4-7, 4-19, 5-11 and 5-21, documents potentially slow auto gain/reserve,
the IFC completion bit, and output settling after auto phase. It does not give
a worst-case execution deadline: the 120-second minimum and 30-time-constant
multiple are conservative driver policy, not manufacturer guarantees.
`AGAN` does nothing when the time constant exceeds one second. Auto phase can
also do nothing with unstable phase; command completion does not establish
successful adjustment or settled outputs.

Fake-transport tests cover delayed completion, current-setting readback,
bounded expiry, explicit deadlines and propagation of communication failures.
Bench validation remains outstanding: run gain/reserve at supported gain time
constants up to one second, then phase/reserve with longer constants, and
confirm IFC polling returns at completion without a premature timeout.
