# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise the disk safety checks with a synthetic rescue inventory."""

import argparse
import errno
import json
import os
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from pve_install_hetzner import cli, disks


@pytest.fixture
def rescue_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, dict[str, object]]:
    # A real, resolvable alias and exclusive read-only open, without physical disks.
    alias = tmp_path / "by-id" / "wwn-example"
    alias.parent.mkdir()
    alias.symlink_to("/dev/null")
    sysfs = tmp_path / "sys-block"
    for name in ("null", "null1"):
        (sysfs / name / "holders").mkdir(parents=True)
    (sysfs / "null/diskseq").write_text("77\n", encoding="ascii")

    node: dict[str, object] = {
        "name": "null",
        "type": "disk",
        "size": 20 * 1024**3,
        "ro": False,
        "model": "Test SSD",
        "serial": "test-serial",
        "wwn": "wwn-example",
        "log-sec": 512,
        "phy-sec": 4096,
        "mountpoints": [None],
        "children": [{"name": "null1", "type": "part", "mountpoints": [None]}],
    }

    def lsblk(*args: str | Path) -> str:
        assert args[0] == "lsblk" and args[-1] == Path("/dev/null")
        return json.dumps({"blockdevices": [node]})

    monkeypatch.setattr(disks, "output", lsblk)
    monkeypatch.setattr(
        disks, "Path", lambda p: sysfs if p == "/sys/class/block" else Path(p)
    )
    monkeypatch.setattr(Path, "is_block_device", lambda p: p == Path("/dev/null"))
    return alias, node


def test_stable_id_is_opened_exclusively_and_retains_identity(
    rescue_disk: tuple[Path, dict[str, object]],
) -> None:
    alias, _ = rescue_disk
    with (
        patch("os.open", wraps=os.open) as opened,
        patch("os.close", wraps=os.close) as closed,
    ):
        path, identity = disks.inspect_disk(str(alias))
    assert path == Path("/dev/null")
    opened.assert_called_once_with(path, os.O_RDONLY | os.O_EXCL)
    closed.assert_called_once()
    assert identity["diskseq"] == 77
    assert identity["wwn"] == "wwn-example" and identity["serial"] == "test-serial"


@pytest.mark.parametrize(
    "change", [{"type": "part"}, {"ro": True}, {"size": 16 * 1024**3 - 1}]
)
def test_only_writable_whole_disks_of_minimum_size_are_eligible(
    rescue_disk: tuple[Path, dict[str, object]], change: dict[str, object]
) -> None:
    alias, node = rescue_disk
    node.update(change)
    with pytest.raises(ValueError, match="writable whole disk of at least 16 GiB"):
        disks.inspect_disk(str(alias))


@pytest.mark.parametrize(
    "busy", ["mounted child", "held child", "held disk", "active mapper"]
)
def test_mounted_and_claimed_devices_are_rejected(
    rescue_disk: tuple[Path, dict[str, object]], tmp_path: Path, busy: str
) -> None:
    alias, node = rescue_disk
    if busy == "mounted child":
        node["children"] = [{"name": "null1", "type": "part", "mountpoints": ["/mnt"]}]
    elif busy == "active mapper":
        node["children"] = [{"name": "null1", "type": "crypt", "mountpoints": [None]}]
    else:
        owner = "null1" if busy == "held child" else "null"
        (tmp_path / "sys-block" / owner / "holders" / "dm-0").touch()
    with pytest.raises(ValueError, match="mounted or active device"):
        disks.inspect_disk(str(alias))


def test_busy_exclusive_open_rejects_an_apparently_unused_disk(
    rescue_disk: tuple[Path, dict[str, object]],
) -> None:
    alias, _ = rescue_disk
    with (
        patch("os.open", side_effect=OSError(errno.EBUSY, "Device busy")),
        pytest.raises(OSError) as exc,
    ):
        disks.inspect_disk(str(alias))
    assert exc.value.errno == errno.EBUSY


def test_new_sequence_behind_unchanged_alias_invalidates_selection(
    rescue_disk: tuple[Path, dict[str, object]], tmp_path: Path
) -> None:
    alias, _ = rescue_disk
    args = argparse.Namespace(disk=[str(alias)])
    reviewed = disks.target_disks(args.disk)
    (tmp_path / "sys-block/null/diskseq").write_text("78\n", encoding="ascii")
    with pytest.raises(ValueError, match="disk inventory changed"):
        cli.verify_selection(args, reviewed, Mock())
