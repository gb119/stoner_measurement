Controllers
===========

Controllers maintain the rig's temperature, magnetic field, motor position,
pressure, mass flow and X-ray diffractometer state alongside a measurement
sequence. Each subsystem has a background engine, an operator panel and
sequence steps that share its service. Temperature and magnet controllers are
included in the core application. Motor, pressure and mass-flow, X-ray
diffractometer and DAQ magnet controllers are
:ref:`optional-controller-extensions`.

.. toctree::
   :maxdepth: 1

   temperature_controllers
   magnet_controllers
   daq_magnet
   motor_controllers
   pressure_controllers
   xray_diffractometer

Engine, panel and sequence
--------------------------

The **controller engine** owns its instrument session, dispatches automatic
polls to a worker and publishes readback, status and stability information.
The **control panel** edits the connection and operating settings and displays
that state. Related set, scan, sweep and monitor plugins borrow the shared
service; they do not own or close its sessions during sequence cleanup.

Open a panel with its toolbar button or the appropriate **Engines** submenu:
Temperature, Magnet, Motor, Pressure, X-ray or DAQ magnet. The feature setting
in Preferences controls the visibility of the panel action, status indicator
and sequence plugins.
Closing a panel or pressing **Hide** leaves the engine running. Stopping a
measurement sequence is also separate from disconnecting a shared controller.

Connect from the panel
----------------------

1. Open **Connection** and select the driver, a supported transport and its
   address. Driver capabilities determine which optional controls appear.
2. Connect the instrument and check its readback. Use the built-in simulators
   to explore the interface without hardware; see :doc:`simulated_instruments`.
3. Use **Save Settings to YAML** to preserve the rig's connection preferences.
   These saved choices are used by status-bar Connect.
4. Choose a polling rate. **Disabled** or zero stops automatic reads while
   retaining the connection; explicit reads still communicate with the device.

The temperature panel has primary and optional secondary controller slots.
The pressure panel has separate gauge and mass-flow sessions. Their individual
connection controls are described on their own pages.

Connect and disconnect from the main window
-------------------------------------------

The main-window status bar contains **Temp**, **Magnet**, **Motor**,
**Pressure** and **X-ray** indicators for the enabled features. Hover over an
indicator for its state; its dot pulses after a successful poll. Connected/
polling states use the connected colour, errors use the error colour and
inactive states use the default colour.

.. figure:: _static/screenshots/controller-status-bar.png
   :alt: Dark main-window status bar with Temp, Magnet, Motor, Pressure and X-ray engine indicators.
   :width: 100%

   Controller indicators in the main-window status bar, shown disconnected.

Right-click an indicator for **Connect** and **Disconnect**:

* **Connect** uses the saved preferred driver, transport and address. It is
  available while disconnected or in an error state; configure and save the
  connection from the panel first.
* **Disconnect** ends the corresponding session and its device polling. It is
  unavailable for a disconnected or stopped engine. Connection failures are
  reported in a dialogue.

For **Temp**, these shortcuts address the primary controller; a connected
secondary remains independent. For **Pressure**, they address the gauge;
use the panel for the separate mass-flow connection. The controller's own
page explains these multi-device cases.

The **Stop ... Engine** action in the controller's Engines submenu shuts down
that engine and disconnects its owned devices. Use the ordinary Disconnect
controls for routine session changes. Hiding a panel is solely a visibility
operation.

Make a controller safe
----------------------

Click **Make Safe** on the controller's **Control** tab or choose **Make Safe**
from its **Engines** submenu. Both run the same action as the sequence command
for that controller. The temperature action covers both connected sessions.
The motor's safe indication starts once a poll confirms the home move is
complete. The pressure and X-ray actions display implementation reminders.

Choose **Engines → Make All Safe** to start the action for every controller
enabled in **Preferences → Features**.

After Make Safe completes, the controller's status-bar indicator pulses yellow
on successful polls and its **Make Safe** button is greyed out. Changing an
engine setting or its connection re-enables the button and restores the normal
polling colour.

Use controllers in a measurement
--------------------------------

Find the steps for your subsystem under
:doc:`Rig Control in Sequence commands </_generated/sequence_commands/group-rig-control>`.
Use :doc:`sequence_execution` for the order of child actions and collection.

Wait for a controller condition
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Use **Wait Until** from **Sequence Execution** to delay the next action until a
monitor reports the required state. For example, name a temperature monitor
``temp_monitor`` and enable stability reporting for loop 1. Set the preceding
**Set Temperature** step's **Wait expression** to ``False`` so it returns after
starting the ramp. In **Wait Until**, enter ``temp_monitor.stable_1`` as the
condition and ``5 * 60`` as the timeout expression for a five-minute limit.
For a magnet monitor named ``magnet_monitor``, use ``magnet_monitor.at_target``
to wait for the field to reach its target.

The command checks the latest monitor state without requesting extra controller
polls. The sequence continues when the flag becomes true. An expired timeout
raises an error and stops the sequence.

Recording controller charts
---------------------------

On the **Chart** tab of the Temperature, Magnet or Pressure panel, enter a
trace name and tick **Write data to Trace**. Choose a name that is not already
used by another trace. Each chart update adds one row with a Unix timestamp in
seconds and a column for each recorded series. Missing readings appear as
``NaN``. The Temperature panel records its primary and secondary readings in
the same row, under distinct column names.

Recorded traces appear in the sequence trace selectors and the **Data
Manager**, where you can inspect, plot or export them as described in
:doc:`data_workflows`. In the engine console or a script, use
``_chart_traces['Temperature chart']`` to access the live trace, or call
``_chart_traces['Temperature chart'].clear()`` to empty it.

Untick the checkbox to stop recording. Tick it again with the same name to
continue the same trace, or enter a new name to start another one. The chart's
rolling duration and **Clear** button affect the display. To empty the recorded
table, select its tab in Data Manager and choose **Trace → Clear Trace…**.
This keeps the trace available, and recording continues if the checkbox is
ticked. Export the trace to retain it after application exit.

If a sequence later uses the same catalogue name, the recorded chart appears
with a ``(chart)`` suffix so both traces remain available.

For direct Python access, use the public controller services in
:doc:`console_api` and the signatures in :doc:`api/core` and
:doc:`api/instruments`. Plugin authors can find service lookup, ownership and
callback signatures in :ref:`controller-provider-api`.
