DAQ magnet control
==================

Install the ``stoner-measurement-daq-magnet`` extension in the Stoner Measurement
environment. Open **Preferences → Features**, enable **DAQ magnet**, save and
restart. Open the panel from **Engines** or its toolbar button. Profiles and
sequence steps saved with the bundled controller carry over.

Choose the simulator or NI-DAQmx on **Connection**, and edit the hardware profile
under **Configuration**. Use **Save Settings** on **Connection** to keep the
profile. **Control** operates the field supply and **Chart** shows and records
live readbacks.

The extension's `operator guide
<https://github.com/gb119/stoner_measurement_extensions/blob/main/daq_magnet/docs/daq_magnet.rst>`_
covers simulated operation, NI MAX channels, saved tasks, scales and hardware
commissioning. The installed guide is also available in the application's
**Help** menu.
