# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Embedded by pve-install into the native Proxmox pre-network hook."""

import os
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile


def configure(files):
    # Keep selecting this pool when a kernel update regenerates the boot entries.
    guid = subprocess.check_output(
        ["zpool", "get", "-H", "-o", "value", "guid", "rpool"], text=True
    ).strip()
    if not guid.isdecimal():
        raise ValueError("unexpected root pool GUID")
    for name in ("/etc/kernel/cmdline", "/etc/default/grub.d/zfs.cfg"):
        path = Path(name)
        if path.exists():
            files[name] = path.read_text().replace(
                "root=ZFS=rpool/ROOT/", f"root=ZFS={guid}/ROOT/"
            )

    for filename, content in files.items():
        path = Path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
            tmp.write(content)
            os.fchmod(tmp.fileno(), 0o644)
        os.replace(tmp.name, path)

    # systemd-sysctl can run before the first-boot hook.
    subprocess.run(
        ["sysctl", "-p", "/etc/sysctl.d/90-pve-guest-routing.conf"], check=True
    )
    subprocess.run(
        [
            "systemctl",
            "mask",
            "--now",
            "--no-block",
            "rpcbind.socket",
            "rpcbind.service",
        ],
        check=True,
    )

    if "/etc/apt/sources.list.d/proxmox.sources" in files:
        for name in ("pve-enterprise.sources", "ceph.sources"):
            path = Path("/etc/apt/sources.list.d") / name
            if path.exists() and "enterprise.proxmox.com" in path.read_text():
                path.rename(path.with_suffix(".sources.disabled"))
