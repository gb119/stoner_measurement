Magnet controllers
==================

The Magnet Control panel sets field or current, controls ramps and displays
readback from a shared magnet-controller engine. Open it from **Engines >
Magnet** or its toolbar button. See :doc:`rig_controls` for the common engine,
panel and status-bar connection workflow.

Connection and rig settings
---------------------------

On **Connection**, choose the driver, transport and instrument address, then
connect. **Save Settings to YAML** preserves the rig's connection settings.
The status-bar **Magnet** indicator can subsequently connect using those saved
settings without opening the panel.

**Control** contains the magnet constant, limits, compliance and ramp
settings supported by the selected driver, alongside live controls.
Check the magnet constant and field/current conversion for the actual magnet
before applying a target. Field, current, ramp and persistent-switch options
depend on the driver and connected power supply.

.. figure:: _static/screenshots/controller-magnet.png
   :alt: Dark Magnet Control panel showing configuration and live magnet controls with the built-in simulator.
   :width: 100%

   Configuration and live controls with the simulated magnet. These values
   illustrate the interface and are not settings for a physical magnet.

Manual control and monitoring
-----------------------------

Use the field/current target and ramp controls to change the state, and the
readback/status area to follow it. Persistent-switch controls are available
only when the driver supports them. **Chart** shows the controller's live
history; closing or hiding the panel leaves the shared engine connected.
Use **Disconnect** on the connection page or the main-window status indicator
when you intend to end the session.

Field stability
---------------

Use **Stability** to set a field tolerance, maximum drift rate and settling
window for each band. The table is checked from top to bottom. The first row
whose **Max abs. field (T)** is at least the magnitude of the target applies, so
the same row applies to +2 T and −2 T. The last row also covers targets above
its upper limit. Use **Move Up** and **Move Down** to change priority.

The field must stay within the band's tolerance for its full window and the
estimated drift must be below its maximum rate when stability is checked.
**Unstable holdoff** sets how long the criteria can fail before the Stable
indicator clears. It applies to every band. **Apply Stability Table** takes
effect immediately. **Connection > Save Settings to YAML** also applies the
table and saves it with the other magnet settings. Existing single-limit
configurations open as a one-row table.

Select **Show live stability diagnostics** on the **Stability** tab to see
the signed field error (readback minus target) and estimated field drift.
The display shows the latest values, their minimum and maximum over the
active stability window, and which criteria are met. **Time within tolerance**
shows how long the field has stayed continuously within the applied band's
tolerance, alongside the required settling time. It resets when the field
leaves tolerance or the target changes. The **At target** indicator shows
whether a continuous sweep has reached its current target.

Sequences and results
---------------------

See :doc:`Magnet Control commands </_generated/sequence_commands/group-magnet-control>`
for setting targets, measuring field steps and sweeps, and collecting readbacks.
To record the panel's chart as a trace, see :doc:`rig_controls`.

For a multi-segment field sweep, set **Start rate** in ``T/min`` beside
**Start value**. The controller ramps to the start at this rate and reaches
it before the first programmed segment begins. A zero **Start rate** uses
the ramp rate on **Settings**. **Start from current value** begins directly
with the first programmed segment. **Start wait timeout** sets the maximum
wait for reaching the starting field.

During a continuous field sweep, each point reuses the latest field reading if
it is at most 0.5 seconds old. If the reading is more than one second old
when the nested steps finish, the sweep records the mean of that reading and
a fresh field reading. The fresh sample is available in the shared cache for
the next point.

For scripted control, use the shared controller service described in
:doc:`console_api` and its signatures in :doc:`api/core`. Plugin authors must
preserve borrowed-session ownership; see :doc:`third_party_plugins`.
