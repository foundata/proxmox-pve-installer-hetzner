# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Read the operator's pve-install-hetzner answer file."""

import argparse
import tomllib
from pathlib import Path

# Public TOML names and the settings shared by the wizard and installer.
FIELDS = {
    "host.fqdn": "fqdn",
    "host.email": "email",
    "host.timezone": "timezone",
    "access.ssh-public-key-file": "ssh_key",
    "access.ssh-public-key": "ssh_public_key",
    "storage.disks": "disk",
    "installation.target-firmware": "target_firmware",
    "installation.repository": "repository",
    "installation.iso": "iso",
    "network.uplink-name": "uplink_name",
    "network.guest-subnet": "guest_subnet",
    "network.guest-ipv6": "guest_ipv6",
    "network.nic-pins": "pin_nic",
}


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{name} requires a nonempty string")
    return value


def _value(name: str, value: object, directory: Path) -> str | Path | list[str]:
    if name == "network.nic-pins":
        if not isinstance(value, dict):
            raise ValueError(f"{name} requires a table of MAC addresses and names")
        return [f"{mac}={_text(nic, name)}" for mac, nic in value.items()]
    if name == "storage.disks":
        if not isinstance(value, list) or not value:
            raise ValueError(f"{name} requires a nonempty array of strings")
        entries = [_text(entry, name) for entry in value]
        return [str(directory / entry) for entry in entries]
    text = _text(value, name)
    if name.endswith("-file") or name == "installation.iso":
        return directory / text
    return text


def load_answers(args: argparse.Namespace) -> None:
    """Load typed answers, leaving omitted settings unset."""
    for attr in FIELDS.values():
        setattr(args, attr, None)
    path: Path | None = args.answer_file
    if path is None:
        return
    with path.open("rb") as source:
        try:
            answers = tomllib.load(source)
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise ValueError(f"{path}: invalid TOML: {exc}") from exc
    version = answers.pop("schema-version", 1)
    if type(version) is not int or version != 1:
        raise ValueError(f"{path}: unsupported schema-version (expected integer 1)")
    directory = path.absolute().parent
    for table, items in answers.items():
        if not any(field.startswith(table + ".") for field in FIELDS):
            raise ValueError(f"{path}: unknown answer table {table!r}")
        if not isinstance(items, dict):
            raise ValueError(f"{path}: {table} must be a TOML table")
        for key, value in items.items():
            name = f"{table}.{key}"
            if name not in FIELDS:
                raise ValueError(f"{path}: unknown answer {name!r}")
            setattr(args, FIELDS[name], _value(name, value, directory))
    if args.ssh_key and args.ssh_public_key:
        raise ValueError(
            "choose only one of access.ssh-public-key and access.ssh-public-key-file"
        )
