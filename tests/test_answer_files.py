# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise the public answer-file format independently of rescue hardware."""

import argparse
import io
import os
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

from pve_install_hetzner import answer_files
from pve_install_hetzner.answer_files import load_answers, save_answers


def read(path: Path, content: str) -> argparse.Namespace:
    path.write_text(content, encoding="utf-8")
    args = argparse.Namespace(answer_file=path)
    load_answers(args)
    return args


def test_file_paths_follow_answer_location(tmp_path: Path) -> None:
    path = tmp_path / "fleet.toml"
    args = read(
        path,
        'schema-version = 3\n[access]\nssh-public-key-file="keys/admin.pub"\n[storage]\ndisks=["/dev/disk/by-id/test"]',
    )
    assert args.ssh_key == tmp_path / "keys/admin.pub"
    assert args.fqdn is None
    assert args.disk == ["/dev/disk/by-id/test"]


@pytest.mark.parametrize(
    "content",
    [
        "schema-version = true",
        "schema-version = 4",
        "schema-version = 3\n[unknown]",
        "schema-version = 3\n[host]\nmail = 'operator@example.org'",
        "schema-version = 3\n[host]\nemail = 4",
        "schema-version = 3\nstorage.disks = '/dev/a'",
        "schema-version = 3\nstorage.disks = []",
        "schema-version = 3\nstorage.disks = ['/dev/a', true]",
        "[access",
    ],
)
def test_invalid_file_is_rejected(tmp_path: Path, content: str) -> None:
    with pytest.raises(ValueError):
        read(tmp_path / "invalid.toml", content)


@pytest.mark.parametrize(
    "content", ["", 'host.timezone = "UTC"', "[host]\nschema-version = 3"]
)
def test_missing_top_level_schema_is_rejected(tmp_path: Path, content: str) -> None:
    with pytest.raises(ValueError, match="missing top-level schema-version"):
        read(tmp_path / "unversioned.toml", content)


def test_save_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "machine.toml"
    config = """
schema-version = 1
[host]
fqdn = "node.example.net"
[access]
ssh-public-key-file = "key.pub"
root-password-hash-file = "missing.hash"
[installation]
iso = "PVE's 🐧.iso"
[storage]
disks = ["/dev/disk/by-id/second", "/dev/disk/by-id/first"]
[network.nic-pins]
"02:00:00:00:00:10" = "nic1"
"""
    args = read(source, config)
    args.fqdn = "edited.example.net"
    target = tmp_path / "elsewhere" / "reviewed.toml"
    target.parent.mkdir()
    monkeypatch.chdir(target.parent)
    save_answers(args, target)
    assert source.read_text() == config
    assert target.stat().st_mode & 0o777 == 0o600
    saved = tomllib.loads(target.read_text())
    assert saved["schema-version"] == 2
    assert saved["network"]["uplink-bridge"] == "vmbr0"
    assert saved["network"]["guest-bridge"] == "vmbr1"
    result = argparse.Namespace(answer_file=target)
    load_answers(result)
    for attr in (
        "fqdn",
        "ssh_key",
        "disk",
        "iso",
        "pin_nic",
        "uplink_bridge",
        "guest_bridge",
        "root_password_hash_file",
    ):
        assert getattr(result, attr) == getattr(args, attr)
    assert not args.root_password_hash_file.exists()


def test_legacy_bridge_names(tmp_path: Path) -> None:
    path = tmp_path / "legacy.toml"
    version = "schema-version = 1\n"
    args = read(path, version)
    assert (args.uplink_bridge, args.guest_bridge) == ("vmbr0", "vmbr1")
    with pytest.raises(ValueError, match="requires schema-version = 2"):
        read(path, version + 'network.uplink-bridge = "public0"')


def test_custom_bridges_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "server.toml"
    args = read(
        path,
        'schema-version = 2\n[network]\nuplink-bridge="public0"\nguest-bridge="lan0"',
    )
    assert (args.uplink_bridge, args.guest_bridge) == ("public0", "lan0")
    save_answers(args, path)
    load_answers(args)
    assert (args.uplink_bridge, args.guest_bridge) == ("public0", "lan0")


@pytest.mark.parametrize("ports", [[], [22, 8006], [2222, 443, 65535]])
def test_firewall_table_round_trip(tmp_path: Path, ports: list[int]) -> None:
    path = tmp_path / "firewall.toml"
    config = f"""
schema-version = 3
[network]
gateway = "firewall-vm"
ipv6 = "host-and-guests"
[network.firewall]
zone = "zone2"
wan-vnet = "fw2wan"
transit-subnet = "192.168.222.0/30"
routed-ipv6 = ["2001:db8:100::101/128"]
host-tcp-ports = {ports}
host-ping = false
"""
    args = read(path, config)
    assert args.schema_version == 3 and args.host_tcp_ports == ports
    assert args.host_ping is False and args.routed_ipv6 == ["2001:db8:100::101/128"]
    save_answers(args, path)
    expected = tomllib.loads(config)
    expected["installation"] = {"pve-version": "latest"}
    assert tomllib.loads(path.read_text()) == expected
    load_answers(args)
    assert args.zone == "zone2" and args.transit_subnet == "192.168.222.0/30"


