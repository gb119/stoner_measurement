# 6221/2182A buffered I-V sweep completion

The eight-point GPIB transcript uses a single 6221 LIST sweep with 1 ms
source delays. The 2182A is armed through the 6221 serial relay before
`:INIT:IMM` starts the source. The source sends step triggers on line 2
and receives voltmeter-complete triggers on line 1. These match the 2182A
factory assignments. The meter was configured to a fixed 100 mV range.

The trace originally enabled Sweep Done with `:STAT:OPER:ENAB 2` and
routed the Operation Summary bit to SRQ with `*SRE 128`. The 6221 latches
Sweep Done in bit 1 after the configured sweep count, and Sweep Aborted
in bit 2. GPIB serial polling acknowledges RQS in bit 6 but leaves the
Operation Summary in bit 7 set until the underlying event is cleared.
The transport serial-polls after writing `:INIT:IMM`, so the latched event
can outlive the request a VISA waiter would otherwise depend on. The new
mask enables both events. The driver checks the serial-poll byte between
bounded native waits and reads `:STAT:OPER:EVEN?` when it sees bit 7.
See sections 4-23, 8-4 to 8-7 and 11-8 to 11-13 of the
[6220/6221 reference manual](https://download.tek.com/manual/622x-901-01%20%28C%20-%20Oct%202008%29%28Ref%29.pdf).

The timing estimate includes both A/D cycles per 2182A reading because
Front Autozero defaults to on after reset. `:SYST:AZER` controls the separate
reference autozero. The deadline adds 10 seconds to twice the estimated sweep
duration and allows an extra 250 ms per point per autoranging meter that
can delay the source. The autorange allowance is an engineering margin.
See sections 4-17 to 4-18, 9-10 and 13-83 of the
[2182A user manual](https://download.tek.com/manual/2182A-900-01C_July_2022_User.pdf).

On the bench, capture the full TX and RX log when running the eight-point
fixed-range scan, then try a sweep that crosses voltage ranges. Verify that
the 6221 reports event bit 1 after completion and both configurations
return all expected readings. A TX-only log does not establish whether the
source finished the failed sweep or was still waiting for a trigger.
