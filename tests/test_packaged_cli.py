# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Check the installed CLI contract and the resources consumed in rescue."""

import json
import subprocess
import sys
from importlib import resources
from importlib.metadata import distribution
from pathlib import Path
from unittest.mock import patch

import pytest

from pve_install_hetzner import cli
from pve_install_hetzner.answer_files import load_answers


def test_single_console_script() -> None:
    package = distribution("pve-install-hetzner")
    assert [
        ep.name for ep in package.entry_points if ep.group == "console_scripts"
    ] == ["pve-install-hetzner"]


def test_prepare_uses_packaged_script(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["pve-install-hetzner", "prepare"])
    with (
        patch("os.geteuid", return_value=0),
        patch("platform.machine", return_value="x86_64"),
        patch(
            "platform.freedesktop_os_release",
            return_value={"VERSION_CODENAME": "trixie"},
        ),
        patch.object(Path, "is_char_device", return_value=True),
        patch.object(Path, "is_dir", return_value=True),
        patch.object(subprocess, "run") as run,
    ):
        cli.main()
        (command,) = run.call_args.args
        assert command[0] == "/bin/bash"
        assert (
            command[1].read_bytes()
            == resources.files("pve_install_hetzner")
            .joinpath("prepare-rescue.sh")
            .read_bytes()
        )


def test_prepare_outside_rescue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["pve-install-hetzner", "prepare"])
    with patch("os.geteuid", return_value=1000), patch.object(subprocess, "run") as run:
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2
        run.assert_not_called()


def test_first_boot_hook_embeds_configuration() -> None:
    hook = cli.first_boot({"/etc/hosts": "127.0.0.1 localhost\n"})
    assert hook.startswith("#!/usr/bin/python3\n")
    assert hook.endswith("configure({'/etc/hosts': '127.0.0.1 localhost\\n'})\n")
    compile(hook, "<first-boot>", "exec")


def test_key_file_and_inline_key(tmp_path: Path) -> None:
    path = tmp_path / "id_ed25519"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path],
        check=True,
        timeout=10,
    )
    public = path.with_suffix(".pub")
    pasted = public.read_text(encoding="utf-8").strip()
    expected = " ".join(pasted.split()[:2])
    config = tmp_path / "answers.toml"

    def key_from(content: str) -> str:
        config.write_text(content, encoding="utf-8")
        args = cli.argument_parser().parse_args(["plan", "--answer-file", str(config)])
        load_answers(args)
        return cli.read_public_key(args)

    assert key_from('access.ssh-public-key-file = "id_ed25519.pub"') == expected
    assert key_from("access.ssh-public-key = " + json.dumps(pasted)) == expected
    with pytest.raises(ValueError, match="only one"):
        key_from(
            'access.ssh-public-key-file = "id_ed25519.pub"\naccess.ssh-public-key = "other"'
        )
    for invalid in (
        path.read_text(encoding="utf-8"),
        f"{pasted}\n{pasted}",
        f"restrict {pasted}",
    ):
        with pytest.raises(ValueError):
            key_from("access.ssh-public-key = " + json.dumps(invalid))
