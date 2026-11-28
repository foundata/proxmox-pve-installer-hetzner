# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collect rescue installer settings and keep root credentials off the command line."""

import argparse
import ipaddress
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from . import terminal
from .answer_files import field_name
from .hetzner_network import (
    DEFAULT_GUEST_BRIDGE,
    DEFAULT_UPLINK_BRIDGE,
    NetworkOptionError,
    guest_ipv4_network,
    parse_nic_pin,
    validate_bridge_name,
    validate_interface_name,
)
from .storage import DEFAULT_LAYOUT, LAYOUTS, validate_disk_count
from .web_access import validate_web_sources, web_mode_sources

type Inventory = Callable[[], Sequence[tuple[str, str]]]

WEB_ACCESS = {
    "public": "Direct HTTPS on all host addresses",
    "allowlist": "Direct HTTPS from specified sources",
    "ssh-tunnel": "SSH tunnel only (loopback)",
}

_OPTION_GROUPS = {
    "Node": ("fqdn", "email", "ssh_key", "credential"),
    "Storage and boot": ("disk", "layout", "target_firmware", "iso"),
    "Network": (
        "uplink_name",
        "uplink_bridge",
        "guest_bridge",
        "pin_nic",
        "guest_subnet",
        "guest_ipv6",
        "web_access",
        "web_allow_from",
    ),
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


def _option(name: str, value: str) -> str | Path | list[str] | None:
    """Parse and validate an optional setting entered in the guide."""
    if name in _CHOICES and value not in _CHOICES[name]:
        raise ValueError("choose one of " + ", ".join(_CHOICES[name]))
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
    elif name == "web_allow_from":
        return validate_web_sources(value.split())
    elif name == "uplink_name":
        validate_interface_name(value)
    elif name in ("uplink_bridge", "guest_bridge"):
        validate_bridge_name(value)
    elif name == "guest_ipv6":
        if not value:
            return None
        ipaddress.IPv6Network(value)
    elif name == "guest_subnet":
        guest_ipv4_network(value)
    return value


_LABELS = {
    "fqdn": "Fully qualified hostname",
    "email": "Notification email",
    "ssh_key": "Root SSH public key",
    "credential": "Root credential source",
    "disk": "Installation disks (in order)",
    "layout": "Storage layout",
    "target_firmware": "Disk boot mode",
    "iso": "Installation ISO",
    "uplink_name": "Physical uplink name",
    "uplink_bridge": "Public uplink bridge",
    "guest_bridge": "Private guest bridge",
    "pin_nic": "Additional NIC pins",
    "guest_subnet": "Guest IPv4 subnet",
    "guest_ipv6": "Routed guest IPv6 prefix",
    "web_access": "Web interface access",
    "web_allow_from": "Allowed web client networks",
    "timezone": "Timezone",
    "repository": "Package repository",
}
_CHOICES = {
    "web_access": tuple(WEB_ACCESS),
    "layout": tuple(LAYOUTS),
    "target_firmware": ("auto", "bios", "uefi"),
    "repository": ("enterprise", "no-subscription"),
}


def _choose_timezone(current: str) -> str:
    """Search the local country timezone table used by the Proxmox installer."""
    names = {"UTC"}
    with Path("/usr/share/zoneinfo/zone.tab").open(encoding="utf-8") as table:
        for line in table:
            if line.strip() and not line.lstrip().startswith("#"):
                names.add(line.split()[2])

    terminal.tell("Use a timezone such as Europe/Berlin or America/New_York.")
    terminal.tell(
        "Type a city or region to search, or ? to list all. Press Enter to keep the current zone."
    )
    followup = True
    while True:
        query = terminal.ask(f"Timezone [{current}]", followup=followup).strip()
        if not query:
            return current
        if query in names:
            return query
        term = query.casefold().replace(" ", "_")
        matches = sorted(
            (name for name in names if query == "?" or term in name.casefold()),
            key=lambda name: (name != current, name),
        )
        if matches:
            rows = [terminal.Row(name, name) for name in matches]
            rows.append(terminal.Row("back", "Search again"))
            selected = terminal.choose(
                "Choose a timezone",
                rows,
                matches[0],
                followup=True,
            )
            if selected != "back":
                return selected
        else:
            terminal.problem("No matching timezone. Try a city such as Berlin.")
        followup = False


def _setting_label(args: argparse.Namespace, name: str) -> str:
    label = _LABELS[name]
    if name == "disk" and args.disk:
        return label + "".join(
            f"\n  {i}: {path}" for i, path in enumerate(args.disk, 1)
        )
    if name == "web_access":
        value = WEB_ACCESS[args.web_access]
    elif name == "ssh_key":
        value = args.ssh_key or (
            "Inline public key" if args.ssh_public_key else "not selected"
        )
    elif name == "credential":
        if args.root_password_hash_file:
            value = f"Hash file: {args.root_password_hash_file}"
        elif args.root_password_file:
            value = f"Password file: {args.root_password_file}"
        else:
            value = "Prompt at installation"
    else:
        value = getattr(args, name)
        if isinstance(value, list):
            value = " ".join(value)
    return f"{label:24} {value or ('download' if name == 'iso' else 'none')}"


def _edit_credential(args: argparse.Namespace) -> None:
    rows = [
        terminal.Row("prompt", "Prompt at installation"),
        terminal.Row("hash", "Read a Linux crypt hash from a file or stdin"),
        terminal.Row("file", "Read a plaintext password from a file or stdin"),
    ]
    current = (
        "hash"
        if args.root_password_hash_file
        else "file"
        if args.root_password_file
        else "prompt"
    )
    choice = terminal.choose("Root credential source", rows, current, followup=True)
    path = None
    if choice != "prompt":
        previous = (
            args.root_password_hash_file
            if choice == "hash"
            else args.root_password_file
        )
        while True:
            value = terminal.ask(
                "Credential file path (or - for stdin)",
                default=str(previous or ""),
                followup=True,
            ).strip()
            if value:
                path = Path(value)
                break
            terminal.problem("Enter a credential file path or - for standard input.")
    args.root_password_hash_file = path if choice == "hash" else None
    args.root_password_file = path if choice == "file" else None


def _prompt_web_sources(args: argparse.Namespace) -> None:
    while not args.web_allow_from:
        value = terminal.ask(
            "Allowed web client IP addresses or CIDRs (space-separated)"
        ).strip()
        try:
            args.web_allow_from = web_mode_sources(args.web_access, value.split())
        except ValueError as exc:
            terminal.problem(str(exc))


def edit_settings(
    args: argparse.Namespace,
    nic_inventory: Callable[[], str] | None,
    validate_network: Callable[[], object] | None,
    disk_inventory: Inventory,
) -> None:
    """Review grouped defaults. Keep a failed edit at the field until corrected."""
    while True:
        rows = [terminal.Row("continue", "Continue with these settings")]
        for group, names in _OPTION_GROUPS.items():
            for name in names:
                rows.append(terminal.Row(name, _setting_label(args, name), group))
        name = terminal.choose("Installation settings", rows, "continue")
        if name == "continue":
            try:
                args.web_allow_from = web_mode_sources(
                    args.web_access, args.web_allow_from
                )
            except ValueError as exc:
                terminal.problem(str(exc))
                continue
            try:
                if validate_network:
                    validate_network()
            except NetworkOptionError as exc:
                terminal.problem(
                    f"{exc}. Edit " + " or ".join(_LABELS[n] for n in exc.options)
                )
                continue
            return
        if name == "disk":
            selected = select_disks(args.layout, disk_inventory, args.disk or ())
            if selected is not None:
                args.disk = selected
            continue
        if name == "ssh_key":
            _prompt_public_key(args)
            continue
        if name == "credential":
            _edit_credential(args)
            continue
        if name == "timezone":
            args.timezone = _choose_timezone(args.timezone)
            continue
        followup = name != "layout"
        if name == "pin_nic" and nic_inventory:
            terminal.tell(nic_inventory())
            followup = False
        current = getattr(args, name)
        previous = (
            " ".join(current) if isinstance(current, list) else str(current or "")
        )
        hints = {
            "web_allow_from": "space-separated IP addresses or CIDRs",
            "pin_nic": "space-separated MAC=NAME mappings",
            "guest_subnet": "IPv4 CIDR, e.g. 10.20.0.0/24",
            "guest_ipv6": "IPv6 prefix",
            "iso": "path in rescue",
        }
        while True:
            if name in _CHOICES:
                labels = {"layout": LAYOUTS, "web_access": WEB_ACCESS}.get(name, {})
                values = [terminal.Row(v, labels.get(v, v)) for v in _CHOICES[name]]
                value = terminal.choose(
                    _LABELS[name], values, previous, followup=followup
                )
            else:
                hint = hints.get(name, "")
                if name in ("pin_nic", "guest_ipv6", "iso", "web_allow_from"):
                    hint += ", enter - to clear"
                label = f"{_LABELS[name]} ({hint})" if hint else _LABELS[name]
                value = terminal.ask(label, default=previous, followup=followup).strip()
                if value == "-" and name in (
                    "pin_nic",
                    "guest_ipv6",
                    "iso",
                    "web_allow_from",
                ):
                    value = ""
            try:
                if name in ("fqdn", "email"):
                    _validate_identity(name, value)
                    parsed: str | Path | list[str] | None = value
                else:
                    parsed = _option(name, value)
                if isinstance(parsed, Path) and (
                    not parsed.is_file() or not os.access(parsed, os.R_OK)
                ):
                    raise ValueError(f"unreadable local ISO: {parsed}")
                setattr(args, name, parsed)
                if name == "web_access" and previous != value:
                    if value == "allowlist":
                        _prompt_web_sources(args)
                    else:
                        args.web_allow_from = []
            except ValueError as exc:
                terminal.problem(str(exc))
                followup = False
                continue
            break


def select_disks(
    layout: str, inventory: Inventory, previous: Sequence[str]
) -> list[str] | None:
    disks = inventory()
    if not disks:
        raise ValueError("no eligible installation disks found")
    rows = [terminal.Row(path, details, detail=path) for path, details in disks]
    present = {row.key for row in rows}
    initial = [key for key in previous if key in present]
    if len(initial) != len(previous):
        terminal.problem("The disk inventory changed. Review the available disks.")
    return terminal.disks(
        f"Select installation disks for {LAYOUTS[layout]}",
        rows,
        initial,
        lambda n: validate_disk_count(layout, n),
    )


def read_public_key(args: argparse.Namespace, *, announce: bool = False) -> str:
    """Validate one OpenSSH public key and discard its optional comment."""
    contents: str = args.ssh_public_key or ""
    if args.ssh_key:
        try:
            contents = args.ssh_key.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise ValueError("cannot read the OpenSSH public key file") from None
    contents = contents.strip()
    if re.match(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----", contents):
        raise ValueError(
            "This is a private key. Use the public .pub file from your workstation."
        )
    fields = contents.split(maxsplit=2)
    if len(fields) < 2 or len(contents.splitlines()) != 1:
        raise ValueError("supply one OpenSSH public key")
    if not fields[0].startswith(("ssh-", "ecdsa-", "sk-")):
        raise ValueError("expected a public key without authorized_keys options")
    key = " ".join(fields[:2])
    try:
        result = subprocess.run(
            ["ssh-keygen", "-E", "sha256", "-lf", "-"],
            input=key + "\n",
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except FileNotFoundError:
        raise FileNotFoundError(
            "OpenSSH key validation requires ssh-keygen from openssh-client in rescue."
        ) from None
    if result.returncode:
        raise ValueError("ssh-keygen could not read this OpenSSH public key")
    if announce:
        fingerprint = result.stdout.split()[1]
        terminal.phase(f"Verified SSH key {fields[0]} {fingerprint}")
    return key


def _prompt_public_key(args: argparse.Namespace) -> None:
    rows = [
        terminal.Row("paste", "Paste a public key"),
        terminal.Row("file", "Read a public key file from rescue"),
    ]
    while True:
        method = terminal.choose(
            "SSH key for root login on the installed Proxmox host", rows, "paste"
        )
        args.ssh_key = None
        args.ssh_public_key = None
        try:
            if method == "paste":
                terminal.tell("")
                terminal.tell(
                    "On your workstation, run cat ~/.ssh/id_ed25519.pub or open your chosen .pub file."
                )
                terminal.tell("Copy the entire line, paste it here, then press Enter.")
                args.ssh_public_key = terminal.ask("Public key", followup=True)
            else:
                path = terminal.ask(
                    "Path to the public key file in rescue", followup=True
                ).strip()
                try:
                    args.ssh_key = Path(path).expanduser()
                except RuntimeError:
                    raise ValueError(
                        "Cannot expand the home directory in that path."
                    ) from None
            key = read_public_key(args, announce=True)
        except ValueError as exc:
            terminal.problem(str(exc))
            continue
        args.ssh_public_key = None if args.ssh_key else key
        return


def complete_options(
    args: argparse.Namespace,
    *,
    interactive: bool,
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
    if args.web_access == "allowlist" and not args.web_allow_from:
        missing.append(field_name("web_allow_from"))
    if missing and not interactive:
        raise ValueError("missing required answers: " + ", ".join(missing))

    defaults: dict[str, str | list[str] | None] = {
        "layout": DEFAULT_LAYOUT,
        "target_firmware": "auto",
        "iso": None,
        "uplink_name": "nic0",
        "uplink_bridge": DEFAULT_UPLINK_BRIDGE,
        "guest_bridge": DEFAULT_GUEST_BRIDGE,
        "pin_nic": [],
        "guest_subnet": "192.168.20.0/24",
        "guest_ipv6": None,
        "web_access": "public",
        "web_allow_from": [],
        "timezone": "UTC",
        "repository": "no-subscription",
    }
    for name, default in defaults.items():
        value = getattr(args, name)
        if value is None:
            setattr(args, name, default)
        elif name == "pin_nic":
            for pin in value:
                parse_nic_pin(pin)
        elif name == "web_allow_from":
            args.web_allow_from = validate_web_sources(value)
        else:
            _option(name, str(value))
    for field, label in (
        ("fqdn", "Fully qualified hostname"),
        ("email", "Notification email"),
    ):
        if getattr(args, field):
            _validate_identity(field, getattr(args, field))
            continue
        while True:
            entered = terminal.ask(label).strip()
            try:
                _validate_identity(field, entered)
            except ValueError as exc:
                terminal.problem(str(exc))
                continue
            setattr(args, field, entered)
            break
    if not (args.ssh_public_key or args.ssh_key):
        _prompt_public_key(args)
    if interactive and args.web_access == "allowlist" and not args.web_allow_from:
        _prompt_web_sources(args)
    if interactive and missing:
        while True:
            edit_settings(args, nic_inventory, validate_network, disk_inventory)
            if args.disk:
                try:
                    validate_disk_count(args.layout, len(args.disk))
                except ValueError as exc:
                    terminal.problem(str(exc))
                else:
                    break
            selected = select_disks(args.layout, disk_inventory, args.disk or ())
            if selected:
                args.disk = selected
                break
    args.web_allow_from = web_mode_sources(args.web_access, args.web_allow_from)
    validate_disk_count(args.layout, len(args.disk))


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
        terminal.heading("Root password for Proxmox PAM login")
        password = terminal.ask("New root password", hidden=True)
        if password != terminal.ask("Confirm new password", hidden=True):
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
            "Hashing a plaintext root password requires openssl in rescue. "
            "You can also set access.root-password-hash-file in the answer file."
        ) from None
