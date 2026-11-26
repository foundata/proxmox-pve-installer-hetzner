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

### Changed

- Package the standalone Hetzner rescue installer as the Python application
  `pve-install-hetzner`. Install it with pipx or uv and supply a TOML answer
  file to `plan` or `install`.

### Added

- Run `prepare` to install native rescue tools. Set `access.ssh-public-key`
  to use an inline public key.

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

[Unreleased]: https://github.com/foundata/proxmox-pve-installer-hetzner/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/foundata/proxmox-pve-installer-hetzner/compare/v0.1.0...v1.0.0
[0.1.0]: https://github.com/foundata/proxmox-pve-installer-hetzner/tree/v0.1.0
