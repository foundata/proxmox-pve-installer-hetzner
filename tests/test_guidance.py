# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise guided answer-file settings and unattended credential handling."""

import argparse
import io
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from pve_install_hetzner import guidance, terminal
from pve_install_hetzner.answer_files import field_name, load_answers, save_answers

DISKS = [
    ("/dev/disk/by-id/wwn-1", "SSD SN1 250 GB"),
    ("/dev/disk/by-id/wwn-2", "SSD SN2 250 GB"),
]
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f"
HASH = "$6$testsalt$" + "a" * 86


def settings(**fields: object) -> argparse.Namespace:
    args = argparse.Namespace(action="install", unattended=False, answer_file=None)
    load_answers(args)
    args.gateway = "pve"
    for name, value in fields.items():
        setattr(args, name, value)
    return args


def guide(args: argparse.Namespace, *, interactive: bool = True) -> None:
    guidance.complete_options(
        args,
        interactive=interactive,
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
        "",
        KEY,
        "target-firmware",
        "uefi",
        "web-access",
        "ssh-tunnel",
        "timezone",
        "UTCjj",
        "bErLiN",
        "",
        "pin-nic",
        "02:00:00:00:00:03=nic1",
        "uplink-bridge",
        "wan_hetz01",
        "guest-bridge",
        "lan_0",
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
    assert args.web_access == "ssh-tunnel"
    assert args.target_firmware == "uefi"
    assert args.layout == "zfs-mirror"
    assert args.timezone == "Europe/Berlin"
    assert args.pin_nic == ["02:00:00:00:00:03=nic1"]
    assert (args.uplink_bridge, args.guest_bridge) == ("wan_hetz01", "lan_0")
    assert args.disk == [DISKS[1][0], DISKS[0][0]]
    preview = capsys.readouterr().err
    assert "SSD SN1 250 GB" in preview
    assert (
        "! No matching timezone. Try a city such as Berlin.\n\n\n? Timezone [UTC]"
        in preview
    )
    assert (
        "none\nrescue2 02:00:00:00:00:03 (unpinned)\n\n\n? Additional NIC pins"
        in preview
    )
    assert "Disk boot mode" in preview and "uefi" in preview


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ([""], "UTC"),
        (["America/New_York"], "America/New_York"),
        (["New York", ""], "America/New_York"),
        (["?", "back", "Europe", "Europe/Berlin"], "Europe/Berlin"),
        (["?", ""], "UTC"),
    ],
)
def test_timezone_editor(answers: list[str], expected: str) -> None:
    with patch("builtins.input", side_effect=answers):
        assert guidance._choose_timezone("UTC") == expected


def test_revise_layout_from_disk_prompt(tmp_path: Path) -> None:
    args = settings(email="ops@example.org")
    public = tmp_path / "work key.pub"
    public.write_text(KEY, encoding="utf-8")
    entries = [
        "bad_host",
        "node.example.org",
        "file",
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
            disk_inventory=never,
            nic_inventory=never,
        )
    assert args.timezone == "UTC"
    assert args.web_access == "public"
    assert args.uplink_name == "nic0"
    assert (args.uplink_bridge, args.guest_bridge) == ("hetzwan0", "vmbr0")
    assert args.guest_subnet == "192.168.200.0/24"
    assert args.zone is None and args.ipv6 is None


@pytest.mark.parametrize(
    ("version", "public", "private"),
    [
        ("schema-version=1", "vmbr0", "vmbr1"),
        ("schema-version=2", "wanbr01", "vmbr0"),
    ],
)
def test_legacy_network_defaults_survive_review_and_save(
    tmp_path: Path, version: str, public: str, private: str
) -> None:
    path = tmp_path / "older.toml"
    path.write_text(version + '\nnetwork.guest-ipv6 = "2001:db8:1:2::/80"')
    args = argparse.Namespace(answer_file=path)
    load_answers(args)
    args.fqdn, args.email, args.ssh_public_key = (
        "pve.example.org",
        "ops@example.org",
        KEY,
    )
    args.disk = [d[0] for d in DISKS]
    guide(args, interactive=False)
    save_answers(args, path)
    load_answers(args)
    assert args.schema_version == 2 and args.gateway is None
    assert (args.uplink_bridge, args.guest_bridge) == (public, private)
    assert args.guest_subnet == "192.168.20.0/24"
    assert args.guest_ipv6 == "2001:db8:1:2::/80"


