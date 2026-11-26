# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise the public answer-file format independently of rescue hardware."""

import argparse
from pathlib import Path

import pytest

from pve_install_hetzner.answer_files import load_answers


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
