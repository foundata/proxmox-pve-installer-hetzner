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

uv run --locked release config check
version=$(uv run --locked release version check)

artifacts=$(realpath -m -- "$1")
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

uv run --locked ruff format --check src tests
uv run --locked ruff check src tests
uv run --locked mypy src tests
for script in scripts/*.sh src/pve_install_hetzner/prepare-rescue.sh; do
  bash -n "$script"
  shellcheck "$script"
  shfmt -i 2 -d "$script"
done
for py in 3.12 3.13 3.14; do
  uv run --locked --isolated --python "$py" pytest -q
done
uv run --locked release build --out "$artifacts" --expect "$version"
uv run --locked release artifacts verify "$artifacts/artifacts.json"
uv run --locked python tests/check_artifacts.py "$artifacts"

wheels=("$artifacts"/*.whl)
scripts/rescue-wheelhouse.sh "${wheels[0]}" "$scratch/wheelhouse"
cd "$scratch"
export PIPX_HOME="$scratch/pipx" PIPX_BIN_DIR="$scratch/pipx-bin" PIPX_MAN_DIR="$scratch/pipx-man"
export UV_TOOL_DIR="$scratch/uv-tools" UV_TOOL_BIN_DIR="$scratch/uv-bin"
PIP_NO_INDEX=1 PIP_FIND_LINKS="$scratch/wheelhouse" pipx install --python "$(uv python find 3.13)" "${wheels[0]}"
uv tool install --python 3.13 --no-index --find-links "$scratch/wheelhouse" "${wheels[0]}"
for bin in "$PIPX_BIN_DIR" "$UV_TOOL_BIN_DIR"; do
  tool="$bin/pve-install-hetzner"
  [[ $("$tool" --version) == "pve-install-hetzner $version" ]]
  [[ $("$tool" --help) == *"{plan,install}"* ]]
  for command in plan install; do
    "$tool" "$command" --help >/dev/null
  done
done
printf 'Verified distributions and manifest in %s\n' "$artifacts"
