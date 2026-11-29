# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Check the installed CLI contract and the resources consumed in rescue."""

import argparse
import json
import subprocess
import sys
from importlib import resources
from importlib.metadata import distribution
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from pve_install_hetzner import cli, media
from pve_install_hetzner.answer_files import load_answers
from pve_install_hetzner.disks import GIB, TargetDisk
from pve_install_hetzner.guidance import read_public_key


def test_single_console_script() -> None:
    package = distribution("pve-install-hetzner")
    assert [
        ep.name for ep in package.entry_points if ep.group == "console_scripts"
    ] == ["pve-install-hetzner"]


def test_package_setup_uses_packaged_script() -> None:
    with patch.object(subprocess, "Popen") as spawn:
        spawn.return_value.__enter__.return_value.returncode = 0
        cli.prepare_rescue("openssh-client", "iproute2")
        (command,) = spawn.call_args.args
        assert command[0] == "/bin/bash"
        assert command[2:] == ["openssh-client", "iproute2"]
        assert (
            command[1].read_bytes()
            == resources.files("pve_install_hetzner")
            .joinpath("prepare-rescue.sh")
            .read_bytes()
        )


def test_public_commands() -> None:
    parser = cli.argument_parser()
    assert "{plan,install}" in parser.format_help()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["prepare"])
    assert exc.value.code == 2


@pytest.mark.parametrize("action", ["plan", "install"])
def test_outside_rescue(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    monkeypatch.setattr(sys, "argv", ["pve-install-hetzner", action])
    with (
        patch("os.geteuid", return_value=1000),
        patch.object(cli, "prepare_rescue") as prepare,
    ):
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2
        prepare.assert_not_called()


def test_first_boot_hook_embeds_configuration() -> None:
    hook = cli.first_boot({"/etc/hosts": "127.0.0.1 localhost\n"})
    assert hook.startswith("#!/usr/bin/python3\n")
    assert hook.endswith(
        "configure({'/etc/hosts': '127.0.0.1 localhost\\n'}, zfs=True)\n"
    )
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
        config.write_text("schema-version = 3\n" + content, encoding="utf-8")
        args = cli.argument_parser().parse_args(["plan", "--answer-file", str(config)])
        load_answers(args)
        return read_public_key(args)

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


def test_workspace_accounts_for_download() -> None:
    cli.check_workspace(3 * GIB, GIB, download=False)
    with pytest.raises(ValueError, match="workspace"):
        cli.check_workspace(3 * GIB, GIB, download=True)
    cli.check_workspace(4 * GIB, GIB, download=True)


def test_iso_directory_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(media.ISO_BASE_URL_ENV, raising=False)
    assert (
        media.download_url("proxmox-ve_9.2-1.iso")
        == "https://enterprise.proxmox.com/iso/proxmox-ve_9.2-1.iso"
    )
    for base in ("https://mirror.example.org", "https://[::1]:8443/cache/isos"):
        for suffix in ("", "/"):
            monkeypatch.setenv(media.ISO_BASE_URL_ENV, base + suffix)
            assert (
                media.download_url("proxmox-ve_9.2-1.iso")
                == f"{base}/proxmox-ve_9.2-1.iso"
            )


@pytest.mark.parametrize(
    "base",
    [
        "",
        "mirror.example.org",
        "http://mirror.example.org/iso",
        "https:///iso",
        "https://mirror.example.org:invalid",
        "https://mirror.example.org/cache\n",
        "https://user:secret@mirror.example.org",
        "https://mirror.example.org/?key=secret",
        "https://mirror.example.org/iso#fragment",
    ],
)
def test_invalid_iso_directory_is_reported(
    monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    monkeypatch.setenv(media.ISO_BASE_URL_ENV, base)
    with pytest.raises(ValueError, match=media.ISO_BASE_URL_ENV) as error:
        media.download_url("proxmox-ve_9.2-1.iso")
    assert "secret" not in str(error.value)


def test_media_capabilities_follow_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    path = tmp_path / "renamed.iso"
    path.write_bytes(b"media fixture")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="unexpected SHA-256"):
        media.resolve(None, path)
    with monkeypatch.context() as context:
        context.setattr(media, "PRE_PINNING_SHA256", digest)
        with pytest.raises(ValueError, match="NIC pinning"):
            media.resolve(None, path)
    release = media.Release("9.1-1", digest, path.stat().st_size)
    monkeypatch.setitem(media.CATALOG, release.version, release)
    assert media.resolve(None, path) == media.resolve("9.1-1", path) == release
    with pytest.raises(ValueError, match="unexpected SHA-256"):
        media.resolve("latest", path)


def test_unattended_authorization_is_explicit() -> None:
    with pytest.raises(SystemExit):
        cli.argument_parser().parse_args(["install", "--unatt"])


def test_identity_change_stops_before_disk_write() -> None:
    args = argparse.Namespace(
        disk=["/dev/disk/by-id/a"],
        guest_subnet="192.168.20.0/24",
        guest_ipv6=None,
        uplink_name="nic0",
        uplink_bridge="wanbr01",
        guest_bridge="vmbr0",
        pin_nic=[],
    )
    original: list[TargetDisk] = []
    network = Mock()
    with (
        patch.object(cli, "target_disks", return_value=[(Path("/dev/changed"), {})]),
        patch.object(cli, "network_config") as inventory,
    ):
        with pytest.raises(ValueError, match="disk inventory changed"):
            cli.verify_selection(args, original, network)
        inventory.assert_not_called()
    with (
        patch.object(cli, "target_disks", return_value=original),
        patch.object(cli, "network_config", return_value=Mock()),
    ):
        with pytest.raises(ValueError, match="network configuration changed"):
            cli.verify_selection(args, original, network)
