# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Embedded by pve-install-hetzner into the native Proxmox pre-network hook."""

import os
import re
import shlex
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile

EFI_FIRMWARE = Path("/sys/firmware/efi")
KERNEL_CMDLINE = Path("/etc/kernel/cmdline")
GRUB_ZFS_CONFIG = Path("/etc/default/grub.d/zfs.cfg")


def write_file(path: Path, content: str) -> None:
    """Replace a configuration file atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(content)
            os.fchmod(tmp.fileno(), 0o644)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def pin_zfs_source(source: Path, guid: str) -> None:
    """Replace the root pool name in the active kernel arguments of a native source."""
    lines = source.read_text(encoding="utf-8").splitlines(keepends=True)
    if source == GRUB_ZFS_CONFIG:
        indexes = [
            i
            for i, line in enumerate(lines)
            if line.lstrip().startswith("GRUB_CMDLINE_LINUX=")
        ]
        if len(indexes) != 1:
            raise ValueError(f"expected one GRUB_CMDLINE_LINUX assignment in {source}")
        index = indexes[0]
        prefix, _, raw = lines[index].partition("=")
        prefix += "="
    else:
        # proxmox-boot-tool consumes only the first line of /etc/kernel/cmdline.
        index, prefix, raw = 0, "", lines[0] if lines else ""

    try:
        value = raw
        if source == GRUB_ZFS_CONFIG:
            (value,) = shlex.split(raw, comments=True)
        roots = [
            arg for arg in shlex.split(value, comments=True) if arg.startswith("root=")
        ]
    except ValueError as exc:
        raise ValueError(f"invalid kernel arguments in {source}: {exc}") from exc
    if len(roots) != 1:
        raise ValueError(f"expected one ZFS root argument in {source}")
    pool, delimiter, dataset = roots[0].partition("/ROOT/")
    if (
        not delimiter
        or not dataset
        or pool not in ("root=ZFS=rpool", f"root=ZFS={guid}")
    ):
        raise ValueError(f"unexpected ZFS root argument in {source}: {roots[0]}")
    if pool == f"root=ZFS={guid}":
        return

    # Match a standalone argument, preserving other settings and the GRUB quoting.
    pattern = r"""(?<![^\s"'])""" + re.escape(roots[0]) + r"""(?=[\s"']|$)"""
    updated, count = re.subn(pattern, f"root=ZFS={guid}/ROOT/{dataset}", raw, count=1)
    if not count:
        raise ValueError(f"unrecognized ZFS root syntax in {source}")
    lines[index] = prefix + updated
    write_file(source, "".join(lines))


def pin_zfs_sources() -> None:
    """Keep selecting this pool when kernel updates regenerate the boot entries."""
    guid = subprocess.check_output(
        ["zpool", "get", "-H", "-o", "value", "guid", "rpool"], text=True, timeout=30
    ).strip()
    if not guid.isascii() or not guid.isdecimal():
        raise ValueError(f"unexpected rpool GUID {guid!r}")
    if EFI_FIRMWARE.is_dir():
        active, alternate = KERNEL_CMDLINE, GRUB_ZFS_CONFIG
    else:
        active, alternate = GRUB_ZFS_CONFIG, KERNEL_CMDLINE
    pin_zfs_source(active, guid)
    if alternate.exists():
        pin_zfs_source(alternate, guid)


def configure(files: dict[str, str], *, zfs: bool = True) -> None:
    """Apply the host access settings before any ZFS maintenance on first boot."""
    forwarding = "/etc/sysctl.d/90-pve-guest-routing.conf"
    managed = "/etc/pve-install-hetzner/gateway.nft" in files
    for filename, content in files.items():
        if managed and filename == forwarding:
            # Forward only after successfully loading the matching packet filter.
            filename = "/etc/pve-install-hetzner/forwarding.conf"
        path = Path(filename)
        if path.exists() and filename in {
            "/etc/pve-install-hetzner/publish-ipv4.nft",
            "/etc/pve-install-hetzner/publish-ipv6.nft",
        }:
            # These includes belong to the operator after their first creation.
            continue
        write_file(path, content)
        if filename == "/etc/network/if-up.d/pve-install-hetzner-ipv6":
            path.chmod(0o755)

    if managed:
        policy = "pve-install-hetzner-forwarding.service"
        setup = "pve-install-hetzner-gateway.service"
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=60)
        subprocess.run(["systemctl", "enable", policy, setup], check=True, timeout=60)
        # The pre-network target may have run before this unit was installed.
        # Queue post-network setup without waiting on our own boot transaction.
        subprocess.run(
            ["systemctl", "start", "--no-block", setup], check=True, timeout=60
        )
        if Path("/usr/sbin/nft").is_file():
            for rulefile in ("forwarding-guard.nft", "gateway.nft"):
                subprocess.run(
                    ["nft", "-f", f"/etc/pve-install-hetzner/{rulefile}"],
                    check=True,
                    timeout=60,
                )
            subprocess.run(
                ["sysctl", "-p", "/etc/pve-install-hetzner/forwarding.conf"],
                check=True,
                timeout=60,
            )
    else:
        # systemd-sysctl can run before the first-boot hook.
        subprocess.run(["sysctl", "-p", forwarding], check=True, timeout=60)
    # Masking also reloads systemd unit files, including the web access drop-in.
    subprocess.run(
        [
            "systemctl",
            "mask",
            "--now",
            "--no-block",
            "rpcbind.socket",
            "rpcbind.service",
        ],
        check=True,
        timeout=60,
    )

    if "/etc/apt/sources.list.d/proxmox.sources" in files:
        for name in ("pve-enterprise.sources", "ceph.sources"):
            path = Path("/etc/apt/sources.list.d") / name
            if path.exists() and "enterprise.proxmox.com" in path.read_text(
                encoding="utf-8"
            ):
                path.rename(path.with_suffix(".sources.disabled"))

    if zfs:
        try:
            pin_zfs_sources()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            # On failure systemd journals stderr and retains the pending marker.
            raise SystemExit(
                f"Host access settings applied. Failed to pin the rpool GUID: {exc}\n"
                "After correcting the cause, restart proxmox-first-boot-network-pre.service."
            ) from exc
