# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise guided answer-file settings and unattended credential handling."""

import argparse
import io
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from pve_install_hetzner import guidance
from pve_install_hetzner.answer_files import field_name, load_answers
from pve_install_hetzner.storage import LAYOUTS

DISKS = [
    ("/dev/disk/by-id/wwn-1", "SSD SN1 250 GB"),
    ("/dev/disk/by-id/wwn-2", "SSD SN2 250 GB"),
]
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f"
HASH = "$6$testsalt$" + "a" * 86


def settings(**fields: object) -> argparse.Namespace:
    args = argparse.Namespace(action="install", unattended=False, answer_file=None)
    load_answers(args)
    for name, value in fields.items():
        setattr(args, name, value)
    return args


def guide(args: argparse.Namespace, *, interactive: bool = True) -> None:
    guidance.complete_options(
        args,
        interactive=interactive,
        layouts=tuple(LAYOUTS),
        disk_inventory=lambda: DISKS,
        nic_inventory=lambda: "rescue2 02:00:00:00:00:03 (unpinned)",
    )


def test_guidance_edits_supplied_values_and_requires_disk_selection(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = settings(fqdn="already.example.net", target_firmware="bios")
    entries = [
        "bad",
        "ops@example.org",
        KEY,
        "target-firmware",
        "uefi",
        "timezone",
        "Europe/Berlin",
        "pin-nic",
        "02:00:00:00:00:03=nic1",
        "",
        "",
        "1 1",
        "3 2",
        "2 1",
    ]
    with patch("builtins.input", side_effect=entries) as prompts:
        guide(args)
    assert prompts.call_count == len(entries)
    assert args.fqdn == "already.example.net"
    assert args.email == "ops@example.org"
    assert args.ssh_public_key == KEY
    assert args.target_firmware == "uefi"
    assert args.layout == "zfs-mirror"
    assert args.timezone == "Europe/Berlin"
    assert args.pin_nic == ["02:00:00:00:00:03=nic1"]
    assert args.disk == [DISKS[1][0], DISKS[0][0]]
    preview = capsys.readouterr().out
    assert "SSD SN1 250 GB" in preview
    assert "rescue2 02:00:00:00:00:03 (unpinned)" in preview
    assert "target-firmware  uefi" in preview


def test_revise_layout_from_disk_prompt(tmp_path: Path) -> None:
    args = settings(email="ops@example.org")
    public = tmp_path / "work key.pub"
    public.write_text(KEY, encoding="utf-8")
    entries = [
        "bad_host",
        "node.example.org",
        str(public),
        "",
        "1",
        "back",
        "layout",
        "ext4",
        "",
        "1",
    ]
    with patch("builtins.input", side_effect=entries):
        guide(args)
    assert args.ssh_key == public
    assert args.ssh_public_key is None
    assert args.disk == [DISKS[0][0]]
    assert args.layout == "ext4"


def test_complete_noninteractive_answers_need_no_questions_or_inventory() -> None:
    args = settings(
        fqdn="node.example.org",
        email="a@example.org",
        ssh_public_key=KEY,
        disk=["/dev/a", "/dev/b"],
    )
    never = Mock(side_effect=AssertionError("unexpected prompt or inventory access"))
    with patch("builtins.input", never):
        guidance.complete_options(
            args,
            interactive=False,
            layouts=tuple(LAYOUTS),
            disk_inventory=never,
            nic_inventory=never,
        )
    assert args.timezone == "UTC"
    assert args.uplink_name == "nic0"
    assert args.guest_subnet == "192.168.20.0/24"


def test_missing_answers_are_reported_together_without_prompts() -> None:
    args = settings(unattended=True, fqdn="node.example.org")
    with (
        patch("builtins.input", side_effect=AssertionError),
        pytest.raises(ValueError) as exc,
    ):
        guide(args, interactive=False)
    for name in (
        "disk",
        "email",
        "ssh_key",
        "ssh_public_key",
        "root_password_file",
        "root_password_hash_file",
    ):
        assert field_name(name) in str(exc.value)


@pytest.mark.parametrize("content", [HASH, "$y$j9T$testsalt$" + "b" * 43])
def test_hash_source_file_and_pipe(tmp_path: Path, content: str) -> None:
    path = tmp_path / "credential"
    path.write_bytes((content + "\r\n").encode())
    with patch("getpass.getpass", side_effect=AssertionError):
        assert guidance.password_hash(settings(root_password_hash_file=path)) == content
        with patch("sys.stdin", io.StringIO(content)):
            assert (
                guidance.password_hash(
                    settings(unattended=True, root_password_hash_file=Path("-"))
                )
                == content
            )


@pytest.mark.parametrize(
    "value", ["password-in-wrong-file", "$6$testsalt$short", "!", HASH + "\nagain", ""]
)
def test_invalid_hash_errors_do_not_disclose_input(value: str) -> None:
    with patch("sys.stdin", io.StringIO(value)), pytest.raises(ValueError) as exc:
        guidance.password_hash(
            settings(unattended=True, root_password_hash_file=Path("-"))
        )
    if value:
        assert value not in str(exc.value)


@pytest.mark.parametrize("via_stdin", [True, False])
def test_plaintext_reaches_only_openssl_stdin(tmp_path: Path, via_stdin: bool) -> None:
    password = "  pass $ word  "
    path = tmp_path / "password file"
    path.write_text(password + "\n", encoding="utf-8")
    args = settings(
        unattended=True, root_password_file=Path("-" if via_stdin else str(path))
    )
    with (
        patch("sys.stdin", io.StringIO(password)),
        patch("getpass.getpass", side_effect=AssertionError),
        patch.object(subprocess, "check_output", return_value=HASH + "\n") as openssl,
    ):
        assert guidance.password_hash(args) == HASH
    assert openssl.call_args.args[0] == ["openssl", "passwd", "-6", "-stdin"]
    assert openssl.call_args.kwargs["input"] == password + "\n"


@pytest.mark.parametrize(
    "invalid", ["short", "separate\nlines", "bad\x00password", "é" * 129]
)
def test_bad_plaintext_rejected_without_disclosure(invalid: str) -> None:
    with (
        patch("sys.stdin", io.StringIO(invalid)),
        patch.object(subprocess, "check_output", side_effect=AssertionError),
        pytest.raises(ValueError) as exc,
    ):
        guidance.password_hash(settings(unattended=True, root_password_file=Path("-")))
    assert invalid not in str(exc.value)


def test_unattended_never_falls_back_to_getpass() -> None:
    with (
        patch("sys.stdin.isatty", return_value=True),
        patch("getpass.getpass", side_effect=AssertionError),
        pytest.raises(ValueError, match="root-password-hash-file"),
    ):
        guidance.password_hash(settings(unattended=True))


def test_interactive_password_confirmation() -> None:
    with (
        patch("sys.stdin.isatty", return_value=True),
        patch("getpass.getpass", side_effect=["new passphrase", "typo passphrase"]),
        pytest.raises(ValueError, match="must match"),
    ):
        guidance.password_hash(settings())


def test_decline_by_default() -> None:
    with patch("builtins.input", return_value=""):
        assert not guidance.confirm_continue()


def test_retry_pasted_key_and_file_before_disk_selection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public = tmp_path / "admin.pub"
    public.write_text("ssh-ed25519 not-a-key", encoding="utf-8")
    args = settings(fqdn="pve.example.org", email="ops@example.org")
    entries = ["ssh-ed25519 typo", str(public), KEY + " valid comment", "", "1 2"]
    with patch("builtins.input", side_effect=entries):
        guide(args)
    preview = capsys.readouterr().out
    assert preview.count("ssh-keygen could not read") == 2
    assert preview.index("ssh-keygen could not read") < preview.index("SSD SN1")
    assert args.ssh_public_key == KEY


def test_missing_key_tool_stops_guide_after_one_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    args = settings(fqdn="pve.example.org", email="ops@example.org")
    with (
        patch("builtins.input", side_effect=[KEY]) as prompt,
        pytest.raises(FileNotFoundError) as error,
    ):
        guide(args)
    prompt.assert_called_once()
    assert "ssh-keygen" in str(error.value) and "pve-install-hetzner prepare" in str(
        error.value
    )
    captured = capsys.readouterr()
    assert KEY not in str(error.value) + captured.out + captured.err


def test_missing_openssl_reports_prepare_and_preserves_hash_workflow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    password = "private test credential"
    with (
        patch("sys.stdin", io.StringIO(password)),
        pytest.raises(FileNotFoundError) as error,
    ):
        guidance.password_hash(settings(unattended=True, root_password_file=Path("-")))
    assert "openssl" in str(error.value) and "pve-install-hetzner prepare" in str(
        error.value
    )
    assert "access.root-password-hash-file" in str(error.value)
    with patch("sys.stdin", io.StringIO(HASH)):
        assert (
            guidance.password_hash(
                settings(unattended=True, root_password_hash_file=Path("-"))
            )
            == HASH
        )
    captured = capsys.readouterr()
    assert password not in str(error.value) + captured.out + captured.err
    assert HASH not in str(error.value) + captured.out + captured.err


def test_edit_file_identity_key_disks_and_credential_reference(tmp_path: Path) -> None:
    public = tmp_path / "new.pub"
    public.write_text(KEY, encoding="utf-8")
    source = tmp_path / "answers.toml"
    source.write_text(
        'host.fqdn = "before.example.org"\nhost.email = "ops@example.org"\n'
        f'access.ssh-public-key = "{KEY}"\n'
        f'storage.disks = ["{DISKS[0][0]}", "{DISKS[1][0]}"]\n'
        'access.root-password-file = "old.password"\n',
        encoding="utf-8",
    )
    args = argparse.Namespace(action="plan", unattended=False, answer_file=source)
    load_answers(args)
    credential = tmp_path / "new.hash"
    edits = [
        "fqdn",
        "after.example.org",
        "email",
        "new@example.org",
        "ssh-key",
        str(public),
        "disk",
        "2 1",
        "credential",
        "hash",
        str(credential),
        "",
    ]
    with (
        patch("builtins.input", side_effect=edits),
        patch.object(guidance, "_credential_line", side_effect=AssertionError),
    ):
        guide(args)
    assert (args.fqdn, args.email) == ("after.example.org", "new@example.org")
    assert args.ssh_key == public and args.ssh_public_key is None
    assert args.disk == [DISKS[1][0], DISKS[0][0]]
    assert (
        args.root_password_hash_file == credential and args.root_password_file is None
    )
