# Follow-ups after 0.10.0rc1

## Offline guides for controller extensions

The main app's **Help > User Guide** action opens the CHM bundled with core.
Add an entry-point group for extension guides so the app can discover them from
installed packages, including when their controllers are disabled or have never
been configured. The X-ray and pressure/mass-flow extensions are the first users
of the API. [Current Help menu](../src/stoner_measurement/app.py) ·
[Core guide loader](../src/stoner_measurement/user_guide.py) ·
[Extensions repository](https://github.com/gb119/stoner_measurement_extensions)

- [ ] Define the registration contract for a stable guide ID, menu title and packaged
  resource. Let the app choose how to open it. Evaluate reusing the existing CHM
  cache on Windows and using a local HTML bundle where appropriate.
- [ ] Build and bundle each guide with its own extension release. Verify the guides
  open offline from installed wheels and Conda packages, appear only for installed
  extensions and remain available without starting a controller service.

## Conda-managed Windows Start menu shortcut

The [checkout installation script](../scripts/install_windows_start_menu.ps1)
creates the shortcut through PowerShell, which can hit execution-policy errors.
Have the core Conda recipe ship `Menu/stoner_measurement.json` with a Windows
shortcut that launches the app from the environment where it was installed.
Conda's `menuinst` integration creates and removes the shortcut with the package.
[Core recipe](../conda-recipe/meta.yaml) ·
[Conda shortcut specification](https://conda.org/learn/specifications/packages/menu/) ·
[Spyder's Windows shortcut](https://github.com/conda-forge/spyder-feedstock/blob/main/recipe/spyder-menu-win.json)

- [ ] Add the shortcut metadata and icon to both Qt builds. Use the Conda launch
  mechanism to provide the environment the GUI needs without relying on the
  PowerShell script or a change to machine policy.
- [ ] Install each build in a named Windows environment and verify the shortcut
  launches the correct copy with its icon. Check upgrade and uninstall behaviour,
  including environments with a space in the path. Update the installation guide
  to explain the Conda and checkout installation paths.
