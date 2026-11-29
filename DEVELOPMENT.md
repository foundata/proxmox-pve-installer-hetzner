# Development

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

For installation and operation, see the
[project documentation](https://foundata.com/en/projects/proxmox-pve-installer-hetzner/#doc).
To report an issue or submit a change, see [CONTRIBUTING.md](./CONTRIBUTING.md).

## Table of contents<a id="toc"></a>

- [Prerequisites](#prerequisites)
- [Getting started](#getting-started)
- [Project structure](#project-structure)
- [Development standards](#development-standards)
- [Testing](#testing)
  - [Local tests](#local-tests)
  - [Test a wheel](#wheel-tests)
  - [Test disk boots in a VM](#vm-boot)
  - [Test a rescue installation](#rescue-installation-test)
- [Development workflow](#development-workflow)
- [Releases](#releases)
  - [Resume an interrupted release](#resume-an-interrupted-release)
- [Troubleshooting](#troubleshooting)

## Prerequisites<a id="prerequisites"></a>

- For local development, install Git, uv and Python 3.12 or later. The
  key-handling tests invoke `ssh-keygen`, and shell checks use Bash, ShellCheck
  and shfmt.
- For the release check, also install pipx and the test interpreters with
  `uv python install 3.12 3.13 3.14`.
- For an installation test, use an expendable Hetzner server that meets the
  [rescue requirements](./README.md#installation). The guide uses prompt_toolkit
  for keyboard input. Both commands install their missing dependencies in the
  live rescue system.

## Getting started<a id="getting-started"></a><a id="work-from-a-checkout"></a>

Clone the
[source repository](https://foundata.com/en/projects/proxmox-pve-installer-hetzner/#source),
then install the locked development dependencies and check the CLI from the
checkout root.

```sh
uv sync --locked
uv run --locked pve-install-hetzner --help
```

## Project structure<a id="project-structure"></a>

The PyPI distribution and console command are both named `pve-install-hetzner`.
Tag `v1.0.0` identifies the final standalone `pve-install` script.

|                                Path                                | Responsibility |
| ------------------------------------------------------------------ | -------------- |
| [cli.py](./src/pve_install_hetzner/cli.py)                         | Reviews the plan, confirms disk erasure and runs the ISO installer. |
| [answer_files.py](./src/pve_install_hetzner/answer_files.py)       | Reads the TOML settings used to plan and install a node. |
| [media.py](./src/pve_install_hetzner/media.py)                     | Holds the bundled ISO builds, SHA-256 checksums and byte sizes. Verifies newer builds against the signed upstream manifest. |
| [web_access.py](./src/pve_install_hetzner/web_access.py)           | Validates web access modes and administration source networks. |
| [guidance.py](./src/pve_install_hetzner/guidance.py)               | Collects terminal settings, reviews supplied answers and reads root credentials. |
| [terminal.py](./src/pve_install_hetzner/terminal.py)               | Renders keyboard menus, numbered prompts and status messages. |
| [disks.py](./src/pve_install_hetzner/disks.py)                     | Discovers whole disks and checks their identity and availability. |
| [storage.py](./src/pve_install_hetzner/storage.py)                 | Validates layout constraints and renders the storage section of the Proxmox answer file. |
| [health.py](./src/pve_install_hetzner/health.py)                   | Reads SMART and NVMe device health for the preview. |
| [prepare-rescue.sh](./src/pve_install_hetzner/prepare-rescue.sh)   | Installs the native dependencies for rescue. |
| [hetzner_network.py](./src/pve_install_hetzner/hetzner_network.py) | Reads the rescue uplink and renders the installed network configuration. |
| [first_boot.py](./src/pve_install_hetzner/first_boot.py)           | Applies the host configuration before networking starts on first boot. |
| [pve_boot.py](./src/pve_install_hetzner/pve_boot.py)               | Detects rescue firmware, pins the root pool and checks the bootloaders. |
| [tests](./tests/)                                                  | Exercises the CLI and boot logic and checks the files shipped in the distributions. |
| [release-check.sh](./scripts/release-check.sh)                     | Runs the Python matrix, builds the distributions and tests installation of the wheel. |

## Development standards<a id="development-standards"></a>

Run Ruff and mypy from the checkout root using the settings in
[pyproject.toml](./pyproject.toml).

```sh
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv run --locked mypy src tests
```

For changes to a shell script, run the checks used by the release script.

```sh
for script in scripts/*.sh src/pve_install_hetzner/prepare-rescue.sh; do bash -n "$script"; done
shellcheck scripts/*.sh src/pve_install_hetzner/prepare-rescue.sh
shfmt -i 2 -d scripts/*.sh src/pve_install_hetzner/prepare-rescue.sh
```

## Testing<a id="testing"></a>

### Local tests<a id="local-tests"></a>

Run the unit tests on the development host. Install `sqv` to include the
signed ISO manifest tests. They use a local fixture and require no network.

```sh
uv run --locked pytest
```

To run a single suite, pass its path, for example
`uv run --locked pytest tests/test_firmware.py`. The
[disk tests](./tests/test_disks.py) cover whole-disk eligibility. The
[QEMU tests](./tests/test_qemu.py) cover erase confirmation, hardware changes at
the prompt and timeout cleanup.

On Linux, exercise both gateway designs in disposable network namespaces.
Install iproute2, nftables, radvd, iputils, OpenSSL, curl and util-linux. Enable
unprivileged user namespaces and run:

```sh
uv run --locked python tests/gateway_packets.py
```

For gateway changes, also boot a disposable PVE node. Test the management
address after a second boot. For a firewall gateway, replace the appliance WAN
NIC, check that the replacement receives the transit lease, then stop the
appliance and verify that PVE management still works.

### Test a wheel<a id="wheel-tests"></a>

For an unpublished build, collect the installer and its locked runtime wheels
on the workstation. Choose an empty destination name for the wheelhouse.

```sh
uv build --wheel --out-dir dist
scripts/rescue-wheelhouse.sh dist/pve_install_hetzner-*.whl rescue-wheels
scp -r rescue-wheels root@SERVER_IP:/root/
```

In rescue, install from the copied directory with pipx. With uv, use
`uv tool install --no-index --find-links /root/rescue-wheels` followed by
the path to the installer wheel.

```sh
PIP_NO_INDEX=1 PIP_FIND_LINKS=/root/rescue-wheels PIPX_BIN_DIR=/usr/local/bin \
  pipx install /root/rescue-wheels/pve_install_hetzner-*.whl
pve-install-hetzner --version
```

Run `pve-install-hetzner plan` to exercise the menus and review the disk and
network configuration. The [release check](#releases) verifies the packaged
resources and installs the built wheel offline with both pipx and uv.

### Test disk boots in a VM<a id="vm-boot"></a>

On a prepared KVM host, run the [boot matrix](./tests/boot_matrix.py) as root
with a verified ISO. This example installs ext4 separately for BIOS and UEFI,
then cold-boots each disk image with the ISO detached.

```sh
uv run --locked python tests/boot_matrix.py --iso /root/proxmox-ve.iso --layout ext4
```

Omit `--layout` to exercise every layout. Use `--work-dir` to select a
filesystem with space for the disk images, `--disk-count` to vary the member
count of one layout, or `--firmware uefi --sector-size 4096` for native 4K
sectors. The matrix reverses NIC order on boot and checks the pinned names,
bridges, route and mounted root filesystem. Use `--uplink-bridge` and
`--guest-bridge` to test custom names. The matrix selects the bridges for a VM
and checks guest IPv4 masquerading and IPv6 routing. It verifies key-only root
SSH, direct HTTPS from outside the VM and a loopback-only SPICE listener. Repeat
with `--web-access ssh-tunnel` to check that HTTPS works on loopback and refuses
external connections. With `--web-access allowlist`, the guest exercises the web
UI and API from allowed and denied IPv4 and IPv6 sources and tests an SSH tunnel
from a denied web source. For ZFS, it runs `proxmox-boot-tool refresh` and
checks the pool GUID on each disk's EFI System Partition.

For firmware changes, test both overrides. Start rescue in BIOS mode and install
for UEFI, then reverse the modes. Use fresh EFI variables to exercise the
fallback loader. To test a degraded mirror, boot a disposable VM with only one
member attached and repeat with the other. If a second pool named `rpool` is
present, check that the imported root pool has the intended GUID.

To test first-boot recovery, have the hook query an absent pool once in a
disposable ZFS guest. Connect over SSH, check the journal for
`proxmox-first-boot-network-pre.service` and confirm
`/var/lib/proxmox-first-boot/pending-first-boot-setup` still exists. Correct the
query and restart the service. Check that the marker clears and refreshed boot
entries select the intended pool.

### Test a rescue installation<a id="rescue-installation-test"></a>

**Installation erases the selected disks.** Install the wheel on a disposable
Hetzner server and follow [From rescue to first login](./README.md#quick-start).
Match the serial numbers and target firmware in `plan` to the intended disks.

Use disposable file-backed NBD disks to test the installed CLI while the host
stays in rescue. For the erase guard, checksum the first MiB of each disk, enter
an incorrect `ERASE` phrase during an interactive install and verify that the
checksums stay unchanged. For an unattended install, use a complete answer file
referencing the root credential file or pipe and pass `--unattended`.

For a physical boot, select the installed disk in the firmware menu. For a ZFS
mirror, select each member in turn. After each boot, log in with the supplied
SSH key. Check the root filesystem with `findmnt /` and failed services with
`systemctl --failed`. For ZFS, verify the pool members with
`zpool status -P rpool`. For LVM, check the backing disk with
`lvs -o lv_name,devices`. On a UEFI mirror, match the partition shown by
`bootctl status` to the disk's `PARTUUID`.
If a disk is missing from the menu, follow the
[UEFI boot entry instructions](./README.md#missing-uefi-entries).

## Development workflow<a id="development-workflow"></a>

Add a regression test for the behavior you change. Use the
[first-boot tests](./tests/test_first_boot.py) for hook failures and retries.
When adding packaged files, update the
[distribution contents check](./tests/check_artifacts.py) and
[test the wheel](#wheel-tests).

Before exposing a new layout in the CLI, install and cold-boot it under both
BIOS and UEFI. Include the ISO, rescue and target firmware, disk count and
order, root filesystem and SSH result in the change description. For a mirror,
state which disks were attached during each boot.

## Releases<a id="releases"></a><a id="validate-and-release"></a>

`pve-install-hetzner` follows Semantic Versioning. Each release has three
outputs.

- An annotated Git tag `vX.Y.Z` on the tested commit.
- A source distribution and a wheel on PyPI.
- A GitHub release with the changelog notes, both distributions and their
  SHA-256 manifest (`artifacts.json`).

Use one Bash session on a clean `main` checkout with the
[release prerequisites](#prerequisites) installed. Check that
`git remote get-url --push origin` points to the GitHub repository
`foundata/proxmox-pve-installer-hetzner`. If the checkout has no remote yet, add
it with
`git remote add origin git@github.com:foundata/proxmox-pve-installer-hetzner.git`.
You need Git push access, a `gh auth status` login that can create releases
there, and a PyPI token that can publish `pve-install-hetzner`.

1. **Prepare the version and release notes.** Review the user-facing entries in
   `CHANGELOG.md` under `[Unreleased]`. The following commands update the
   package version in `pyproject.toml` and `uv.lock` and date the changelog
   section.

   ```bash
   read -rp 'Release version (X.Y.Z): ' version
   uv run --locked release version bump "${version}"
   uv run --locked release changelog release "${version}"
   git diff -- pyproject.toml uv.lock CHANGELOG.md
   ```

   If the diff contains the intended release changes, commit it.

   ```bash
   git add -- pyproject.toml uv.lock CHANGELOG.md
   git commit -m "release: prepare ${version}"
   ```

2. **Test the commit and retain its distributions.** Run the release check with
   a new output directory outside the checkout.

   ```bash
   revision=$(git rev-parse HEAD)
   artifact_dir="../dist-${version}-${revision}"
   manifest="${artifact_dir}/artifacts.json"
   ./scripts/release-check.sh "${artifact_dir}"
   ```

   The locked `release` command checks the version, lockfile and changelog. The
   project script runs lint, type and shell checks and the Python test matrix,
   builds both distributions and installs the exact wheel with pipx and uv.
   Continue once it prints `Verified distributions and manifest`. Keep all
   three files together through publication and recovery. If the source
   changes, repeat this step from the new commit.

3. **Tag and push the tested commit.** The manifest binds the tag to the
   revision and version that produced the files.

   ```bash
   uv run --locked release tag create "${version}" --revision "${revision}" \
     --manifest "${manifest}" --remote origin
   uv run --locked release push "${version}" --remote origin
   ```

   On the first publication, also push the historical tags linked from the
   README and changelog.

   ```bash
   git push origin refs/tags/v0.1.0 refs/tags/v1.0.0
   ```

4. **Upload the tested files to PyPI.** Supply the token as `UV_PUBLISH_TOKEN`
   in the command's environment. The manifest selects the wheel and source
   distribution and verifies their hashes before upload.

   ```bash
   uv run --locked release publish "${manifest}"
   ```

5. **Create the GitHub release and verify publication.** Once PyPI serves both
   files, attach the same distributions and manifest to the GitHub release.
   Verification checks the PyPI file hashes, installs the published package in
   isolation and checks the latest GitHub release.

   ```bash
   uv run --locked release forge release-create "${version}" --manifest "${manifest}"
   uv run --locked release verify "${manifest}"
   ```

### Resume an interrupted release<a id="resume-an-interrupted-release"></a>

From the repository root, check the retained files and see which steps have
completed. In a new Bash session, set `version` to the intended release and
`manifest` to the path of its original `artifacts.json` first.

```bash
uv run --locked release artifacts verify "${manifest}"
uv run --locked release status "${version}" --manifest "${manifest}" --remote origin
```

If a service is unreachable, check again once it responds. Add `--offline` to
the status command to check only local state. A publication command's
`--dry-run` can still contact the remote.

- **Before publication**, if a tag points to the wrong revision, first confirm
  PyPI has no file for this version and GitHub has no release for the tag.
  Then `uv run --locked release tag delete "${version}" --remote origin` removes
  the local and remote tag. Commit the correction and repeat from step 2.
- **After an interrupted PyPI upload**, compare the filename and SHA-256 of
  each file already on PyPI with the original manifest. If only part of the
  set is present and every published file matches, supply `UV_PUBLISH_TOKEN`
  again and let uv skip the matching files.

  ```bash
  UV_PUBLISH_CHECK_URL=https://pypi.org/simple \
    uv run --locked release publish "${manifest}"
  ```

  If PyPI already serves the full matching set, continue with the GitHub
  release or final verification in step 5.
- **If published content needs correction**, keep the existing tag, manifest
  and artifacts and prepare a new patch version.

## Troubleshooting<a id="troubleshooting"></a>

- **The key-handling test fails to start `ssh-keygen`.** Check that the OpenSSH
  client tools are on the development host's `PATH`, then rerun
  `uv run --locked pytest tests/test_packaged_cli.py`.
- **The release check stops before pytest.** Run `git status --short` and
  `uv run --locked release version check`. The check requires a clean checkout
  and a dated changelog section matching the package version. For day-to-day
  development, run the [local tests](#local-tests) directly.
- **An installed server fails to boot or accept SSH.** Use the
  [server recovery instructions](./README.md#troubleshooting) to inspect its
  serial log, network and firmware entries.
