# Offline Windows User Guide

Help > User Guide (F1) opens the bundled CHM in Windows. A content-addressed
local cache keeps the document available to the external viewer after launch.
Missing documentation and launch failures produce a message in the application.

## Build a Windows release

Install Microsoft HTML Help Workshop on the build machine. End-user machines
do not need the compiler, Sphinx or internet access. From the repository root
in PowerShell 7 or newer:

```powershell
.\scripts\build_windows_release.ps1
# Nonstandard installation:
.\scripts\build_windows_release.ps1 -Hhc 'D:\Help Workshop\hhc.exe'
# Build only the documentation:
conda run -n stoner_measurement python scripts/build_chm.py
```

Compiler lookup accepts `--hhc`, the `HHC` environment variable, PATH, then the
standard Program Files locations. A clean Sphinx htmlhelp build is compiled and
staged at `src/stoner_measurement/help/stoner_measurement.chm`. HHC can return 1
on success; the script also requires a fresh file with the CHM header. Failed
rebuilds remove the previous staged guide to avoid shipping outdated help.

The release script builds the guide before invoking `python -m build` and stops
on failure. Setuptools package data and MANIFEST.in include the staged CHM in
the wheel and sdist. Before building the existing Conda recipe from a checkout,
run the documentation build so its pip install includes the same package data.
Plain development installs and ordinary builds may omit help. Use the release
script for packages promising offline documentation. Commit the rebuilt CHM at
its package-data path. Keep generated HTML outside Git.

## Release checks

Before tagging, complete the [Measurement Reference release check](../docs/contributing.rst#measurement-reference-release-check).
Compare the clean Sphinx build with the default command tree, including links
from the execution and controller guides. Rebuild Windows help after any
corrections.

`.github/workflows/release.yml` runs when a GitHub release is published, or
manually through Actions. Its Windows job installs the pinned Chocolatey
`html-help-workshop` 1.32.1 package, creates the project Conda environment,
builds the CHM, and only then builds the wheel and source distribution.
Both archives must contain exactly the freshly compiled guide; missing or
different help fails the job before any release assets are uploaded.

The release packaging run starts `.github/workflows/docs.yml` on `main`.
Check the Pages run log for the published release tag and its commit. The docs
workflow builds that commit after checking that the tag is published and that
its commit is in `main`'s history. For a retry, run the docs workflow on `main`
with the published tag in **release_tag**.

Successful builds retain the packages and standalone CHM in the
`release-packages` Actions artifact. A published GitHub release or prerelease
also attaches these files to that release using the built-in GitHub token. A
separate release job uploads the verified wheel to PyPI with Twine using the
repository's `PYPI_TOKEN` secret.

The workflow also builds one `noarch: python` Conda package with the same
compiled guide. It tests the package on Windows with Python 3.13, the minimum
supported by the recipe. Publishing a release or prerelease uploads the
package to `phygbu` under the `main` label using the `ANACONDA` secret.
On a manual run, select **Upload the verified Conda package to phygbu on
Anaconda.org** to publish it. The default manual run provides the packages
as Actions artifacts.

Compiler setup on the release runner requires network access to Chocolatey's
package and its upstream installer.

Inspect wheel and sdist contents for `help/stoner_measurement.chm`. Install the
wheel and check Help > User Guide and F1 with networking disconnected. Verify
contents, index, search, images, styling and links between topics in Windows
Help Viewer. External Python and Qt documentation links still require internet.
