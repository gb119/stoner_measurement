X-ray Diffractometer Extension
==============================

X-ray diffractometer support is available in the optional
``stoner-measurement-xray`` package. It provides the X-ray control panel,
the legacy driver and simulator, and the Diffractometer Control sequence steps.
Install the extension into the Stoner Measurement environment and restart.

The extension uses the existing ``xray_controller.yaml`` and can open sequences
saved before the split. Use instance ID ``xray`` and provider ID
``stoner_measurement.xray`` when configuring a controller profile.

See the `extension installation instructions and operator guide
<https://github.com/gb119/stoner_measurement_extensions/tree/main/xray>`_.
