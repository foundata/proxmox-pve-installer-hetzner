# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise the public answer-file format independently of rescue hardware."""

import argparse
from pathlib import Path

import pytest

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
        '[access]\nssh-public-key-file="keys/admin.pub"\n[storage]\ndisks=["/dev/disk/by-id/test"]',
    )
    assert args.ssh_key == tmp_path / "keys/admin.pub"
    assert args.fqdn is None
    assert args.disk == ["/dev/disk/by-id/test"]


@pytest.mark.parametrize(
    "content",
    [
        "schema-version = true",
        "schema-version = 2",
        "[unknown]",
        "[host]\nmail = 'operator@example.org'",
        "[host]\nemail = 4",
        "storage.disks = '/dev/a'",
        "storage.disks = []",
        "storage.disks = ['/dev/a', true]",
        "[access",
    ],
)
def test_invalid_file_is_rejected(tmp_path: Path, content: str) -> None:
    with pytest.raises(ValueError):
        read(tmp_path / "invalid.toml", content)


def test_save_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "machine.toml"
    config = """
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
    result = argparse.Namespace(answer_file=target)
    load_answers(result)
    for attr in (
        "fqdn",
        "ssh_key",
        "disk",
        "iso",
        "pin_nic",
        "root_password_hash_file",
    ):
        assert getattr(result, attr) == getattr(args, attr)
    assert not args.root_password_hash_file.exists()


def test_piped_password_reference_and_conflicts(tmp_path: Path) -> None:
    target = tmp_path / "machine.toml"
    args = read(target, 'access.root-password-file = "-"')
    save_answers(args, target)
    assert 'root-password-file = "-"' in target.read_text()
    for fields in (
        ("ssh-public-key-file", "ssh-public-key"),
        ("root-password-file", "root-password-hash-file"),
    ):
        source = "[access]\n" + "\n".join(f'{field} = "value"' for field in fields)
        with pytest.raises(ValueError, match="only one"):
            read(target, source)


def test_save_preserves_referenced_input_files(tmp_path: Path) -> None:
    secret = tmp_path / "root.hash"
    secret.write_text("untouched", encoding="utf-8")
    args = read(
        tmp_path / "answers.toml", 'access.root-password-hash-file = "root.hash"'
    )
    with pytest.raises(ValueError, match="referenced input"):
        save_answers(args, secret)
    assert secret.read_text() == "untouched"
