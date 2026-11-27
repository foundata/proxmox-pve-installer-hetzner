#!/usr/bin/env bash
# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

# Install the build tools in Hetzner's temporary rescue environment.
set -euo pipefail
# shellcheck source=/dev/null
source /etc/os-release
if [[ $EUID != 0 || ${VERSION_CODENAME:-} != trixie || $(uname -m) != x86_64 ||
! -d /root/.oldroot/nfs || ! -c /dev/kvm ]]; then
  echo 'Requires root in the amd64 Hetzner Debian 13 rescue system with KVM.' >&2
  exit 1
fi

key=$(mktemp)
trap 'rm -f "$key"' EXIT
curl --fail --silent --show-error --location --proto '=https' \
  https://enterprise.proxmox.com/debian/proxmox-release-trixie.gpg -o "$key"
echo "1bcd2d5bab556076c9ea756a84fe2b7445b13f4ef6e97b2e412b68778377ba6d  $key" | sha256sum -c -
install -Dm644 "$key" /etc/apt/keyrings/pve-rescue.gpg
cat >/etc/apt/sources.list.d/pve-rescue.sources <<'EOF'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /etc/apt/keyrings/pve-rescue.gpg
EOF
export DEBIAN_FRONTEND=noninteractive
apt-get update -o APT::Update::Error-Mode=any
apt-get install -y --no-install-recommends proxmox-auto-install-assistant xorriso \
  qemu-system-x86 ovmf openssl openssh-client mtools fdisk grub-common
