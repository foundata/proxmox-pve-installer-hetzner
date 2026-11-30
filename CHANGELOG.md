# Changelog

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

Notable, user-facing changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).


## [Unreleased]

- Nothing worth mentioning right now.

## [3.0.1] - 2026-11-30

### Changed

- Always include SSH tunnel instructions after installation, including when
  direct HTTPS access is enabled.
- Show reported NVMe endurance usage during disk review, including values
  below the 100% warning threshold.

### Fixed

- Select a first-login HTTPS address that matches the web allowlist's IP
  families with either network design. Use SSH when no matching address exists.

## [3.0.0] - 2026-11-29

### Added

- Choose a Proxmox VE build in the wizard or with `installation.pve-version`.
  The default, `"latest"`, follows the newest bundled ISO. You can also select a
  newer stable build in the same major series using Proxmox's signed checksums.
- Choose a flat PVE gateway or a firewall VM gateway in the wizard and schema 3
  answer files. The firewall gateway includes a dedicated WAN lease and an
  isolated workload VNet.
- Choose host-only IPv6, routed guest IPv6 or IPv4-only networking. The flat
  gateway supports SLAAC and persistent nftables rules for publishing guest
  services.

### Changed

- The install review now selects **Continue installation** by default. Erase
  confirmation is the final prompt, before the ISO download and preparation.
- New installs use `hetzwan0` for the uplink bridge and `192.168.200.0/24` for
  flat guest networks. Schemas 1 and 2 retain their network defaults.
- Answer files now require a top-level `schema-version`. Add
  `schema-version = 1` to previously unversioned files to keep their settings.

### Fixed

- A mistyped erase confirmation now repeats the prompt and keeps the reviewed
  settings. Press Ctrl+C to cancel.

## [2.1.1] - 2026-11-28

### Fixed

- Accept underscores in public and private bridge names, such as `wan_hetz01`.

## [2.1.0] - 2026-11-28

### Added

- Choose the public and private bridge names in the wizard or a schema 2
  answer file with `network.uplink-bridge` and `network.guest-bridge`.
- Set `PVE_INSTALL_HETZNER_ISO_BASE_URL` to download official ISOs from an
  HTTPS mirror. The installation plan shows the selected URL.

### Changed

- Show asterisks when entering and confirming the root password in the wizard.
  On basic terminals, the prompts explain that input is hidden.
- New installations default to `wanbr01` for the public uplink and `vmbr0` for
  private guests. Schema 1 and unversioned answer files keep public `vmbr0`
  and private `vmbr1` when reused.

## [2.0.0] - 2026-11-27

### Changed

- Package the standalone Hetzner rescue installer as the Python application
  `pve-install-hetzner`. Install it with pipx or uv and supply a TOML answer
  file to `plan` or `install`.
- Open the web interface directly on port 8006 by default. Choose SSH tunnel
  access or restrict HTTPS to administration addresses with an allowlist.
- Pin the installed public uplink to `nic0` by default. Set
  `network.uplink-name` to choose its name and `network.nic-pins` to name
  additional physical ports.
- Check local ISO compatibility during the preview. The 9.0-1 ISO predates the
  required installer support for interface-name pinning.

### Added

- Start the terminal guide with `pve-install-hetzner`, or load a partial TOML
  answer file. Use arrow keys to edit settings and Space to select disks in
  order. Review routing and the root SSH key fingerprint, then save the node
  settings with `plan --save-answer-file`.
- Choose single-disk ZFS, a mirror, a stripe, RAID10, RAIDZ-1/2/3, or a
  single-disk ext4 or XFS root on LVM. ZFS mirror remains the default.
- Preview disk health and physical network ports before installation.
- Use `--unattended` with explicit disks and a root password or password hash
  supplied through a file or pipe.
- Install missing tools in live rescue as needed for `plan` and `install`. Use
  `access.ssh-public-key` to supply a public key directly.

### Fixed

- Keep host networking and remote access available when first-boot ZFS
  configuration needs attention.
- Validate the kernel, initramfs and root device in the default GRUB entry on
  ext4 and XFS installations.
- Preserve drive-health warnings from incomplete SMART reports.
- Keep entered settings when correcting network conflicts in the terminal
  guide.
- Show the serial log path when the installer times out.

## [1.0.0] - 2026-11-26

### Added

- Choose BIOS or UEFI for the disks independently of how rescue booted.
- Verify the bootloader on both mirror disks before reporting installation
  success.
- Recognize local Proxmox VE 9.0-1, 9.1-1 and 9.2-1 ISOs by SHA-256 checksum.

### Changed

- Run the installer from Debian 13 rescue and install Proxmox VE 9.3-1 by
  default.

### Fixed

- Boot the intended ZFS mirror when another disk also has a pool named `rpool`.

## [0.1.0] - 2024-05-06

- All functionality and files.

[Unreleased]: https://github.com/foundata/proxmox-pve-installer-hetzner/compare/v3.0.1...HEAD
[3.0.1]: https://github.com/foundata/proxmox-pve-installer-hetzner/releases/tag/v3.0.1
[3.0.0]: https://github.com/foundata/proxmox-pve-installer-hetzner/releases/tag/v3.0.0
[2.1.1]: https://github.com/foundata/proxmox-pve-installer-hetzner/releases/tag/v2.1.1
[2.1.0]: https://github.com/foundata/proxmox-pve-installer-hetzner/releases/tag/v2.1.0
[2.0.0]: https://github.com/foundata/proxmox-pve-installer-hetzner/releases/tag/v2.0.0
[1.0.0]: https://github.com/foundata/proxmox-pve-installer-hetzner/compare/v0.1.0...v1.0.0
[0.1.0]: https://github.com/foundata/proxmox-pve-installer-hetzner/tree/v0.1.0
