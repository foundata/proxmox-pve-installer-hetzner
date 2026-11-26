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

`pve-install-hetzner` follows Semantic Versioning. Each release has three
outputs.

- An annotated Git tag `vX.Y.Z` on the tested commit.
- A source distribution and a wheel on PyPI.
- A GitHub release with the changelog notes, both distributions and their
  SHA-256 manifest (`artifacts.json`).

Use one Bash session on a clean `main` checkout. Local checks require Git, uv,
pipx, ssh-keygen, ShellCheck and shfmt. Install the test interpreters with
`uv python install 3.12 3.13 3.14`. For publication,
`git remote get-url --push origin` must point to the GitHub repository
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

### Resume an interrupted release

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
