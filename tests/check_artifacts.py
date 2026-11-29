# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Check the upload contents and the resources used by the installed CLI."""

import sys
import tarfile
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

PACKAGE = "pve_install_hetzner"


def check_artifacts(directory: Path) -> None:
    """Check the package payload in both the source distribution and wheel."""
    (wheel,) = directory.glob("*.whl")
    (source,) = directory.glob("*.tar.gz")
    with ZipFile(wheel) as archive:
        wheel_files = {
            PurePosixPath(item.filename)
            for item in archive.infolist()
            if not item.is_dir()
        }
    with tarfile.open(source) as tar:
        source_files = {
            PurePosixPath(entry.name).relative_to(source.name.removesuffix(".tar.gz"))
            for entry in tar.getmembers()
            if entry.isfile()
        }

    payload = {
        PurePosixPath(PACKAGE, name)
        for name in (
            "__init__.py",
            "answer_files.py",
            "web_access.py",
            "cli.py",
            "disks.py",
            "first_boot.py",
            "guidance.py",
            "media.py",
            "trixie-key.sha256",
            "gateway.py",
            "gateway_setup.py",
            "health.py",
            "storage.py",
            "terminal.py",
            "hetzner_network.py",
            "pve_boot.py",
            "prepare-rescue.sh",
        )
    }
    wheel_payload = {p for p in wheel_files if not p.parts[0].endswith(".dist-info")}
    source_payload = {p.relative_to("src") for p in source_files if p.parts[0] == "src"}
    if wheel_payload != payload or source_payload != payload:
        raise ValueError(
            "unexpected package files or missing resources in distribution"
        )
    # uv_build retains the original manifest beside the normalized pyproject.toml.
    allowed = {
        "src",
        "README.md",
        "pyproject.toml",
        "pyproject.toml.orig",
        "PKG-INFO",
        "LICENSES",
    }
    if extra := {p.parts[0] for p in source_files} - allowed:
        raise ValueError(f"unexpected source distribution contents: {sorted(extra)}")


if __name__ == "__main__":
    check_artifacts(Path(sys.argv[1]))
