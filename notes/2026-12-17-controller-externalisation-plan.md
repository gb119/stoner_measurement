# Externalising Stoner Measurement controllers

Start with the X-ray diffractometer. Put each controller extension in its own installable project inside this
repository, then move it to a child repository once it builds and works against a released core wheel. Prepare
the shared integration path once so that later controllers can reach that point independently.

The [controller-provider design](2026-12-13-external-controller-providers-and-daq-magnet-plan.md) established
provider discovery, controller profiles, typed service lookup and host-owned lifecycle. This plan uses that
contract to move existing controller implementations out of the core distribution.

## Project layout and ownership

```text
src/stoner_measurement/                 Core package
tests/                                 Core and shared integration tests
docs/                                  Core documentation and extension links
extensions/
  xray/
    pyproject.toml
    src/stoner_measurement_xray/
    tests/
    docs/
```

Each extension owns its provider, controller service, instrument-specific interfaces and drivers, simulator,
panel, sequence steps, default configuration, tests and operator documentation. Core owns the provider registry,
sequence APIs, generic instrument and transport APIs, shared widgets and compatibility for historical built-in
identities. Keep an instrument interface in core when other core features or extensions already depend on it as
a shared contract. Each extension declares its supported core versions and its own additional dependencies.

## Shared core work

