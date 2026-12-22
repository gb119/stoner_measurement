---
name: stoner-extension-development
description: Build or package a Stoner Measurement extension, or migrate controllers, drivers, Qt panels and sequence steps out of the core package while preserving saved rigs and sequences.
---

# Develop Stoner Measurement extensions

Locate the core project and the sibling `stoner_measurement_extensions`
checkout. Read the applicable [repository instructions](../../../AGENTS.md)
and the [extension API guide](../../../docs/third_party_plugins.rst). Inspect
the closest installed example and its `pyproject.toml`, Conda recipe and
integration tests. The motor extension is a worked example of a panel,
provider, concrete and simulated drivers, and sequence steps in one package.

## Package the extension

- Install an independent distribution in the same environment as core. Declare
  the minimum core API version it needs. Put hardware-specific dependencies
  beside the code that needs them. Preserve the supported Qt bindings for
  users of the simulator and other hardware.
- Register steps in `stoner_measurement.plugins`, concrete drivers in
  `stoner_measurement.instruments`, and shared controller services in
  `stoner_measurement.controller_providers`. Plot displays use
  `stoner_measurement.plot_displays`. Use only the groups the package provides.
- Give providers namespaced IDs. Let the app own the configured service, pass
  that service to the control panel, and let steps borrow it through the
  registry. Preserve core ownership of generic driver contracts, transports,
  reusable widgets and shared services. Keep discovery and widget construction
  independent of physical hardware.
- Package default settings and resources under the extension's import package.
  Register operator help through `stoner_measurement.user_guides`. Follow the
  sibling project's build pattern for compiled Windows help and the generated
  standalone HTML guide.

## Migrate a component from core

1. Trace the component through its service, UI, driver picker, sequence
   catalogue, defaults and installed entry points. Record established provider
   and instance IDs, driver names, plugin entry-point names, and the
   fully qualified plugin class identifiers in existing sequence files.
2. Move concrete implementations, their resources and dedicated tests together.
   Keep existing configuration keys and persistable names so rig settings
   continue to resolve. Discover the driver, provider and steps through their
   extension entry points.
3. Register the old saved step identifiers under
   `stoner_measurement.plugin_aliases` in the extension. Each key is the
   former dotted Python class path and each value points directly to the
   current `module:ClassName`. Include historical class names that changed.
   See [the alias format](../../../docs/third_party_plugins.rst#moving-saved-plugin-classes).
   `BasePlugin.from_json()` handles saved sequences and generated scripts.
   Update handwritten Python imports to use the extension's current modules.
4. Check that older sequences open with the extension installed and that a
   generated script using the old identifiers executes a later step. Save
   the restored sequence and inspect the canonical class path. Open the
   same legacy sequence in a core-only install and check that the error
   identifies the missing step. Remove the core forwarding modules used by
   those serialized plugin references.

## Verify installed behaviour

- Use the Conda environment and offscreen test conventions in
  [the testing guidance](../../../notes/testing_guidelines.md). Build and
  install fresh wheels in isolation from the editable checkouts so tests
  exercise installed metadata, packaged resources and entry-point discovery.
- Exercise the normal launcher, the shared service lifecycle, and simulated
  or fake hardware as applicable. Run affected wheel and Conda checks for
  both Qt bindings. Verify matching core and extension revisions for a
  coordinated migration, and report independently what was tested locally,
  in CI, and on physical hardware.
