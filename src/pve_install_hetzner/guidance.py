# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collect rescue installer settings and keep root credentials off the command line."""

import argparse
import getpass
import ipaddress
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from .answer_files import field_name
from .hetzner_network import (
    NetworkOptionError,
    guest_ipv4_network,
    parse_nic_pin,
    validate_interface_name,
)
from .storage import DEFAULT_LAYOUT, validate_disk_count

type Inventory = Callable[[], Sequence[tuple[str, str]]]

_OPTION_GROUPS = {
    "Node": ("fqdn", "email", "ssh_key", "credential"),
    "Storage and boot": ("disk", "layout", "target_firmware", "iso"),
    "Network": ("uplink_name", "pin_nic", "guest_subnet", "guest_ipv6"),
    "System": ("timezone", "repository"),
}


def _validate_identity(field: str, value: str) -> None:
    """Validate the operator-supplied name and contact address."""
    if field == "fqdn":
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if len(value) > 253 or not re.fullmatch(rf"{label}(?:\.{label})+", value):
            raise ValueError("use a lowercase, fully qualified DNS hostname")
    elif not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        raise ValueError("enter a notification email address")


def _option(
    name: str, value: str, choices: dict[str, Sequence[str]]
) -> str | Path | list[str] | None:
    """Parse and validate an optional setting entered in the guide."""
    if name in choices and value not in choices[name]:
        raise ValueError("choose one of " + ", ".join(choices[name]))
    if name == "timezone":
        zoneinfo = Path("/usr/share/zoneinfo")
        zone = zoneinfo / value
        if Path(value).is_absolute() or not (
            zone.resolve().is_relative_to(zoneinfo) and zone.is_file()
        ):
            raise ValueError("use an installed IANA timezone")
    elif name == "iso":
        return Path(value) if value else None
    elif name == "pin_nic":
        pins = value.split()
        for spec in pins:
            parse_nic_pin(spec)
        return pins
    elif name == "uplink_name":
        validate_interface_name(value)
    elif name == "guest_ipv6":
        if not value:
            return None
        ipaddress.IPv6Network(value)
    elif name == "guest_subnet":
        guest_ipv4_network(value)
    return value


def _display_setting(args: argparse.Namespace, name: str) -> str:
    if name == "ssh_key":
        return str(
            args.ssh_key
            or ("Inline public key" if args.ssh_public_key else "not selected")
        )
    if name == "credential":
        if args.root_password_hash_file:
            return f"Hash file: {args.root_password_hash_file}"
        if args.root_password_file:
            return f"Password file: {args.root_password_file}"
        return "Prompt at installation"
    value = getattr(args, name)
    if isinstance(value, list):
        value = " ".join(value)
    return str(value or ("download" if name == "iso" else "none"))


def _edit_options(
    args: argparse.Namespace,
    choices: dict[str, Sequence[str]],
    nic_inventory: Callable[[], str] | None,
    validate_network: Callable[[], object] | None,
    disk_inventory: Inventory,
) -> None:
    """Review and edit the effective answer-file settings."""
    by_flag = {
        name.replace("_", "-"): name
        for group in _OPTION_GROUPS.values()
        for name in group
    }
    while True:
        for group, names in _OPTION_GROUPS.items():
            print(f"{group}:")
            for option in names:
                print(f"  {option.replace('_', '-')}  {_display_setting(args, option)}")
        flag = input("Option to edit (Enter to accept): ").strip()
        if not flag:
            try:
                if validate_network:
                    validate_network()
            except NetworkOptionError as exc:
                print(
                    f"{exc}. Edit "
                    + " or ".join(field_name(option) for option in exc.options)
                )
                continue
            return
        name = by_flag.get(flag)
        if not name:
            print("Choose a setting from the list.")
            continue
        if name == "disk":
            selected = _select_disks(args.layout, disk_inventory)
            if selected is not None:
                args.disk = selected
            continue
        if name == "ssh_key":
            _prompt_public_key(args)
            continue
        if name == "credential":
            source = input("Credential source (prompt, hash, file): ").strip()
            if source not in ("prompt", "hash", "file"):
                print("Choose prompt, hash or file.")
                continue
            path = None
            if source != "prompt":
                entered = input("Credential file path (or - for stdin): ").strip()
                if not entered:
                    print("Enter a credential file path.")
                    continue
                path = Path(entered)
            args.root_password_hash_file = path if source == "hash" else None
            args.root_password_file = path if source == "file" else None
            continue
        hint = ", ".join(choices.get(name, ()))
        if name == "pin_nic":
            if nic_inventory:
                print(nic_inventory())
            hint = "space-separated MAC=NAME mappings, empty for none"
        if name in ("guest_ipv6", "iso"):
            hint = "empty for default"
        value = input(f"{flag}{f' ({hint})' if hint else ''}: ").strip()
        try:
            if name in ("fqdn", "email"):
                _validate_identity(name, value)
                setattr(args, name, value)
            else:
                setattr(args, name, _option(name, value, choices))
        except ValueError as exc:
            print(exc)