def test_settings_menu_aligns_values_across_groups(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = settings(
        fqdn="pve.example.org",
        email="ops@example.org",
        ssh_public_key=KEY,
        disk=[d[0] for d in DISKS],
        gateway="firewall-vm",
    )
    guide(args, interactive=False)
    args.disk = []
    with patch("builtins.input", return_value="continue"):
        guidance.edit_settings(args, None, None, lambda: DISKS)
    lines = capsys.readouterr().err.splitlines()
    columns = []
    for label, value in (
        ("Fully qualified hostname", "pve.example.org"),
        ("Installation disks (in order)", "none"),
        ("Firewall transit IPv4 subnet", "192.168.199.0/30"),
        ("Timezone", "UTC"),
    ):
        line = next(line for line in lines if label in line)
        assert line.endswith(value)
        start = line.rindex(value)
        assert start >= line.index(label) + len(label) + 2
        columns.append(start)
    assert len(set(columns)) == 1


def test_choose_firewall_gateway_and_switch_back_preserves_drafts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = settings(
        fqdn="pve.example.org",
        email="ops@example.org",
        ssh_public_key=KEY,
        disk=[d[0] for d in DISKS],
        gateway=None,
    )
    entries = [
        "firewall-vm",
        "transit-subnet",
        "192.168.222.0/30",
        "host-ping",
        "no",
        "host-tcp-ports",
        "22 2222",
        "ipv6",
        "host-and-guests",
        "",  # a routed IPv6 address or prefix is now mandatory
        "routed-ipv6",
        "2001:db8::100",
        "gateway",
        "pve",
        "gateway",
        "firewall-vm",
        "",
    ]
    with patch("builtins.input", side_effect=entries):
        guide(args)
    menu = capsys.readouterr().err
    assert "Which gateway should workload VMs use?" in menu
    assert (
        "PVE gateway, flat network" in menu
        and "Firewall gateway, optional subnetting" in menu
    )
    assert "supply at least one routed IPv6 address" in menu
    assert args.guest_subnet is None and args.guest_bridge == "lan0"
    assert args.zone == "zone0" and args.wan_vnet == "fw0wan"
    assert args.transit_subnet == "192.168.222.0/30"
    assert args.ipv6 == "host-and-guests" and args.routed_ipv6 == ["2001:db8::100/128"]
    args.answer_file = tmp_path / "reviewed.toml"
    save_answers(args, args.answer_file)
    load_answers(args)
    guide(args, interactive=False)
    assert args.host_tcp_ports == [22, 2222] and args.host_ping is False


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"gateway": "firewall-vm", "guest_subnet": "192.168.1.0/24"}, "incompatible"),
        ({"gateway": "pve", "host_ping": False}, "incompatible"),
        ({"gateway": "firewall-vm", "guest_bridge": "lan_0"}, "SDN"),
        ({"gateway": "firewall-vm", "transit_subnet": "192.168.1.0/24"}, "/30"),
        (
            {"gateway": "firewall-vm", "ipv6": "host-and-guests"},
            "network.firewall.routed-ipv6",
        ),
        (
            {
                "gateway": "firewall-vm",
                "ipv6": "host-only",
                "routed_ipv6": ["2001:db8::100"],
            },
            "incompatible",
        ),
        ({"ipv6": "automatic"}, "network.ipv6"),
    ],
)
def test_conflicting_or_incomplete_schema_three_network_answers(
    fields: dict[str, object], error: str
) -> None:
    args = settings(
        fqdn="pve.example.org",
        email="ops@example.org",
        ssh_public_key=KEY,
        disk=[d[0] for d in DISKS],
        **fields,
    )
    with pytest.raises(ValueError, match=error):
        guide(args, interactive=False)


def test_complete_answer_file_with_invalid_gateway_values_is_editable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "fix.toml"
    path.write_text(
        'schema-version = 3\nhost.fqdn = "pve.example.org"\nhost.email = "ops@example.org"\n'
        f'access.ssh-public-key = "{KEY}"\nstorage.disks = ["/dev/a", "/dev/b"]\n'
        'network.gateway = "firewall-vm"\nnetwork.ipv6 = "typo"\n'
        'network.firewall.transit-subnet = "192.168.222.0/24"\n'
    )
    args = argparse.Namespace(answer_file=path)
    load_answers(args)
    entries = [
        "ipv6",
        "host-and-guests",
        "transit-subnet",
        "bad",
        "192.168.222.0/30",
        "",
        "routed-ipv6",
        "2001:db8::80",
        "",
    ]
    with patch("builtins.input", side_effect=entries):
        guide(args)
    assert (args.ipv6, args.transit_subnet) == ("host-and-guests", "192.168.222.0/30")
    assert args.routed_ipv6 == ["2001:db8::80/128"]
    assert "network.ipv6 must be" in capsys.readouterr().err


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


