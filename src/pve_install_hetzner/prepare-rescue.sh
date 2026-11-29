#!/usr/bin/env bash
# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

# Install the requested packages in Hetzner's temporary rescue environment.
set -euo pipefail
# The CLI signals Bash alone. Finish the active command before leaving the script.
trap 'exit 143' TERM
# shellcheck source=/dev/null
source /etc/os-release
if [[ $EUID != 0 || ${VERSION_CODENAME:-} != trixie || $(uname -m) != x86_64 ||
! -d /root/.oldroot/nfs || ! -c /dev/kvm ]]; then
  echo 'Requires root in the amd64 Hetzner Debian 13 rescue system with KVM.' >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt_options=(-o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 -o Acquire::Retries=2)
if (($# == 0)); then exit 0; fi
if [[ " $* " == *" proxmox-auto-install-assistant "* ]]; then
  if ! command -v curl >/dev/null; then
    apt-get "${apt_options[@]}" update -o APT::Update::Error-Mode=any
    apt-get "${apt_options[@]}" install -y --no-install-recommends curl
  fi
  key=$(mktemp)
  trap 'rm -f "$key"' EXIT
  curl --fail --silent --show-error --location --proto '=https' --connect-timeout 15 --max-time 120 \
    https://enterprise.proxmox.com/debian/proxmox-release-trixie.gpg -o "$key"
  read -r expected <"$(dirname -- "$0")/trixie-key.sha256"
  echo "$expected  $key" | sha256sum -c -
  install -Dm644 "$key" /etc/apt/keyrings/pve-rescue.gpg
  cat >/etc/apt/sources.list.d/pve-rescue.sources <<'EOF'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /etc/apt/keyrings/pve-rescue.gpg
EOF
fi
apt-get "${apt_options[@]}" update -o APT::Update::Error-Mode=any
apt-get "${apt_options[@]}" install -y --no-install-recommends -- "$@"
