Motor controllers
=================

Install the ``stoner-measurement-motor`` extension in the Stoner Measurement
environment. Open **Engines → Motor** or its toolbar button. Existing motor
settings, Preferences and saved sequences carry forward.

The extension provides Set Position, motor scans and sweeps, the angle
monitor, a simulated stage and the supported Thorlabs drivers. For the
KDC101/KPRMTE driver, install the ``kinesis`` extra with pip. In a Conda
environment, use the PyQt5 build of Stoner Measurement with ``pylablib``
and ``pyft232``.

The `motor operator guide
<https://github.com/gb119/stoner_measurement_extensions/blob/main/motor/docs/motor_controllers.rst>`_
covers connections and movement. The installed guide is also available in
**Help**.
