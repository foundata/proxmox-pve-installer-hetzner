# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Validate the selected disks and render Proxmox native storage settings."""

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .cli import TargetDisk

DEFAULT_LAYOUT = "zfs-mirror"
LAYOUTS = {
    "zfs-mirror": "ZFS mirror",
    "zfs-single": "Single-disk ZFS",
    "ext4": "ext4 on LVM",
    "xfs": "XFS on LVM",
    "zfs-stripe": "ZFS stripe",
    "zfs-raid10": "ZFS striped mirrors (RAID10)",
    "zfs-raidz1": "ZFS RAIDZ-1",
    "zfs-raidz2": "ZFS RAIDZ-2",
    "zfs-raidz3": "ZFS RAIDZ-3",
}

# Single-disk ZFS is the native installer's single-device RAID0 configuration.
ZFS_RAID = {
    "zfs-mirror": "raid1",
    "zfs-single": "raid0",
    "zfs-stripe": "raid0",
    "zfs-raid10": "raid10",
    "zfs-raidz1": "raidz-1",
    "zfs-raidz2": "raidz-2",
    "zfs-raidz3": "raidz-3",
}


def validate_disk_count(layout: str, count: int) -> None:
    """Enforce explicit layout choices and native Proxmox disk counts."""
    if layout not in LAYOUTS:
        raise ValueError(f"unknown storage layout: {layout}")
    if layout in ("ext4", "xfs", "zfs-single"):
        if count != 1:
            raise ValueError(f"{LAYOUTS[layout]} requires exactly one disk")
        return
    minimum = {"zfs-raid10": 4, "zfs-raidz1": 3, "zfs-raidz2": 4, "zfs-raidz3": 5}
    required = minimum.get(layout, 2)
    if count < required:
        raise ValueError(f"{LAYOUTS[layout]} requires at least {required} disks")
    if layout == "zfs-raid10":
        if count % 2:
            raise ValueError("ZFS RAID10 requires an even number of disks")
        # Proxmox builds vdevs in /sys/block glob order. vdaa sorts before vdb.
        if count > 26:
            raise ValueError(
                "RAID10 supports up to 26 disks to preserve the requested mirror pairs"
            )


def validate_layout(
    layout: str, disks: list["TargetDisk"], target_firmware: str
) -> None:
    """Check device identity, sectors and the installer's vdev size constraints."""
    validate_disk_count(layout, len(disks))
    if len({disk for disk, _ in disks}) != len(disks):
        raise ValueError("choose different whole disks for each layout member")
    sectors = {node["log-sec"] for _, node in disks}
    if len(sectors) != 1:
        raise ValueError("the selected disks must have matching logical sector sizes")
    if target_firmware == "bios" and 4096 in sectors:
        raise ValueError("Proxmox requires UEFI for native 4K-sector boot disks")
    if layout == "zfs-mirror" or layout.startswith("zfs-raidz"):
        groups = [disks]
    elif layout == "zfs-raid10":
        groups = [disks[i : i + 2] for i in range(0, len(disks), 2)]
    else:
        return
    for group in groups:
        reference, first = group[0]
        for disk, node in group[1:]:
            if abs(first["size"] - node["size"]) * 10 > first["size"]:
                raise ValueError(
                    f"disk {disk} must be within 10% of {reference} in size"
                )


def virtio_disk_name(index: int) -> str:
    """Return the Linux virtio-blk name in attachment order."""
    suffix = ""
    while index >= 0:
        index, digit = divmod(index, 26)
        suffix = chr(ord("a") + digit) + suffix
        index -= 1
    return "vd" + suffix


def disk_setup(layout: str, disk_count: int) -> str:
    """Render the entire disk-setup table, with one name per attached disk."""
    validate_disk_count(layout, disk_count)
    names = [virtio_disk_name(index) for index in range(disk_count)]
    lines = ["[disk-setup]"]
    if layout in ZFS_RAID:
        lines += [
            'filesystem = "zfs"',
            f'zfs.raid = "{ZFS_RAID[layout]}"',
            "zfs.ashift = 12",
        ]
    else:
        lines += [f'filesystem = "{layout}"']
    lines.append(f"disk-list = {json.dumps(names)}")
    return "\n".join(lines) + "\n"
