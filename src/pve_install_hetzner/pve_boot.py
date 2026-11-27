# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Verify the installed boot chain on the selected target disks."""

import json
import re
import shlex
import subprocess
from pathlib import Path

from .storage import ZFS_RAID, validate_disk_count
from .terminal import phase

BIOS_PARTITION = "21686148-6449-6e6f-744e-656564454649"
ESP_PARTITION = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
ZFS_PARTITION = "6a898cc3-1dd2-11b2-99a6-080020736631"
LVM_PARTITION = "e6d6d379-f507-44c2-a23c-238f2a3df928"


def detect_rescue_firmware(efi: Path = Path("/sys/firmware/efi")) -> tuple[str, str]:
    """Read the rescue firmware mode and Secure Boot state from sysfs."""
    if not efi.is_dir():
        return "bios", "Not observable from legacy BIOS"
    variable = efi / "efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
    try:
        # efivarfs prefixes the one-byte value with four bytes of attributes.
        value = variable.read_bytes()[4:]
    except OSError:
        return "uefi", "unknown"
    return "uefi", {b"\x00": "disabled", b"\x01": "enabled"}.get(value, "unknown")


def output(*args: str | Path) -> str:
    """Return the stripped text output of a boot inspection command."""
    return subprocess.check_output(args, text=True, timeout=30).strip()


def partitions(disk: Path) -> dict[str, tuple[int, int]]:
    """Read GPT extents directly, including after QEMU has replaced an old table."""
    table = json.loads(output("sfdisk", "--json", disk))["partitiontable"]
    if table["label"] != "gpt" or table["unit"] != "sectors":
        raise ValueError(f"expected a GPT partition table on {disk}")
    sector = int(table["sectorsize"])
    result = {}
    for partition in table["partitions"]:
        kind = partition["type"].lower()
        if kind in result:
            raise ValueError(
                f"unexpected duplicate GPT partition type {kind} on {disk}"
            )
        result[kind] = (partition["start"] * sector, partition["size"] * sector)
    return result


def verify_disk_boot(
    disk: Path, parts: dict[str, tuple[int, int]], target_firmware: str
) -> str:
    """Check the bootstrap for the selected firmware and return the ESP location."""
    if ESP_PARTITION not in parts:
        raise ValueError(f"missing EFI system partition on {disk}")
    esp = f"{disk}@@{parts[ESP_PARTITION][0]}"
    if target_firmware == "uefi":
        verify_uefi_fallback(esp)
    elif target_firmware == "bios":
        if BIOS_PARTITION not in parts:
            raise ValueError(f"expected a GPT BIOS boot partition on {disk}")
        verify_bios_boot(disk, parts[BIOS_PARTITION][0])
    else:
        raise ValueError(f"unknown target firmware: {target_firmware}")
    return esp


def verify_bios_boot(disk: Path, offset: int) -> None:
    """Check the disk bootstrap signature and the installed GRUB core image."""
    with disk.open("rb") as device:
        mbr = device.read(512)
        if mbr[510:] != b"\x55\xaa" or not any(mbr[:440]):
            raise ValueError(f"missing BIOS bootstrap in the MBR of {disk}")
        device.seek(offset)
        if not any(device.read(512)):
            raise ValueError(f"empty BIOS boot image on {disk}")


def verify_uefi_fallback(esp: str) -> None:
    """Verify the EFI partition contains an amd64 fallback loader."""
    # A host with fresh EFI variables boots the default amd64 executable.
    path = "::/EFI/BOOT/BOOTX64.EFI"
    image = subprocess.check_output(["mtype", "-i", esp, path], timeout=30)
    pe = int.from_bytes(image[0x3C:0x40], "little")
    optional_header = pe + 24
    if not (
        image.startswith(b"MZ")
        and pe >= 0x40
        and image[pe : pe + 6] == b"PE\x00\x00\x64\x86"  # PE signature and AMD64
        and image[optional_header : optional_header + 2] == b"\x0b\x02"  # PE32+
        and image[optional_header + 68 : optional_header + 70]
        == b"\x0a\x00"  # EFI application
    ):
        raise ValueError(f"{esp} {path} is not an amd64 EFI application")


def pin_root_pool(disks: list[Path], target_firmware: str) -> None:
    """Verify all boot disks and select the installed ZFS pool by numeric GUID."""
    members = []
    for disk in disks:
        parts = partitions(disk)
        if ZFS_PARTITION not in parts:
            raise ValueError(f"missing ZFS partition on {disk}")
        esp = verify_disk_boot(disk, parts, target_firmware)
        start, size = parts[ZFS_PARTITION]
        fields = dict(
            line.split("=", 1)
            for line in output(
                "blkid", "-p", "-O", str(start), "-S", str(size), "-o", "export", disk
            ).splitlines()
            if "=" in line
        )
        guid = fields.get("UUID", "")
        if (
            not guid.isdecimal()
            or fields.get("TYPE") != "zfs_member"
            or fields.get("LABEL") != "rpool"
        ):
            raise ValueError(f"expected an rpool ZFS member on {disk}")
        members.append((esp, guid))
    if not members or len({guid for _, guid in members}) != 1:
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
            content = subprocess.check_output(cmd, timeout=30)
            old = b"root=ZFS=rpool/ROOT/"
            new = f"root=ZFS={guid}/ROOT/".encode()
            updated = content.replace(old, new)
            if new not in updated:
                raise ValueError(f"missing ZFS root argument in {esp} {entry}")
            if updated != content:
                subprocess.run(
                    ["mcopy", "-o", "-i", esp, "-", entry],
                    input=updated,
                    check=True,
                    timeout=30,
                )
            if subprocess.check_output(cmd, timeout=30) != updated:
                raise ValueError(f"failed to verify boot entry in {esp} {entry}")
    loader = "UEFI fallback loader" if target_firmware == "uefi" else "BIOS bootstrap"
    phase(
        f"Verified {loader} for ZFS pool {members[0][1]} on {', '.join(map(str, disks))}."
    )