def test_interactive_password_confirmation(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch("sys.stdin.isatty", return_value=True),
        patch.object(terminal, "keyboard", return_value=False),
        patch("getpass.getpass", side_effect=["new passphrase", "typo passphrase"]),
        pytest.raises(ValueError, match="must match"),
    ):
        guidance.password_hash(settings())
    prompts = capsys.readouterr().err
    assert "? New root password (input is hidden)" in prompts
    assert "? Confirm new password (input is hidden)" in prompts


def test_keyboard_password_shows_asterisks_while_preserving_input() -> None:
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output.plain_text import PlainTextOutput

    display = io.StringIO()
    output = PlainTextOutput(display)
    password = "sample passphrase"
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=output),
        patch.object(terminal, "keyboard", return_value=True),
        patch.object(terminal, "create_output", return_value=output),
    ):
        for label in ("New root password", "Confirm new password"):
            pipe.send_text(password + "x\x7f\r")
            assert terminal.ask(label, hidden=True) == password
    transcript = display.getvalue()
    assert transcript.count("*" * len(password)) >= 2
    assert password not in transcript


def test_retry_pasted_key_and_file_before_disk_selection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public = tmp_path / "admin.pub"
    public.write_text("ssh-ed25519 not-a-key", encoding="utf-8")
    args = settings(fqdn="pve.example.org", email="ops@example.org")
    entries = [
        "",
        "ssh-ed25519 typo",
        "file",
        str(public),
        "",
        KEY + " valid comment",
        "",
        "1,2",
    ]
    with patch("builtins.input", side_effect=entries):
        guide(args)
    preview = capsys.readouterr().err
    assert preview.count("ssh-keygen could not read") == 2
    assert preview.index("ssh-keygen could not read") < preview.index("SSD SN1")
    assert args.ssh_public_key == KEY


def test_missing_key_tool_stops_guide_after_one_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    args = settings(fqdn="pve.example.org", email="ops@example.org")
    with (
        patch("builtins.input", side_effect=["", KEY]) as prompt,
        pytest.raises(FileNotFoundError) as error,
    ):
        guide(args)
    assert prompt.call_count == 2
    assert "ssh-keygen" in str(error.value) and "openssh-client" in str(error.value)
    captured = capsys.readouterr()
    assert KEY not in str(error.value) + captured.out + captured.err


def test_missing_openssl_preserves_hash_workflow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    password = "private test credential"
    with (
        patch("sys.stdin", io.StringIO(password)),
        pytest.raises(FileNotFoundError) as error,
    ):
        guidance.password_hash(settings(unattended=True, root_password_file=Path("-")))
    assert "openssl" in str(error.value)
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


def test_keyboard_disk_order_after_toggle_and_revisit() -> None:
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    up, down = "\x1b[A", "\x1b[B"
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
        patch.object(terminal, "keyboard", return_value=True),
        patch.object(terminal, "create_output", return_value=DummyOutput()),
    ):
        # Enter with too few disks, then remove and reselect the first member.
        pipe.send_text(" " + "\r" + down + " " + up + "  " + "\r")
        result = guidance.select_disks("zfs-mirror", lambda: DISKS, [])
        assert result == [DISKS[1][0], DISKS[0][0]]
        pipe.send_text("\r")
        assert guidance.select_disks("zfs-mirror", lambda: DISKS, result) == result
        pipe.send_text("\x1b")
        assert guidance.select_disks("zfs-mirror", lambda: DISKS, result) is None


def test_private_key_paste_does_not_leak_into_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "-----BEGIN OPENSSH PRIVATE KEY-----\nsecret-material\n-----END OPENSSH PRIVATE KEY-----"
    args = settings(fqdn="pve.example.net", email="ops@example.org")
    with patch("builtins.input", side_effect=["", secret, "", KEY, "", "2, 1"]):
        guide(args)
    result = capsys.readouterr()
    assert not result.out
    assert "This is a private key" in result.err
    lines = result.err.splitlines()
    verified = next(
        i
        for i, line in enumerate(lines)
        if line.startswith("» Verified SSH key ssh-ed25519 SHA256:")
    )
    assert lines[verified + 1 : verified + 4] == ["", "", "? Installation settings"]
    assert "secret-material" not in result.err and KEY not in result.err
    assert args.disk == [DISKS[1][0], DISKS[0][0]]


