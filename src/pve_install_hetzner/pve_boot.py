# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Select the installed root pool even when another drive contains an rpool."""

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path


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


def verify_bios_boot(disk: Path, partition: Mapping[str, str]) -> None:
    """Check the disk bootstrap signature and the installed GRUB core image."""
    with disk.open("rb") as device:
        mbr = device.read(512)
    if mbr[510:] != b"\x55\xaa" or not any(mbr[:440]):
        raise ValueError(f"missing BIOS bootstrap in the MBR of {disk}")
    if partition["parttype"] != "21686148-6449-6e6f-744e-656564454649":
        raise ValueError(f"expected a GPT BIOS boot partition on {disk}")
    with Path(partition["name"]).open("rb") as device:
        if not any(device.read(512)):
            raise ValueError(f"empty BIOS boot image on {partition['name']}")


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
    """Verify both mirror bootloaders and select the same ZFS pool by numeric GUID."""
    members = []
    for disk in disks:
        subprocess.run(["blockdev", "--rereadpt", disk], check=True, timeout=60)
        subprocess.run(["udevadm", "settle", "--timeout=30"], check=True, timeout=60)
        tree = json.loads(output("lsblk", "-Jpo", "NAME,PARTN,PARTTYPE", disk))
        parts = {p["partn"]: p for p in tree["blockdevices"][0].get("children", [])}
        if not {1, 2, 3}.issubset(parts):
            raise ValueError(f"missing expected Proxmox partitions on {disk}")
        if target_firmware == "bios":
            verify_bios_boot(disk, parts[1])
        zfs = parts[3]["name"]
        guid = output("blkid", "-p", "-s", "UUID", "-o", "value", zfs)
        if (
            not guid.isdecimal()
            or output("blkid", "-p", "-s", "TYPE", "-o", "value", zfs) != "zfs_member"
        ):
            raise ValueError(f"expected a ZFS member on partition 3 of {disk}")
        members.append((parts[2]["name"], guid))
    if members[0][1] != members[1][1]:
        raise ValueError("installed disks do not belong to the same root pool")

    pattern = (
        "::/loader/entries/proxmox-*.conf"
        if target_firmware == "uefi"
        else "::/grub/grub.cfg"
    )
    for esp, guid in members:
        if target_firmware == "uefi":
            verify_uefi_fallback(esp)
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
    print(f"Both disks contain the {loader} and select ZFS pool {members[0][1]}.")