def lvm_boot_entry(config: str, disk: Path) -> tuple[str, list[str]]:
    """Read the first native GRUB menuentry and its ordered boot files."""
    lines = iter(config.splitlines())
    error = f"invalid default Linux boot entry in GRUB on {disk}"
    # The fresh native configuration boots top-level entry zero. Never skip
    # a broken first entry to inspect a working entry in the advanced submenu.
    for line in lines:
        words = line.split()
        if len(words) > 1 and words[0] == "set" and words[1].startswith("default="):
            default = shlex.split(line, comments=True)[1].removeprefix("default=")
            if default not in ("0", "${next_entry}"):
                raise ValueError(f"{error}: unexpected default selector {default}")
        if words[:1] in (["menuentry"], ["submenu"]):
            break
    else:
        raise ValueError(f"{error}: missing menuentry")
    if words[0] != "menuentry" or words[-1] != "{":
        raise ValueError(f"{error}: expected a top-level menuentry")

    commands = []
    for line in lines:
        words = line.split()
        if words[:1] == ["}"]:
            break
        if words[:1] in (["menuentry"], ["submenu"]):
            raise ValueError(f"{error}: unterminated menuentry")
        if words[:1] in (["linux"], ["initrd"]):
            commands.append(shlex.split(line, comments=True))
    else:
        raise ValueError(f"{error}: unterminated menuentry")
    if [args[0] for args in commands] != ["linux", "initrd"]:
        raise ValueError(f"{error}: expected linux followed by initrd")

    kernel, initrd = commands
    if len(kernel) < 2 or not (
        version := re.fullmatch(r"/boot/vmlinuz-([\w.+~-]+)", kernel[1])
    ):
        raise ValueError(f"{error}: unexpected kernel path")
    roots = [arg.removeprefix("root=") for arg in kernel[2:] if arg.startswith("root=")]
    if len(roots) != 1 or not roots[0]:
        raise ValueError(f"{error}: expected exactly one root argument")

    images = initrd[1:]
    if (
        not images
        or images[-1] != f"/boot/initrd.img-{version[1]}"
        or any(not re.fullmatch(r"/boot/[\w.+~-]+", path) for path in images[:-1])
        or any(path.startswith("/boot/initrd.img-") for path in images[:-1])
    ):
        raise ValueError(
            f"{error}: expected the matching initramfs after any early images"
        )
    return roots[0], [kernel[1], *images]


def verify_installation(layout: str, disks: list[Path], target_firmware: str) -> None:
    """Check boot files without importing a pool or activating any host LVs."""
    validate_disk_count(layout, len(disks))
    if layout in ZFS_RAID:
        pin_root_pool(disks, target_firmware)
        return

    (disk,) = disks
    parts = partitions(disk)
    if LVM_PARTITION not in parts:
        raise ValueError(f"missing Linux LVM partition on {disk}")
    verify_disk_boot(disk, parts, target_firmware)
    # grub-fstest uses its own loopback and LVM readers. It can read pve/root
    # even when the rescue host has a separate volume group of the same name.
    grub = ["grub-fstest", "--root=lvm/pve-root", str(disk), "cat"]
    fstab = output(*grub, "/etc/fstab")
    if not any(
        line.split()[:3] == ["/dev/pve/root", "/", layout]
        for line in fstab.splitlines()
    ):
        raise ValueError(f"expected {layout} on the installed pve/root LV of {disk}")
    config = output(*grub, "/boot/grub/grub.cfg")
    root, files = lvm_boot_entry(config, disk)
    if root not in ("/dev/mapper/pve-root", "/dev/pve/root"):
        # Debian GRUB may pass the filesystem UUID in place of the LV path.
        # Ask GRUB about that one LV, independently of the installed configuration.
        details = output("grub-fstest", "--", disk, "ls", "-l", "(lvm/pve-root)")
        uuid = re.search(
            r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b", details
        )
        if not uuid or root.lower() not in (
            f"uuid={uuid[0].lower()}",
            f"/dev/disk/by-uuid/{uuid[0].lower()}",
        ):
            raise ValueError(f"GRUB on {disk} points to an unexpected root: {root}")
    for path in files:
        if not subprocess.check_output(
            [grub[0], "--length=1", *grub[1:], path], timeout=30
        ):
            raise ValueError(f"empty boot file {path} on {disk}")
    phase(
        f"Verified {target_firmware.upper()} GRUB, kernel and initramfs on {disk} ({layout}/LVM)."
    )
