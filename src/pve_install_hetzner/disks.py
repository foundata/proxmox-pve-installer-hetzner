# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Discover writable whole disks and record the identities reviewed in rescue."""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import NotRequired, TypedDict

GIB = 1024**3

# Column names and units come from lsblk -bJ.
DiskNode = TypedDict(
    "DiskNode",
    {
        "name": str,
        "type": str,
        "size": int,
        "ro": bool,
        "model": str | None,
        "serial": str | None,
        "wwn": str | None,
        "diskseq": int,
        "log-sec": int,
        "phy-sec": int,
        "mountpoints": list[str | None],
        "children": NotRequired[list["DiskNode"]],
    },
)
type TargetDisk = tuple[Path, DiskNode]


def output(*args: str | Path) -> str:
    """Return the stripped text output of an inventory command."""
    return subprocess.check_output(args, text=True, timeout=30).strip()


def inspect_disk(arg: str) -> TargetDisk:
    """Resolve a disk identifier and reject occupied or unsuitable devices."""
    disk = Path(arg).resolve(strict=True)
    if not disk.is_block_device() or not re.fullmatch(
        r"/dev/[a-zA-Z0-9_-]+", str(disk)
    ):
        raise ValueError(f"{disk} must be a whole block device")
    columns = "NAME,TYPE,SIZE,RO,MODEL,SERIAL,WWN,LOG-SEC,PHY-SEC,MOUNTPOINTS"
    tree = json.loads(output("lsblk", "-bJ", "-o", columns, disk))
    nodes: list[DiskNode] = tree["blockdevices"]
    (node,) = nodes
    if node["type"] != "disk" or node["ro"] or node["size"] < 16 * GIB:
        raise ValueError(f"{disk} must be a writable whole disk of at least 16 GiB")
    for part in [node, *node.get("children", [])]:
        holders = Path("/sys/class/block") / part["name"] / "holders"
        if (
            any(part["mountpoints"] or [])
            or any(holders.iterdir())
            or part["type"] not in ("disk", "part")
        ):
            raise ValueError(f"{disk} has a mounted or active device: {part['name']}")
    # Linux rejects exclusive opens for mounted partitions, swap and other
    # block-layer claims, including mounts hidden in other namespaces.
    os.close(os.open(disk, os.O_RDONLY | os.O_EXCL))
    node["diskseq"] = int(
        (Path("/sys/class/block") / disk.name / "diskseq").read_text()
    )
    return disk, node


def target_disks(args: list[str]) -> list[TargetDisk]:
    """Resolve every choice afresh, including symlinks under /dev/disk/by-id."""
    return [inspect_disk(arg) for arg in args]


def disk_inventory() -> list[tuple[str, str]]:
    """List whole disks for manual selection, preferring persistent identifiers."""
    aliases: dict[Path, Path] = {}
    for alias in sorted(Path("/dev/disk/by-id").glob("*")):
        aliases.setdefault(alias.resolve(), alias)
    nodes = json.loads(output("lsblk", "-bdJ", "-o", "NAME,TYPE,SIZE,MODEL,SERIAL,RO"))
    choices = []
    for node in nodes["blockdevices"]:
        if node["type"] != "disk" or node["ro"]:
            continue
        path = Path("/dev") / node["name"]
        choices.append(
            (
                str(aliases.get(path, path)),
                f"{path}  {node['model'] or '?'}  serial {node['serial'] or '?'}  {node['size'] / GIB:.1f} GiB",
            )
        )
    return choices
