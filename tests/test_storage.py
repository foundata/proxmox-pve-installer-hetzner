# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import subprocess
import tomllib
from pathlib import Path
from typing import cast

import pytest

from pve_install_hetzner import first_boot, pve_boot
from pve_install_hetzner.cli import DiskNode, TargetDisk
from pve_install_hetzner.storage import disk_setup, validate_disk_count, validate_layout


def disks(*sizes: int, sector: int = 512) -> list[TargetDisk]:
    return [
        (Path(f"/dev/disk{index}"), cast(DiskNode, {"size": size, "log-sec": sector}))
        for index, size in enumerate(sizes)
    ]


@pytest.mark.parametrize(
    ("layout", "count", "raid"),
    [
        ("zfs-mirror", 2, "raid1"),
        ("zfs-mirror", 3, "raid1"),
        ("zfs-single", 1, "raid0"),
        ("zfs-stripe", 3, "raid0"),
        ("zfs-raid10", 4, "raid10"),
        ("zfs-raidz1", 3, "raidz-1"),
        ("zfs-raidz2", 4, "raidz-2"),
        ("zfs-raidz3", 5, "raidz-3"),
        ("ext4", 1, ""),
        ("xfs", 1, ""),
    ],
)
def test_answer_disks_and_native_raid(layout: str, count: int, raid: str) -> None:
    table = tomllib.loads(disk_setup(layout, count))["disk-setup"]
    assert table["disk-list"] == ["vda", "vdb", "vdc", "vdd", "vde"][:count]
    assert table["filesystem"] == ("zfs" if raid else layout)
    if raid:
        assert table["zfs"] == {"raid": raid, "ashift": 12}
    else:
        assert "zfs" not in table


@pytest.mark.parametrize(
    ("layout", "count"),
    [
        ("zfs-single", 0),
        ("zfs-single", 2),
        ("ext4", 2),
        ("xfs", 0),
        ("zfs-mirror", 1),
        ("zfs-stripe", 1),
        ("zfs-raid10", 2),
        ("zfs-raid10", 5),
        ("zfs-raidz1", 2),
        ("zfs-raidz2", 3),
        ("zfs-raidz3", 4),
        ("unknown", 2),
    ],
)
def test_invalid_count(layout: str, count: int) -> None:
    with pytest.raises(ValueError):
        validate_disk_count(layout, count)


def test_raid10_preserves_requested_pair_order() -> None:
    validate_disk_count("zfs-raid10", 26)
    with pytest.raises(ValueError, match="preserve the requested mirror pairs"):
        validate_disk_count("zfs-raid10", 28)
    # A stripe's membership is independent of native Proxmox device ordering.
    names = tomllib.loads(disk_setup("zfs-stripe", 28))["disk-setup"]["disk-list"]
    assert names[25:] == ["vdz", "vdaa", "vdab"]


def test_disk_identity_sectors_and_vdev_geometry() -> None:
    a, b, c = disks(100, 105, 80)
    with pytest.raises(ValueError, match="different"):
        validate_layout("zfs-mirror", [a, b, a], "uefi")
    with pytest.raises(ValueError, match="10%"):
        validate_layout("zfs-raidz1", [a, b, c], "uefi")
    validate_layout("zfs-raid10", disks(100, 110, 200, 200), "uefi")
    with pytest.raises(ValueError, match="10%"):
        validate_layout("zfs-raid10", disks(100, 100, 200, 150), "uefi")
    validate_layout("zfs-stripe", [a, c], "bios")
    b[1]["log-sec"] = 4096
    with pytest.raises(ValueError, match="sector sizes"):
        validate_layout("zfs-mirror", [a, b], "uefi")
    for layout in ("zfs-single", "ext4", "xfs"):
        validate_layout(layout, [b], "uefi")
        with pytest.raises(ValueError, match="UEFI"):
            validate_layout(layout, [b], "bios")


def test_zfs_members_all_match_before_patching(monkeypatch: pytest.MonkeyPatch) -> None:
    targets = [path for path, _ in disks(100, 100, 100)]
    monkeypatch.setattr(
        pve_boot, "partitions", lambda _: {pve_boot.ZFS_PARTITION: (1, 10)}
    )
    monkeypatch.setattr(pve_boot, "verify_disk_boot", lambda *_: "esp")

    def read_label(*args: str | Path) -> str:
        assert args[0] == "blkid"
        guid = 42 if args[-1] == targets[-1] else 99
        return f"TYPE=zfs_member\nLABEL=rpool\nUUID={guid}"

    monkeypatch.setattr(pve_boot, "output", read_label)
    with pytest.raises(ValueError, match="same root pool"):
        pve_boot.verify_installation("zfs-mirror", targets, "uefi")


@pytest.mark.parametrize("filesystem", ["ext4", "xfs"])
def test_lvm_verifier_reads_grub_root_offline(
    filesystem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = Path("/tmp/disk")
    monkeypatch.setattr(
        pve_boot, "partitions", lambda _: {pve_boot.LVM_PARTITION: (1, 10)}
    )
    monkeypatch.setattr(pve_boot, "verify_disk_boot", lambda *_: "esp")
    config = "linux /boot/vmlinuz-pve root=/dev/mapper/pve-root ro\ninitrd /boot/initrd.img-pve"

    fs_uuid = "dd2be5eb-1dc4-45d4-a2fb-5212e3db6647"

    def read(*args: str | Path) -> str:
        if args[1] == "--":
            assert args[2:] == (disk, "ls", "-l", "(lvm/pve-root)")
            return f"Device lvm/pve-root: UUID {fs_uuid} - Sector size 512B"
        assert args[:-1] == ("grub-fstest", "--root=lvm/pve-root", str(disk), "cat")
        return {
            "/etc/fstab": f"/dev/pve/root / {filesystem} defaults 0 1",
            "/boot/grub/grub.cfg": config,
        }[str(args[-1])]

    monkeypatch.setattr(pve_boot, "output", read)
    files = []

    def read_file(command: list[str], *, timeout: int) -> bytes:
        assert command[:5] == [
            "grub-fstest",
            "--length=1",
            "--root=lvm/pve-root",
            str(disk),
            "cat",
        ]
        files.append(command[-1])
        return b"x"

    monkeypatch.setattr(subprocess, "check_output", read_file)
    pve_boot.verify_installation(filesystem, [disk], "bios")
    assert files == ["/boot/vmlinuz-pve", "/boot/initrd.img-pve"]
    config = config.replace("/dev/mapper/pve-root", f"UUID={fs_uuid}")
    pve_boot.verify_installation(filesystem, [disk], "uefi")
    config = config.replace(fs_uuid, "00000000-0000-0000-0000-000000000000")
    with pytest.raises(ValueError, match="unexpected root"):
        pve_boot.verify_installation(filesystem, [disk], "uefi")
    config = ""
    with pytest.raises(ValueError, match="Linux boot entry"):
        pve_boot.verify_installation(filesystem, [disk], "uefi")
    wrong = "ext4" if filesystem == "xfs" else "xfs"
    with pytest.raises(ValueError, match="installed pve/root"):
        pve_boot.verify_installation(wrong, [disk], "uefi")


def test_first_boot_lvm_applies_host_config_without_zpool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_zpool(*args: object, **kwargs: object) -> bytes:
        raise AssertionError("attempted ZFS command on LVM")

    monkeypatch.setattr(subprocess, "check_output", no_zpool)
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: None)
    path = tmp_path / "interfaces"
    first_boot.configure({str(path): "auto lo"}, zfs=False)
    assert path.read_text() == "auto lo"
