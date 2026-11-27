# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise failed and repeated first-boot root-pool pinning on a disposable tree."""

import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from pve_install_hetzner import first_boot

GUID = "17808780111836965431"
ROOT = "root=ZFS=rpool/ROOT/pve-1"
PIN = f"root=ZFS={GUID}/ROOT/pve-1"


@pytest.fixture
def sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    efi, cmdline, grub = (tmp_path / name for name in ("efi", "cmdline", "zfs.cfg"))
    monkeypatch.setattr(first_boot, "EFI_FIRMWARE", efi)
    monkeypatch.setattr(first_boot, "KERNEL_CMDLINE", cmdline)
    monkeypatch.setattr(first_boot, "GRUB_ZFS_CONFIG", grub)
    monkeypatch.setattr(subprocess, "run", Mock())
    monkeypatch.setattr(subprocess, "check_output", Mock(return_value=GUID))
    return efi, cmdline, grub


def test_host_access_survives_pool_failure_and_retry(
    tmp_path: Path, sources: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cmdline, grub = sources
    cmdline.write_text(f"quiet {ROOT} boot=zfs\n")
    grub.write_text(f'GRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX {ROOT} boot=zfs"\n')
    files = {
        str(tmp_path / "interfaces"): "auto vmbr0\n",
        str(tmp_path / "ssh.conf"): "PermitRootLogin prohibit-password\n",
        str(tmp_path / "pveproxy"): "LISTEN_IP=127.0.0.1\n",
    }
    pool = Mock(
        side_effect=[subprocess.CalledProcessError(1, ["zpool", "get"]), GUID, GUID]
    )
    monkeypatch.setattr(subprocess, "check_output", pool)
    with pytest.raises(
        SystemExit, match=r"Host access settings applied.*rpool GUID.*zpool"
    ):
        first_boot.configure(files)
    assert all(Path(name).read_text() == content for name, content in files.items())
    assert ROOT in cmdline.read_text() and ROOT in grub.read_text()
    first_boot.configure(files)
    stats = [path.stat().st_ino for path in (cmdline, grub)]
    assert PIN in cmdline.read_text() and PIN in grub.read_text()
    first_boot.configure(files)
    assert [path.stat().st_ino for path in (cmdline, grub)] == stats


@pytest.mark.parametrize("uefi", [False, True])
def test_active_source_required(sources: tuple[Path, Path, Path], uefi: bool) -> None:
    efi, cmdline, grub = sources
    if uefi:
        efi.mkdir()
    active, alternate = (cmdline, grub) if uefi else (grub, cmdline)
    with pytest.raises(SystemExit, match=str(active)):
        first_boot.configure({})
    if uefi:
        active.write_text(f"{ROOT} boot=zfs\n")
    else:
        active.write_text(f'GRUB_CMDLINE_LINUX="{ROOT} boot=zfs"')
    first_boot.configure({})
    assert PIN in active.read_text()
    assert not alternate.exists()


@pytest.mark.parametrize(
    "content",
    [
        f"\n{ROOT} boot=zfs\n",
        f"# {ROOT}\n",
        f"quiet # {ROOT}\n",
        "root=ZFS=123/ROOT/pve-1 boot=zfs\n",
        "root=ZFS=rpool/ROOT/ boot=zfs\n",
        f"{ROOT} root=/dev/sdb\n",
        f'quiet "{ROOT}\n',
    ],
)
def test_unrecognized_active_cmdline(
    sources: tuple[Path, Path, Path], content: str
) -> None:
    efi, cmdline, _ = sources
    efi.mkdir()
    cmdline.write_text(content)
    with pytest.raises(SystemExit, match=str(cmdline)):
        first_boot.configure({})
    assert cmdline.read_text() == content


def test_only_active_root_argument_is_rewritten(
    sources: tuple[Path, Path, Path],
) -> None:
    _, _, grub = sources
    original = f'# {ROOT}\nGRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX other{ROOT} {ROOT} quiet" # {ROOT}\n'
    grub.write_text(original)
    first_boot.configure({})
    assert grub.read_text() == original.replace(f" {ROOT} quiet", f" {PIN} quiet")
    grub.write_text(f'# GRUB_CMDLINE_LINUX="{ROOT}"\n')
    with pytest.raises(SystemExit, match=str(grub)):
        first_boot.configure({})