def test_plain_prompt_separates_question_input_and_next_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def enter(_prompt: str) -> str:
        assert capsys.readouterr().err.endswith(
            "(developed by foundata)\n"
            "Preview the installation settings. Missing tools may be installed in rescue. "
            "The server's disks are only inspected.\n\n\n"
            "? Guest IPv4 subnet [10.20.0.0/24]\n"
        )
        return ""

    with (
        patch.object(terminal, "keyboard", return_value=False),
        patch("builtins.input", side_effect=enter),
    ):
        terminal.welcome(preview=True)
        assert (
            terminal.ask("Guest IPv4 subnet", default="10.20.0.0/24") == "10.20.0.0/24"
        )
    terminal.tell("Next step")
    assert capsys.readouterr().err == "Next step\n"


def test_edit_file_identity_key_disks_and_credential_reference(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    public = tmp_path / "new.pub"
    public.write_text(KEY, encoding="utf-8")
    source = tmp_path / "answers.toml"
    source.write_text(
        "schema-version = 1\n"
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
        "file",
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
        guide(args, interactive=False)
        guidance.edit_settings(args, None, None, lambda: DISKS)
    assert (args.fqdn, args.email) == ("after.example.org", "new@example.org")
    assert args.ssh_key == public and args.ssh_public_key is None
    assert args.disk == [DISKS[1][0], DISKS[0][0]]
    menu = capsys.readouterr().err
    assert "? Fully qualified hostname (e.g. pve.example.com)" in menu
    for first, second in (DISKS, DISKS[::-1]):
        assert (
            f"Installation disks (in order)\n  1: {first[0]}\n  2: {second[0]}\n"
            in menu
        )
    assert (
        args.root_password_hash_file == credential and args.root_password_file is None
    )


def test_allowlist_missing_sources_are_prompted_without_reading_credentials() -> None:
    args = settings(
        fqdn="pve.example.org",
        email="a@example.org",
        ssh_public_key=KEY,
        disk=[d[0] for d in DISKS],
        web_access="allowlist",
    )
    with patch("builtins.input", side_effect=["bad", "203.0.113.0/24", ""]):
        guide(args)
    assert args.web_allow_from == ["203.0.113.0/24"]


def test_allowlist_missing_sources_reported_with_other_missing_answers() -> None:
    args = settings(web_access="allowlist", unattended=True)
    with (
        patch("builtins.input", side_effect=AssertionError),
        pytest.raises(ValueError) as exc,
    ):
        guide(args, interactive=False)
    for name in ("fqdn", "disk", "web_allow_from", "root_password_file"):
        assert field_name(name) in str(exc.value)


def test_editing_web_mode_collects_sources_and_clears_them_for_tunnel() -> None:
    args = settings(
        fqdn="pve.example.org",
        email="a@example.org",
        ssh_public_key=KEY,
        disk=[d[0] for d in DISKS],
    )
    guide(args, interactive=False)
    with patch(
        "builtins.input", side_effect=["web-access", "allowlist", "2001:db8::/48", ""]
    ):
        guidance.edit_settings(args, None, None, lambda: DISKS)
    assert args.web_allow_from == ["2001:db8::/48"]
    with patch("builtins.input", side_effect=["web-access", "ssh-tunnel", ""]):
        guidance.edit_settings(args, None, None, lambda: DISKS)
    assert args.web_access == "ssh-tunnel" and args.web_allow_from == []


@pytest.mark.parametrize("action", ["plan", "install"])
@pytest.mark.parametrize(
    "selection,expected",
    [
        (["latest"], "latest"),
        (["9.2-1"], "9.2-1"),
        (["newer", "10.0-1", "9.10-2"], "9.10-2"),
    ],
)
def test_wizard_version_choice_survives_save(
    action: str,
    selection: list[str],
    expected: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = settings(
        action=action,
        fqdn="pve.example.org",
        email="ops@example.org",
        ssh_public_key=KEY,
        disk=[d[0] for d in DISKS],
    )
    guide(args, interactive=False)
    with patch("builtins.input", side_effect=["pve-version", *selection, "continue"]):
        guidance.edit_settings(args, None, None, lambda: DISKS)
    menu = capsys.readouterr().err
    assert "Latest supported" in menu and "9.0-1" not in menu
    args.answer_file = tmp_path / "reviewed.toml"
    save_answers(args, args.answer_file)
    load_answers(args)
    assert args.pve_version == expected
