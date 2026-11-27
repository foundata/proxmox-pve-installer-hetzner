#!/usr/bin/env bash
# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

# Collect the project's wheel and hash-checked runtime wheels for offline rescue.
set -euo pipefail
if [[ $# != 2 || ! -f $1 || $1 != *.whl || -e $2 ]]; then
  echo "Usage: $0 PROJECT_WHEEL NEW_DIRECTORY" >&2
  exit 2
fi
wheel=$(realpath -- "$1")
destination=$(realpath -m -- "$2")
scratch=$(mktemp -d -- "$(dirname -- "$destination")/.rescue-wheels.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
uv export --locked --no-dev --no-emit-project --output-file "$scratch/requirements.txt" >/dev/null
mkdir "$scratch/wheels"
uvx --from pip pip download --platform any --only-binary=:all: --no-deps --require-hashes \
  --requirement "$scratch/requirements.txt" --dest "$scratch/wheels"
cp -- "$wheel" "$scratch/wheels/"
mv -T -- "$scratch/wheels" "$destination"
