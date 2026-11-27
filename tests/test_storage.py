# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import subprocess
import tomllib
from pathlib import Path
from typing import cast

import pytest

from pve_install_hetzner import first_boot, pve_boot
from pve_install_hetzner.disks import DiskNode, TargetDisk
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


def debian_grub_config(commands: str) -> str:
    """A simple boot entry followed by Debian's advanced entries submenu."""
    return (
        'if [ "${next_entry}" ]; then\n'
        '  set default="${next_entry}"\n'
        'else\n  set default="0"\nfi\n'
        "menuentry 'Proxmox VE GNU/Linux' --class gnu-linux $menuentry_id_option "
        "'gnulinux-simple-UUID' {\n"
        "  load_video\n  insmod part_gpt\n  insmod lvm\n"
        "  set root='lvmid/VG/LV'\n"
        '  echo "Loading Linux ..."\n'
        f"{commands}\n"
        "}\n"
        "submenu 'Advanced options for Proxmox VE GNU/Linux' $menuentry_id_option "
        "'gnulinux-advanced-UUID' {\n"
        "  menuentry 'Proxmox VE GNU/Linux, with Linux 6.8.12-4-pve' {\n"
        "    linux /boot/vmlinuz-6.8.12-4-pve root=/dev/pve/root ro quiet\n"
        "    initrd /boot/initrd.img-6.8.12-4-pve\n"
        "  }\n}\n"
    )


@pytest.mark.parametrize(
    "commands",
    [
        "linux /boot/vmlinuz-7.0-pve root=/dev/pve/root ro",
        "initrd /boot/initrd.img-6.8.12-4-pve",
        "linux /boot/vmlinuz-7.0-pve root=/dev/pve/root ro\n"
        "initrd /boot/initrd.img-6.8.12-4-pve",
        "linux /boot/vmlinuz-7.0-pve root=/dev/pve/root ro\n"
        "initrd /boot/intel-ucode.img",
        "linux /boot/vmlinuz-7.0-pve other.root=/dev/pve/root ro\n"
        "initrd /boot/initrd.img-7.0-pve",
        "linux /boot/vmlinuz-7.0-pve root=/dev/pve/root root=/dev/wrong\n"
        "initrd /boot/initrd.img-7.0-pve",
        "initrd /boot/initrd.img-7.0-pve\n"
        "linux /boot/vmlinuz-7.0-pve root=/dev/pve/root ro",
    ],
)
def test_lvm_verifier_rejects_broken_default_despite_valid_fallback(
    commands: str,
) -> None:
    with pytest.raises(ValueError, match="default Linux boot entry"):
        pve_boot.lvm_boot_entry(debian_grub_config(commands), Path("/dev/disk"))


def test_lvm_verifier_rejects_split_and_nondefault_entries() -> None:
    linux = "linux /boot/vmlinuz-7.0-pve root=/dev/pve/root ro"
    initrd = "initrd /boot/initrd.img-7.0-pve"
    config = f"menuentry 'first' {{\n{linux}\n}}\nmenuentry 'second' {{\n{initrd}\n}}"
    with pytest.raises(ValueError, match="expected linux followed by initrd"):
        pve_boot.lvm_boot_entry(config, Path("/dev/disk"))
    config = debian_grub_config(linux + "\n" + initrd)
    with pytest.raises(ValueError, match="default selector"):
        pve_boot.lvm_boot_entry(
            config.replace('default="0"', 'default="1"'), Path("/dev/disk")
        )


@pytest.mark.parametrize("filesystem", ["ext4", "xfs"])
def test_lvm_verifier_reads_grub_root_offline(
    filesystem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = Path("/tmp/disk")
    monkeypatch.setattr(
        pve_boot, "partitions", lambda _: {pve_boot.LVM_PARTITION: (1, 10)}
    )
    monkeypatch.setattr(pve_boot, "verify_disk_boot", lambda *_: "esp")
    kernel = "/boot/vmlinuz-7.0.14-30-pve"
    initramfs = "/boot/initrd.img-7.0.14-30-pve"
    early = "/boot/intel-ucode.img"
    config = debian_grub_config(
        f"  linux\t{kernel} root=/dev/mapper/pve-root ro quiet\n"
        f"  initrd\t{early} {initramfs}"
    )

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
    empty_file = ""

    def read_file(command: list[str], *, timeout: int) -> bytes:
        assert command[:5] == [
            "grub-fstest",
            "--length=1",
            "--root=lvm/pve-root",
            str(disk),
            "cat",
        ]
        files.append(command[-1])
        return b"" if command[-1] == empty_file else b"x"

    monkeypatch.setattr(subprocess, "check_output", read_file)
    pve_boot.verify_installation(filesystem, [disk], "bios")
    assert files == [kernel, early, initramfs]
    empty_file = early
    with pytest.raises(ValueError, match=r"empty boot file /boot/intel-ucode\.img"):
        pve_boot.verify_installation(filesystem, [disk], "bios")
    empty_file = ""
    config = config.replace(early + " ", "")
    files.clear()
    pve_boot.verify_installation(filesystem, [disk], "bios")
    assert files == [kernel, initramfs]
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
