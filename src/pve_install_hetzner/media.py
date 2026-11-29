# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Select stable amd64 Proxmox VE media and authenticate its contents."""

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

UPSTREAM = "https://enterprise.proxmox.com/iso"
ISO_BASE_URL_ENV = "PVE_INSTALL_HETZNER_ISO_BASE_URL"
KEY_URL = "https://enterprise.proxmox.com/debian/proxmox-release-trixie.gpg"
TRIXIE_KEY_SHA256 = (
    resources.files(__package__)
    .joinpath("trixie-key.sha256")
    .read_text(encoding="ascii")
    .strip()
)


@dataclass(frozen=True)
class Release:
    version: str
    sha256: str
    size: int | None

    @property
    def filename(self) -> str:
        return f"proxmox-ve_{self.version}.iso"


CATALOG = {
    release.version: release
    for release in (
        Release(
            "9.1-1",
            "6d8f5afc78c0c66812d7272cde7c8b98be7eb54401ceb045400db05eb5ae6d22",
            1_831_886_848,
        ),
        Release(
            "9.2-1",
            "4e88fe416df9b527624a175f24c9aa07c714d3332afb1ee3dbf3879573ef2c6c",
            1_706_178_560,
        ),
        Release(
            "9.3-1",
            "cc4fc97b9ac3a5712ad5b665195753571923a18e11f5c2ebb113fdc29a50bd36",
            1_808_074_752,
        ),
    )
}
PRE_PINNING_SHA256 = "228f948ae696f2448460443f4b619157cab78ee69802acc0d06761ebd4f51c3e"


def build_number(version: str) -> tuple[int, ...]:
    if not re.fullmatch(
        r"[1-9][0-9]{0,3}\.(?:0|[1-9][0-9]{0,3})-[1-9][0-9]{0,3}", version
    ):
        raise ValueError(
            "pve-version must be 'latest' or an exact stable build, e.g. '9.3-1'"
        )
    return tuple(map(int, re.split(r"[.-]", version)))


SUPPORTED = sorted(CATALOG, key=build_number, reverse=True)
LATEST = SUPPORTED[0]


def validate_version(version: str) -> str:
    if version == "latest" or version in CATALOG:
        return version
    number = build_number(version)
    latest = build_number(LATEST)
    if number[0] != latest[0] or number <= latest:
        raise ValueError(
            f"unsupported PVE build {version}; choose a listed build or a newer stable {latest[0]}.x build"
        )
    return version


def download_url(filename: str) -> str:
    base = os.environ.get(ISO_BASE_URL_ENV, UPSTREAM)
    try:
        url = urlsplit(base)
        valid = (
            url.scheme == "https"
            and bool(url.hostname)
            and url.port != 0
            and url.username is None
            and base.isprintable()
            and not any(char in base for char in " ?#\\")
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(
            f"{ISO_BASE_URL_ENV} must be an HTTPS directory URL with a hostname and no credentials, query or fragment"
        )
    return f"{base.rstrip('/')}/{filename}"


def remote_size(url: str) -> int | None:
    """Ask for the image size without downloading it. Mirrors may omit the header."""
    result = subprocess.run(
        [
            "curl",
            "--head",
            "--fail",
            "--silent",
            "--location",
            "--globoff",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--max-time",
            "15",
            "--output",
            os.devnull,
            "--write-out",
            "%header{content-length}",
            url,
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    size = result.stdout.strip()
    return (
        int(size)
        if result.returncode == 0 and re.fullmatch(r"[1-9][0-9]{0,18}", size)
        else None
    )


def fetch_metadata(url: str, destination: Path) -> None:
    result = subprocess.run(
        [
            "curl",
            "--fail",
            "--silent",
            "--show-error",
            "--location",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--max-filesize",
            "1048576",
            "--max-time",
            "30",
            "-o",
            destination,
            url,
        ],
        check=False,
        timeout=35,
    )
    if result.returncode:
        raise ValueError(f"could not fetch official ISO verification data from {url}")


def published_release(version: str) -> Release:
    """Resolve only an exact stable build from an authenticated upstream manifest."""
    filename = f"proxmox-ve_{version}.iso"
    with TemporaryDirectory(prefix="pve-iso-metadata-") as directory:
        work = Path(directory)
        key, manifest, signature = (
            work / name for name in ("key.gpg", "SHA256SUMS", "SHA256SUMS.asc")
        )
        fetch_metadata(KEY_URL, key)
        if hashlib.sha256(key.read_bytes()).hexdigest() != TRIXIE_KEY_SHA256:
            raise ValueError("unexpected Proxmox Trixie signing key")
        for path in (manifest, signature):
            fetch_metadata(f"{UPSTREAM}/{path.name}", path)
        # The manifest can carry other signatures. Only the pinned key is trusted.
        result = subprocess.run(
            ["sqv", "--keyring", key, "--signature-file", signature, manifest],
            stdout=subprocess.DEVNULL,
            check=False,
            timeout=30,
        )
        if result.returncode:
            raise ValueError("invalid Proxmox ISO manifest signature")
        matches = re.findall(
            r"^([0-9a-f]{64}) [ *]" + re.escape(filename) + r"$",
            manifest.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
    if len(matches) != 1:
        raise ValueError(
            f"expected exactly one entry for {filename} in the signed Proxmox ISO manifest; found {len(matches)}"
        )
    return Release(version, matches[0], None)


def file_digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def verify_digest(path: Path, digest: str, release: Release) -> None:
    if digest != release.sha256:
        raise ValueError(
            f"unexpected SHA-256 for {path.name}: expected {release.filename} ({release.sha256}), got {digest}"
        )


def resolve(version: str | None, local: Path | None) -> Release:
    """Select the reviewed build, identifying an unpinned local ISO by its bytes."""
    if local is not None and (not local.is_file() or not os.access(local, os.R_OK)):
        raise ValueError(f"unreadable local ISO: {local}")
    if version is not None:
        validate_version(version)
    digest = file_digest(local) if local is not None else None
    if digest == PRE_PINNING_SHA256:
        raise ValueError("proxmox-ve_9.0-1.iso predates installer NIC pinning")
    if version is None and local is not None:
        for release in CATALOG.values():
            if release.sha256 == digest:
                return release
        raise ValueError(
            f"unexpected SHA-256 for {local.name}: {digest}; select the exact build for a newer official ISO"
        )
    selected = LATEST if version is None or version == "latest" else version
    release = CATALOG.get(selected) or published_release(selected)
    if local is not None and digest is not None:
        verify_digest(local, digest, release)
    return release
