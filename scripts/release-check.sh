#!/usr/bin/env bash
# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

# Run from the repository root. Keep the tested artifacts for the maintainer.
set -euo pipefail

if [[ $# != 1 ]]; then
  echo "Usage: $0 NEW_ARTIFACT_DIRECTORY" >&2
  exit 2
fi
if [[ -n $(git status --porcelain) ]]; then
  echo "Commit the files to test so the checks and artifacts use the same revision." >&2
  exit 1
fi
artifacts=$(realpath -m -- "$1")
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

uv run --locked ruff format --check src tests
uv run --locked ruff check src tests
uv run --locked mypy src tests
for script in scripts/release-check.sh src/pve_install_hetzner/prepare-rescue.sh; do
  bash -n "$script"
  shellcheck "$script"
  shfmt -i 2 -d "$script"
done
for py in 3.12 3.13 3.14; do
  uv run --locked --isolated --python "$py" pytest -q
done
uv run --locked release config check
uv run --locked release changelog check
uv run --locked release build --out "$artifacts"
uv run --locked release artifacts verify "$artifacts/artifacts.json"
uv run --locked python tests/check_artifacts.py "$artifacts"
version=$(uv run --locked python -c 'from importlib.metadata import version; print(version("pve-install-hetzner"))')

cd "$scratch"
wheels=("$artifacts"/*.whl)
export PIPX_HOME="$scratch/pipx" PIPX_BIN_DIR="$scratch/pipx-bin" PIPX_MAN_DIR="$scratch/pipx-man"
export UV_TOOL_DIR="$scratch/uv-tools" UV_TOOL_BIN_DIR="$scratch/uv-bin"
pipx install --python "$(uv python find 3.13)" "${wheels[0]}"
uv tool install --python 3.13 --no-index "${wheels[0]}"
for bin in "$PIPX_BIN_DIR" "$UV_TOOL_BIN_DIR"; do
  tool="$bin/pve-install-hetzner"
  [[ $("$tool" --version) == "pve-install-hetzner $version" ]]
  for command in plan prepare install; do
    "$tool" "$command" --help >/dev/null
  done
done
printf 'Verified distributions and manifest in %s\n' "$artifacts"