def _select_disks(layout: str, inventory: Inventory) -> list[str] | None:
    """Choose numbered whole disks explicitly in the order they will be attached."""
    disks = inventory()
    if not disks:
        raise ValueError("no eligible installation disks found")
    for index, (path, details) in enumerate(disks, 1):
        print(f"  {index}. {path}  {details}")
    while True:
        entries = input(
            f"Disk numbers for {layout}, in order, or 'back' to review settings: "
        ).split()
        if entries == ["back"]:
            return None
        try:
            if not entries or any(
                not entry.isascii() or not entry.isdecimal() for entry in entries
            ):
                raise ValueError("enter disk numbers from the list")
            numbers = [int(entry) for entry in entries]
            if len(set(numbers)) != len(numbers) or any(
                not 1 <= n <= len(disks) for n in numbers
            ):
                raise ValueError("choose distinct disk numbers from the list")
            validate_disk_count(layout, len(numbers))
        except ValueError as exc:
            print(exc)
            continue
        return [disks[n - 1][0] for n in numbers]


def read_public_key(args: argparse.Namespace) -> str:
    """Validate one OpenSSH public key and discard its optional comment."""
    contents: str = args.ssh_public_key or ""
    if args.ssh_key:
        try:
            contents = args.ssh_key.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise ValueError("cannot read the OpenSSH public key file") from None
    contents = contents.strip()
    fields = contents.split(maxsplit=2)
    if len(fields) < 2 or len(contents.splitlines()) != 1:
        raise ValueError("supply one OpenSSH public key")
    if not fields[0].startswith(("ssh-", "ecdsa-", "sk-")):
        raise ValueError("expected a public key without authorized_keys options")
    key = " ".join(fields[:2])
    try:
        result = subprocess.run(
            ["ssh-keygen", "-lf", "-"],
            input=key + "\n",
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except FileNotFoundError:
        raise FileNotFoundError(
            "OpenSSH key validation requires ssh-keygen. "
            "Run 'pve-install-hetzner prepare' in rescue and retry."
        ) from None
    if result.returncode:
        raise ValueError("ssh-keygen could not read this OpenSSH public key")
    return key


def _prompt_public_key(args: argparse.Namespace) -> None:
    """Retry malformed input before continuing to the disk and network settings."""
    while True:
        entered = input("OpenSSH public key or public key file: ").strip()
        args.ssh_public_key = entered
        args.ssh_key = None
        fields = entered.split(maxsplit=1)
        if len(fields) < 2 or not fields[0].startswith(("ssh-", "ecdsa-", "sk-")):
            try:
                args.ssh_key = Path(entered).expanduser()
            except RuntimeError:
                print("Cannot expand the home directory in that public key path.")
                continue
        try:
            key = read_public_key(args)
        except ValueError as exc:
            print(exc)
            continue
        args.ssh_public_key = None if args.ssh_key else key
        return


def complete_options(
    args: argparse.Namespace,
    *,
    interactive: bool,
    layouts: Sequence[str],
    disk_inventory: Inventory,
    nic_inventory: Callable[[], str] | None = None,
    validate_network: Callable[[], object] | None = None,
) -> None:
    """Resolve settings for a plan or install and guide incomplete terminal requests."""
    missing = [field_name(n) for n in ("fqdn", "email", "disk") if not getattr(args, n)]
    if not (args.ssh_key or args.ssh_public_key):
        missing.append(f"{field_name('ssh_key')} or {field_name('ssh_public_key')}")
    if getattr(args, "unattended", False) and not (
        args.root_password_file or args.root_password_hash_file
    ):
        missing.append(
            f"{field_name('root_password_file')} or {field_name('root_password_hash_file')}"
        )
    if missing and not interactive:
        raise ValueError("missing required answers: " + ", ".join(missing))

    defaults: dict[str, str | list[str] | None] = {
        "layout": DEFAULT_LAYOUT,
        "target_firmware": "auto",
        "iso": None,
        "uplink_name": "nic0",
        "pin_nic": [],
        "guest_subnet": "192.168.20.0/24",
        "guest_ipv6": None,
        "timezone": "UTC",
        "repository": "no-subscription",
    }
    choices = {
        "layout": layouts,
        "target_firmware": ("auto", "bios", "uefi"),
        "repository": ("enterprise", "no-subscription"),
    }
    for name, default in defaults.items():
        value = getattr(args, name)
        if value is None:
            setattr(args, name, default)
        elif name == "pin_nic":
            for pin in value:
                parse_nic_pin(pin)
        else:
            _option(name, str(value), choices)
    for field, label in (
        ("fqdn", "Fully qualified hostname"),
        ("email", "Notification email"),
    ):
        if getattr(args, field):
            _validate_identity(field, getattr(args, field))
            continue
        while True:
            entered = input(f"{label}: ").strip()
            try:
                _validate_identity(field, entered)
            except ValueError as exc:
                print(exc)
                continue
            setattr(args, field, entered)
            break
    if not (args.ssh_public_key or args.ssh_key):
        _prompt_public_key(args)
    if interactive:
        while True:
            _edit_options(
                args, choices, nic_inventory, validate_network, disk_inventory
            )
            if args.disk:
                try:
                    validate_disk_count(args.layout, len(args.disk))
                except ValueError as exc:
                    print(str(exc))
                else:
                    break
            selected = _select_disks(args.layout, disk_inventory)
            if selected:
                args.disk = selected
                break
    validate_disk_count(args.layout, len(args.disk))


def confirm_continue() -> bool:
    """Ask whether to advance past the preview, defaulting to a safe exit."""
    return input("Continue with this installation? [y/N] ").strip().lower() in (
        "y",
        "yes",
    )


def _credential_line(file: Path) -> str:
    """Read exactly one bounded UTF-8 line, preserving any surrounding spaces."""
    if file == Path("-") and sys.stdin.isatty():
        raise ValueError("pipe the root credential to standard input or use a file")
    try:
        if file == Path("-"):
            contents = sys.stdin.read(4097)
        else:
            with file.open(encoding="utf-8", newline="") as stream:
                contents = stream.read(4097)
    except OSError:
        raise ValueError("cannot read the specified root credential source") from None
    except UnicodeError:
        raise ValueError("the root credential must be UTF-8 text") from None
    value = contents.removesuffix("\n")
    if value != contents:
        value = value.removesuffix("\r")
    if not value or len(contents) > 4096 or any(c in value for c in "\r\n\x00"):
        raise ValueError("supply one nonempty line for the root credential")
    return value


def password_hash(args: argparse.Namespace) -> str:
    """Load a crypt password hash or hash a plaintext credential over a private pipe."""
    if args.root_password_hash_file and args.root_password_file:
        raise ValueError("supply only one root password source")
    if args.root_password_hash_file:
        hashed = _credential_line(args.root_password_hash_file)
        # libxcrypt formats accepted for local PAM accounts on Debian.
        base64 = r"[./0-9A-Za-z]"
        rounds_and_salt = rf"(?:rounds=[1-9][0-9]{{3,8}}\$)?{base64}{{1,16}}\$"
        formats = (
            rf"\$6\${rounds_and_salt}{base64}{{86}}",
            rf"\$5\${rounds_and_salt}{base64}{{43}}",
            rf"\$y\${base64}+\${base64}{{0,86}}\${base64}{{43}}",
            rf"\$7\${base64}{{11,97}}\${base64}{{43}}",
            rf"\$2[aby]\$(?:0[4-9]|[12][0-9]|3[01])\${base64}{{53}}",
        )
        if not any(re.fullmatch(fmt, hashed) for fmt in formats):
            raise ValueError("expected a Linux crypt password hash in the hash file")
        return hashed
    if args.root_password_file:
        password = _credential_line(args.root_password_file)
    else:
        if args.unattended or not sys.stdin.isatty():
            raise ValueError(
                f"provide {field_name('root_password_hash_file')} or {field_name('root_password_file')}"
            )
        password = getpass.getpass("New root password for Proxmox PAM login: ")
        if password != getpass.getpass("Confirm new password: "):
            raise ValueError("root passwords must match")
    if len(password) < 8:
        raise ValueError("root password must contain at least eight characters")
    # openssl passwd silently truncates lines beyond 256 bytes.
    if len(password.encode("utf-8")) > 256 or any(c in password for c in "\r\n\x00"):
        raise ValueError("root password must fit one line of at most 256 UTF-8 bytes")
    try:
        return subprocess.check_output(
            ["openssl", "passwd", "-6", "-stdin"],
            encoding="utf-8",
            input=password + "\n",
            timeout=10,
        ).strip()
    except FileNotFoundError:
        raise FileNotFoundError(
            "Hashing a plaintext root password requires openssl. "
            "Run 'pve-install-hetzner prepare' in rescue and retry, "
            "or set access.root-password-hash-file in the answer file."
        ) from None