@pytest.mark.parametrize(
    "line",
    [
        'network.firewall.host-ping = "false"',
        "network.firewall.host-tcp-ports = [22, true]",
        "network.firewall.host-tcp-ports = [0]",
        "network.firewall.host-tcp-ports = [65536]",
        "network.firewall.host-tcp-ports = [22, 22]",
        "network.firewall.routed-ipv6 = [64]",
        "network.firewall.routed-ipv6 = []",
        "network.firewall.zone = true",
        'network.firewall = "zone0"',
        'network.firewall.unknown = "example"',
        'network.guest-ipv6 = "2001:db8::/80"',
    ],
)
def test_malformed_schema_three_options(tmp_path: Path, line: str) -> None:
    with pytest.raises(ValueError):
        read(tmp_path / "wrong.toml", "schema-version = 3\n" + line)


@pytest.mark.parametrize("version", ["schema-version = 1\n", "schema-version = 2\n"])
@pytest.mark.parametrize(
    "field",
    [
        'network.gateway = "pve"',
        'network.ipv6 = "off"',
        "network.firewall.host-ping = true",
        'installation.pve-version = "latest"',
    ],
)
def test_legacy_files_reject_new_fields(
    tmp_path: Path, version: str, field: str
) -> None:
    with pytest.raises(ValueError, match="requires schema-version = 3"):
        read(tmp_path / "legacy.toml", version + field)


def test_piped_password_reference_and_conflicts(tmp_path: Path) -> None:
    target = tmp_path / "machine.toml"
    args = read(target, 'schema-version = 3\naccess.root-password-file = "-"')
    save_answers(args, target)
    assert 'root-password-file = "-"' in target.read_text()
    for fields in (
        ("ssh-public-key-file", "ssh-public-key"),
        ("root-password-file", "root-password-hash-file"),
    ):
        source = "schema-version = 3\n[access]\n" + "\n".join(
            f'{field} = "value"' for field in fields
        )
        with pytest.raises(ValueError, match="only one"):
            read(target, source)


def test_save_preserves_referenced_input_files(tmp_path: Path) -> None:
    secret = tmp_path / "root.hash"
    secret.write_text("untouched", encoding="utf-8")
    args = read(
        tmp_path / "answers.toml",
        'schema-version = 3\naccess.root-password-hash-file = "root.hash"',
    )
    with pytest.raises(ValueError, match="referenced input"):
        save_answers(args, secret)
    assert secret.read_text() == "untouched"


@pytest.mark.parametrize(
    "filesystem,allowed",
    [
        ("tmpfs", True),
        ("nfs4", True),
        ("ext4", False),
        ("btrfs", False),
        ("zfs", False),
        ("overlay", False),
    ],
)
def test_answer_location_on_separate_mount(filesystem: str, allowed: bool) -> None:
    # Bind mounts retain the backing filesystem type and device number.
    device = os.makedev(240, 99)
    mounts = f"31 20 240:99 /subdir /mnt/test rw - {filesystem} source rw\n"
    with patch.object(Path, "open", return_value=io.StringIO(mounts)):
        assert answer_files._is_rescue_storage(device) == allowed


def test_reject_disk_before_opening_temporary_answer_file(tmp_path: Path) -> None:
    args = read(tmp_path / "answers.toml", 'schema-version = 3\nhost.timezone = "UTC"')
    disk = tmp_path / "mounted-disk"
    disk.mkdir()
    alias = tmp_path / "disk-link"
    alias.symlink_to(disk)
    target = alias / "saved.toml"
    target.write_text("keep")
    with (
        patch.object(answer_files, "_is_rescue_storage", return_value=False) as check,
        patch.object(answer_files, "NamedTemporaryFile", side_effect=AssertionError),
        pytest.raises(ValueError, match="live rescue filesystem"),
    ):
        save_answers(args, target)
    check.assert_called_once_with(disk.stat().st_dev)
    assert target.read_text() == "keep"


def test_changed_parent_symlink_cannot_redirect_save(tmp_path: Path) -> None:
    args = read(tmp_path / "answers.toml", 'schema-version = 3\nhost.timezone = "UTC"')
    rescue, disk = tmp_path / "rescue", tmp_path / "disk"
    rescue.mkdir()
    disk.mkdir()
    alias = tmp_path / "save-here"
    alias.symlink_to(rescue)

    def redirect(_device: int) -> bool:
        alias.unlink()
        alias.symlink_to(disk)
        return True

    with patch.object(answer_files, "_is_rescue_storage", side_effect=redirect):
        save_answers(args, alias / "saved.toml")
    assert (rescue / "saved.toml").is_file()
    assert not list(disk.iterdir())
