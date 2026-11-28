# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Read and save the operator's pve-install-hetzner answer file."""

import argparse
import os
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

# Public TOML names and the settings shared by the wizard and installer.
FIELDS = {
    "host.fqdn": "fqdn",
    "host.email": "email",
    "host.timezone": "timezone",
    "access.ssh-public-key-file": "ssh_key",
    "access.ssh-public-key": "ssh_public_key",
    "access.root-password-file": "root_password_file",
    "access.root-password-hash-file": "root_password_hash_file",
    "access.web": "web_access",
    "access.web-allow-from": "web_allow_from",
    "storage.disks": "disk",
    "storage.layout": "layout",
    "installation.target-firmware": "target_firmware",
    "installation.repository": "repository",
    "installation.iso": "iso",
    "network.uplink-name": "uplink_name",
    "network.uplink-bridge": "uplink_bridge",
    "network.guest-bridge": "guest_bridge",
    "network.guest-subnet": "guest_subnet",
    "network.guest-ipv6": "guest_ipv6",
    "network.nic-pins": "pin_nic",
}


def field_name(attribute: str) -> str:
    """Return the answer-file key used in diagnostics."""
    return next(name for name, attr in FIELDS.items() if attr == attribute)


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{name} requires a nonempty string")
    return value


def _value(name: str, value: object, directory: Path) -> str | Path | list[str]:
    if name == "network.nic-pins":
        if not isinstance(value, dict):
            raise ValueError(f"{name} requires a table of MAC addresses and names")
        return [f"{mac}={_text(nic, name)}" for mac, nic in value.items()]
    if name in ("storage.disks", "access.web-allow-from"):
        if not isinstance(value, list) or not value:
            raise ValueError(f"{name} requires a nonempty array of strings")
        entries = [_text(entry, name) for entry in value]
        if name == "storage.disks":
            return [str(directory / entry) for entry in entries]
        return entries
    text = _text(value, name)
    if name.endswith("-file") or name == "installation.iso":
        if text == "-" and name in (
            "access.root-password-file",
            "access.root-password-hash-file",
        ):
            return Path("-")
        return directory / text
    return text


def load_answers(args: argparse.Namespace) -> None:
    """Load typed answers, leaving omitted settings available for the wizard."""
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
    if type(version) is not int or version not in (1, 2):
        raise ValueError(
            f"{path}: unsupported schema-version (expected integer 1 or 2)"
        )
    if version == 1:
        args.uplink_bridge = "vmbr0"
        args.guest_bridge = "vmbr1"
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
            if version == 1 and name in (
                "network.uplink-bridge",
                "network.guest-bridge",
            ):
                raise ValueError(f"{path}: {name} requires schema-version = 2")
            setattr(args, FIELDS[name], _value(name, value, directory))
    if args.ssh_key and args.ssh_public_key:
        raise ValueError(
            "choose only one of access.ssh-public-key and access.ssh-public-key-file"
        )
    if args.root_password_file and args.root_password_hash_file:
        raise ValueError("choose only one root password source in [access]")


def _is_rescue_storage(device: int) -> bool:
    """Recognize the live root, memory filesystems and remote shares by device."""
    if device == Path("/").stat().st_dev:
        return True
    number = f"{os.major(device)}:{os.minor(device)}"
    with Path("/proc/self/mountinfo").open(
        encoding="utf-8", errors="surrogateescape"
    ) as mounts:
        for line in mounts:
            mount, filesystem = line.split(" - ", 1)
            if mount.split()[2] == number:
                return filesystem.split()[0] in {
                    "tmpfs",
                    "ramfs",
                    "nfs",
                    "nfs4",
                    "cifs",
                    "smb3",
                    "fuse.sshfs",
                }
    return False


@contextmanager
def _answer_directory(parent: Path) -> Iterator[Path]:
    # Pin the directory so a replaced symlink or a new mount cannot redirect the write.
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if not _is_rescue_storage(os.fstat(fd).st_dev):
            raise ValueError(
                f"{parent}: choose a directory on the live rescue filesystem, such as /root"
            )
        yield Path(f"/proc/self/fd/{fd}")
    finally:
        os.close(fd)


def save_answers(args: argparse.Namespace, path: Path) -> None:
    """Atomically save the reviewed settings, including only credential references."""
    import tomli_w

    document: dict[str, object] = {"schema-version": 2}
    tables: dict[str, dict[str, object]] = {}
    for field, attr in FIELDS.items():
        value = getattr(args, attr)
        if value is None or value == []:
            continue
        table, key = field.split(".")
        if attr == "pin_nic":
            value = dict(pin.split("=", 1) for pin in value)
        elif isinstance(value, Path):
            value = str(
                value
                if attr.startswith("root_password") and value == Path("-")
                else value.absolute()
            )
        elif attr == "disk":
            value = [str(Path(disk).absolute()) for disk in value]
        tables.setdefault(table, {})[key] = value
    document.update(tables)
    with _answer_directory(path.parent) as directory:
        destination = directory / path.name
        for item in (
            args.iso,
            args.ssh_key,
            args.root_password_file,
            args.root_password_hash_file,
        ):
            if (
                item is not None
                and item != Path("-")
                and item.resolve() == destination.resolve()
            ):
                raise ValueError(
                    "the output answer file must differ from referenced input files"
                )
        if destination.is_symlink() or (
            destination.exists() and not destination.is_file()
        ):
            raise ValueError(f"{path}: choose a regular file for the reviewed answers")
        with NamedTemporaryFile(dir=directory, delete=False) as target:
            temp = Path(target.name)
            try:
                tomli_w.dump(document, target)
                target.flush()
                os.replace(temp, destination)
            finally:
                temp.unlink(missing_ok=True)
