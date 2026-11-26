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

## [1.0.0]

- All functionality and files.

[Unreleased]: https://github.com/foundata/proxmox-pve-installer-hetzner/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/foundata/proxmox-pve-installer-hetzner/tree/v1.0.0
