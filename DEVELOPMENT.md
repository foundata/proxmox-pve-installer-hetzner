# Development and releases

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

The repository is `proxmox-pve-installer-hetzner`. The PyPI distribution and
the installed command are both `pve-install-hetzner`. Tag `v1.0.0` identifies
the final standalone `pve-install` script. The CLI uses the Python standard
library. Native tools such as QEMU, mtools and the Proxmox installer
assistant are installed separately by the `prepare` command in rescue.

See the [contribution guide](./CONTRIBUTING.md) for issue reporting and
submission requirements.

## Work from a checkout

Use uv with a supported Python from [pyproject.toml](./pyproject.toml).
The development dependencies are locked in `uv.lock`.

```sh
uv sync --locked
uv run --locked pve-install-hetzner --help
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv run --locked mypy src tests
uv run --locked pytest
```

To try an unpublished wheel, run `uv build` and install the resulting
`dist/pve_install_hetzner-*.whl` by its full path using `pipx install` or
`uv tool install`. Run `pve-install-hetzner --version` outside the checkout. Use
a disposable host that meets the README's rescue requirements for a full
installation test. Choose two expendable disks, run the README's plan, prepare
and install commands, then boot from the resulting mirror and log in with the
supplied SSH key.

## Validate and release

The maintainer prepares the changelog and tags the tested commit when a
release is ready. During development, use the checkout checks above and
`uv build` to test an unpublished wheel.

Once the release version and its dated changelog section are committed, run
the local check from that clean checkout. It requires Git, uv, pipx,
ssh-keygen, ShellCheck and shfmt. Install the test interpreters with
`uv python install 3.12 3.13 3.14`. Supply a new output directory:

```sh
./scripts/release-check.sh ../pve-install-hetzner-check
```

The check tests the supported Python versions, validates the shell scripts, and
builds the source archive and wheel from the committed revision using foundata's
`releasing` tool. It installs the wheel with both pipx and uv. The output
directory contains the distributions and their SHA-256 manifest for the
maintainer.