1. **Use the provider path for the full controller workflow.** Reuse the registry and the existing launcher path
   for panels, status, actions and Preferences. Attached steps use typed lookup and borrow the host-owned
   service. Retain existing standalone usage where supported. Add a shared hook only when a controller needs
   a behaviour the provider API cannot express. For example, check whether X-ray needs an icon hook to preserve
   its launcher presentation. [Provider contract](../docs/third_party_plugins.rst#L54) ·
   [Launcher integration](../src/stoner_measurement/app.py#L326)
2. **Make upgrades work one controller at a time.** Keep a small core compatibility record for each extracted
   controller. Record legacy identities, the extension to install, and any mapping that must work while the
   extension is absent. Share class-path resolution between saved sequences and generated scripts. Preserve
   existing Make Safe selections and provider and instance IDs. An explicit profile entry takes precedence
   over a legacy feature switch and creates at most one service for the instance.
   Leave machine-local settings readable at their established paths. Missing extensions produce an actionable
   diagnostic when a user opens an affected sequence or selects an affected rig.
   [Profile reader](../src/stoner_measurement/app_config.py#L63) ·
   [Sequence loader](../src/stoner_measurement/plugins/base_plugin.py#L1080) ·
   [Make Safe](../src/stoner_measurement/plugins/command/make_safe.py#L168)
3. **Reuse the installed-wheel check in CI.** The existing workflow builds and installs a fake external
   provider. Extend that pattern so each extension can run its own tests and docs build, with a shared smoke
   check against installed wheels. Test core alone, core with each extension individually, and core with two
   extracted extensions together once a second is available. Use isolated test configurations and run the
   packaging checks outside the source import paths. [Test workflow](../.github/workflows/tests.yml) ·
   [External provider fixture](../tests/data/external_controller_provider/pyproject.toml)

## Work that can proceed in parallel

| Work | Can start when | Ready to merge when |
| --- | --- | --- |
| Shared core and CI changes | Now, using the fake provider and X-ray as test cases | Core can host a mix of bundled and installed providers and resolve old identities for extracted controllers |
| Controller inventory and preparation | Now, independently for each controller | Ownership is clear, old configurations and sequences are captured for testing, and hardware-specific changes are scoped to that controller |
| Packaging, test and documentation moves | The controller inventory is ready | The branch builds against the shared integration path and passes its installed-wheel checks |
| Registration cutover | The shared path is ready and that controller has passed its checks | A single change transfers ownership of that controller's entry points and enables its upgrade path |
| Child repository split | That extension passes against a released core wheel | It builds, tests and publishes its docs with just the declared dependencies and its own checkout |

Keep each migration in its own change set. Agree shared API changes in the core work, then rebase each
controller's cutover on that base. Coordinate the small edits to root entry points, compatibility records and
navigation at merge time. A controller's cutover depends on the shared core changes and its own verification.
Use X-ray's results to refine the process while other controllers prepare their inventories and fixtures.

## Repeatable checklist for each controller

1. Inventory the provider and instance IDs, driver and step entry-point names, historic import paths, saved
   settings, profile and Preferences behaviour, UI actions, resource ownership and any cross-controller
   consumers. Capture representative old sequence JSON and generated Python before moving the code.
2. Move the implementation, its focused tests, default data and its docs. Retain generic tests in core and
   extract controller-specific cases from mixed tests where needed. Keep plugin catalogue preferences usable by
   preserving entry-point names. The core catalogue already gives newly discovered steps type-based groups.
   Follow the [test migration guidance](testing_guidelines.md) and record moves in the
   [test restructuring plan](testing_restructure_plan.md).
3. Transfer registration atomically for this controller. One installed distribution owns each existing
   provider and plugin entry-point ID. For the first extension release, set the minimum core version to the
   release that transfers registration. Keep any old Python import aliases that are still supported available
   on demand. Verify core startup and discovery with the extension absent.
4. With both wheels installed, verify existing profiles and settings, legacy enabled and disabled states,
   fresh configuration, one service shared by the panel and steps, sequence JSON and generated-script execution,
   and shutdown. Use the simulator or fakes for the automated workflow. Check the user-facing docs build
   independently and confirm core help links to it. If the cutover changes physical behaviour, record the
   affected bench checks separately.
5. Publish the extension alongside its compatible core release through the installation channels used by that
   rig. Document the install or upgrade command. Move the project to its own repository once the wheel and
   documentation builds work without sibling source, fixtures or documentation.

## X-ray pilot

- Move the diffractometer instrument contract, legacy binary driver and protocol, simulator, engine and panel,
  default YAML, `XrayDiffractometerScanPlugin`, `SetDiffractometerCommand`, `ReadDiffractometerCommand`, and
  their shared plugin code. Reuse core's FTDI transport and controller lifecycle helpers. Register both
  concrete drivers under the keys used by instrument discovery.
- Keep provider ID `stoner_measurement.xray`, instance ID `xray`, and the `xray_diffractometer_scan`,
  `set_diffractometer` and `read_diffractometer` step names. Cover old module paths, `features/xray`, the
  machine-local `xray_controller.yaml`, the saved X-ray Make Safe checkbox and its existing operator notice.
  Verify that settings migration retains the motion enablement and calibration values.
- Run an old scan/set/read sequence against the simulator through the ordinary launcher and its generated
  script path. Verify the shared service works with the panel unopened and after it closes. Test the same
  saved sequence in a core-only install for the missing-extension message. Move the
  [X-ray operator guide](../docs/xray_diffractometer.rst), screenshots and X-ray API references with the package.

### Pilot handover

The X-ray project was first built in the staging layout as
`stoner-measurement-xray` 0.1.0. Its minimum core version is 0.10.0b10, which transfers the existing
entry points to the extension. The old Python paths resolve on demand. The launcher uses profile
configuration when present and consults the old feature switch for the default instance otherwise.
The core HTML and Windows User Guide link to the extension, and the extension's Sphinx guide builds
from its own project.

For the next migration, reuse the [compatibility record](../src/stoner_measurement/core/externalised_controllers.py),
the provider's optional toolbar icon and the [installed-wheel CI checks](../.github/workflows/tests.yml).

## Extension collection

The pressure migration establishes a separate
[extension collection](https://github.com/gb119/stoner_measurement_extensions) with `pressure/` and
`xray/` projects. The new pressure package requires core 0.10.0b11, which transfers its provider, sequence
steps and instrument registrations. The X-ray package keeps its existing 0.10.0b10 version floor.

The pressure provider opts into a prepared panel so chart traces can record before the operator opens the
window. Its gauge and mass-flow sessions still have independent connection controls. Saved driver keys, the
legacy Preferences switch and the machine-local `pressure_controller.yaml` carry forward. Core retains the
historical imports and the two legacy Make Safe reminder selections.

Core CI checks the launcher against a core-only wheel and its test provider. Collection CI builds each wheel,
source archive and Conda package, tests each installed extension and both together, builds their guides and
retains the artifacts. Use the collection workflows' `core_ref` input to test coordinated core changes
before publishing.

The [release follow-ups](2026-12-17-release-follow-ups.md) track offline extension guides and the
Conda-managed Windows Start menu shortcut.
