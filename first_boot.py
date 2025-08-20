# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Apply the rescue network settings before the installed node starts networking."""

import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile


def configure():
    # The physical machine can assign the NIC a different name from QEMU.
    state = Path("/var/lib/pve-rescue-network")
    settings = json.loads((state / "settings.json").read_text(encoding="utf-8"))
    sysfs = Path("/sys/class/net")
    (uplink,) = [
        dev.name
        for dev in sysfs.iterdir()
        if (dev / "device").exists()
        and (dev / "address").read_text().strip() == settings["mac"]
    ]
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", uplink):
        raise ValueError("invalid uplink interface name")
    files = settings["files"]
    files["/etc/network/interfaces"] = files["/etc/network/interfaces"].replace(
        "uplink0", uplink
    )
    for filename, content in files.items():
        path = Path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as tmp:
            tmp.write(content)
            os.fchmod(tmp.fileno(), 0o644)
        os.replace(tmp.name, path)

    if "/etc/apt/sources.list.d/pve-rescue.list" in files:
        for name in ("pve-enterprise.list", "ceph.list"):
            path = Path("/etc/apt/sources.list.d") / name
            if path.exists() and "enterprise.proxmox.com" in path.read_text():
                path.rename(path.with_suffix(".list.disabled"))
    subprocess.run(["sysctl", "-p", "/etc/sysctl.d/90-pve-guest-routing.conf"], check=True)
    (state / "configured").touch()


if __name__ == "__main__":
    configure()
