#!/usr/bin/env bash
# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

# Install the tools needed to prepare and boot the unattended ISO in rescue.
set -euo pipefail
# shellcheck source=/dev/null
source /etc/os-release
if [[ $EUID != 0 || ${ID:-} != debian || ${VERSION_CODENAME:-} != bookworm ||
    $(uname -m) != x86_64 || ! -d /root/.oldroot/nfs || ! -c /dev/kvm ]]; then
    echo 'Requires root in amd64 Hetzner Debian bookworm rescue with KVM.' >&2
    exit 1
fi
export DEBIAN_FRONTEND=noninteractive
apt-get update -o APT::Update::Error-Mode=any
apt-get install -y --no-install-recommends curl ca-certificates dpkg xorriso \
    qemu-system-x86 seabios ovmf openssh-client
