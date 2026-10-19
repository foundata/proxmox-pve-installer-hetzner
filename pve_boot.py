# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Select the installed root pool even when another drive contains an rpool."""

import json
import subprocess
from pathlib import Path


def detect_rescue_firmware(efi=Path("/sys/firmware/efi")):
    if not efi.is_dir():
        return "bios", "Not observable from legacy BIOS"
    variable = efi / "efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
    try:
        # efivarfs prefixes the one-byte value with four bytes of attributes.
        value = variable.read_bytes()[4:]
    except OSError:
        return "uefi", "unknown"
    return "uefi", {b"\x00": "disabled", b"\x01": "enabled"}.get(value, "unknown")


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def pin_root_pool(disks, target_firmware):
    members = []
    for disk in disks:
        subprocess.run(["blockdev", "--rereadpt", disk], check=True)
        subprocess.run(["udevadm", "settle", "--timeout=30"], check=True)
        tree = json.loads(output("lsblk", "-Jpo", "NAME,PARTN", disk))
        parts = {p["partn"]: p["name"] for p in tree["blockdevices"][0]["children"]}
        guid = output("blkid", "-p", "-s", "UUID", "-o", "value", parts[3])
        if (
            not guid.isdecimal()
            or output("blkid", "-p", "-s", "TYPE", "-o", "value", parts[3])
            != "zfs_member"
        ):
            raise ValueError(f"expected a ZFS member on partition 3 of {disk}")
        members.append((parts[2], guid))
    if members[0][1] != members[1][1]:
        raise ValueError("installed disks do not belong to the same root pool")

    pattern = (
        "::/loader/entries/proxmox-*.conf"
        if target_firmware == "uefi"
        else "::/grub/grub.cfg"
    )
    for esp, guid in members:
        entries = output("mdir", "-b", "-i", esp, pattern).splitlines()
        if not entries:
            raise ValueError(f"missing boot entries on {esp}")
        for entry in entries:
            cmd = ["mtype", "-i", esp, entry]
            content = subprocess.check_output(cmd)
            old = b"root=ZFS=rpool/ROOT/"
            new = f"root=ZFS={guid}/ROOT/".encode()
            updated = content.replace(old, new)
            if new not in updated:
                raise ValueError(f"missing ZFS root argument in {esp} {entry}")
            if updated != content:
                subprocess.run(
                    ["mcopy", "-o", "-i", esp, "-", entry], input=updated, check=True
                )
            if subprocess.check_output(cmd) != updated:
                raise ValueError(f"failed to verify boot entry in {esp} {entry}")
    print(f"Both boot partitions select ZFS pool {members[0][1]}.")
