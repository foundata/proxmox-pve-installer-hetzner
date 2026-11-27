# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Install a mirrored Proxmox VE node from a Hetzner rescue shell."""

import argparse
import fcntl
import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from importlib import resources
from importlib.metadata import version
from pathlib import Path
from types import FrameType
from typing import NotRequired, TypedDict

from .answer_files import load_answers
from .health import disk_health
from .hetzner_network import NetworkPlan, network_config, resolvers
from .pve_boot import detect_rescue_firmware, pin_root_pool

DEFAULT_ISO = "proxmox-ve_9.3-1.iso"
# Stable amd64 media from enterprise.proxmox.com/iso and archive.proxmox.com/iso.
ISO_BY_SHA256 = {
    "228f948ae696f2448460443f4b619157cab78ee69802acc0d06761ebd4f51c3e": "proxmox-ve_9.0-1.iso",
    "6d8f5afc78c0c66812d7272cde7c8b98be7eb54401ceb045400db05eb5ae6d22": "proxmox-ve_9.1-1.iso",
    "4e88fe416df9b527624a175f24c9aa07c714d3332afb1ee3dbf3879573ef2c6c": "proxmox-ve_9.2-1.iso",
    "cc4fc97b9ac3a5712ad5b665195753571923a18e11f5c2ebb113fdc29a50bd36": "proxmox-ve_9.3-1.iso",
}
GIB = 1024**3
FIRMWARE_NAMES = {"bios": "Legacy BIOS", "uefi": "UEFI"}
OVMF_CODE = Path("/usr/share/OVMF/OVMF_CODE_4M.fd")
OVMF_VARS = Path("/usr/share/OVMF/OVMF_VARS_4M.fd")


# Column names and units come from lsblk -bJ.
DiskNode = TypedDict(
    "DiskNode",
    {
        "name": str,
        "type": str,
        "size": int,
        "ro": bool,
        "model": str | None,
        "serial": str | None,
        "log-sec": int,
        "phy-sec": int,
        "mountpoints": list[str | None],
        "children": NotRequired[list["DiskNode"]],
    },
)
type TargetDisk = tuple[Path, DiskNode]


def output(*args: str | Path) -> str:
    """Return the stripped text output of an inventory command."""
    return subprocess.check_output(args, text=True, timeout=30).strip()


def inspect_disk(arg: str) -> TargetDisk:
    """Resolve a disk identifier and reject occupied or unsuitable devices."""
    disk = Path(arg).resolve(strict=True)
    if not disk.is_block_device() or not re.fullmatch(
        r"/dev/[a-zA-Z0-9_-]+", str(disk)
    ):
        raise ValueError(f"{disk} must be a whole block device")
    columns = "NAME,TYPE,SIZE,RO,MODEL,SERIAL,LOG-SEC,PHY-SEC,MOUNTPOINTS"
    tree = json.loads(output("lsblk", "-bJ", "-o", columns, disk))
    nodes: list[DiskNode] = tree["blockdevices"]
    (node,) = nodes
    if node["type"] != "disk" or node["ro"] or node["size"] < 16 * GIB:
        raise ValueError(f"{disk} must be a writable whole disk of at least 16 GiB")
    for part in [node, *node.get("children", [])]:
        holders = Path("/sys/class/block") / part["name"] / "holders"
        if (
            any(part["mountpoints"] or [])
            or any(holders.iterdir())
            or part["type"] not in ("disk", "part")
        ):
            raise ValueError(f"{disk} has a mounted or active device: {part['name']}")
    # Linux rejects exclusive opens for mounted partitions, swap and other
    # block-layer claims, including mounts hidden in other namespaces.
    os.close(os.open(disk, os.O_RDONLY | os.O_EXCL))
    return disk, node


def target_disks(args: list[str]) -> list[TargetDisk]:
    """Check both ZFS members and preserve their inventory for confirmation."""
    disks = [inspect_disk(arg) for arg in args]
    if disks[0][0] == disks[1][0]:
        raise ValueError("choose two different disks for the mirror")
    if disks[0][1]["log-sec"] != disks[1][1]["log-sec"]:
        raise ValueError("the mirror members must have matching logical sector sizes")
    return disks


def read_public_key(args: argparse.Namespace) -> str:
    """Validate one OpenSSH public key and discard its optional comment."""
    contents: str = (
        args.ssh_key.read_text(encoding="utf-8")
        if args.ssh_key
        else args.ssh_public_key
    )
    contents = contents.strip()
    fields = contents.split(maxsplit=2)
    if len(fields) < 2 or len(contents.splitlines()) != 1:
        raise ValueError("supply one OpenSSH public key")
    key = " ".join(fields[:2])
    if not fields[0].startswith(("ssh-", "ecdsa-", "sk-")):
        raise ValueError("expected a public key without authorized_keys options")
    subprocess.run(
        ["ssh-keygen", "-lf", "-"],
        input=key + "\n",
        text=True,
        stdout=subprocess.DEVNULL,
        timeout=10,
        check=True,
    )
    return key


def target_files(
    args: argparse.Namespace, address: str, interfaces: str, sysctl: str
) -> dict[str, str]:
    """Render the files the first-boot service will install on the new host."""
    short = args.fqdn.split(".")[0]
    hosts = (
        f"127.0.0.1 localhost\n{address} {args.fqdn} {short}\n"
        "::1 localhost ip6-localhost ip6-loopback\n"
    )
    files = {
        "/etc/network/interfaces": interfaces,
        "/etc/hosts": hosts,
        "/etc/default/pveproxy": "LISTEN_IP=127.0.0.1\n",
        "/etc/resolv.conf": resolvers(),
        "/etc/sysctl.d/90-pve-guest-routing.conf": sysctl,
        "/etc/ssh/sshd_config.d/00-pve-access.conf": "PermitRootLogin prohibit-password\n",
    }
    if args.repository == "no-subscription":
        files["/etc/apt/sources.list.d/proxmox.sources"] = (
            "Types: deb\nURIs: http://download.proxmox.com/debian/pve\n"
            "Suites: trixie\nComponents: pve-no-subscription\n"
            "Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg\n"
        )
    return files


def first_boot(files: dict[str, str]) -> str:
    """Embed the standalone first-boot hook and its settings in one executable."""
    template = (
        resources.files("pve_install_hetzner")
        .joinpath("first_boot.py")
        .read_text(encoding="utf-8")
    )
    return "#!/usr/bin/python3\n" + template + f"\nconfigure({files!r})\n"


def password_hash() -> str:
    """Prompt twice on a terminal and send the new password to OpenSSL over stdin."""
    if not sys.stdin.isatty():
        raise ValueError("run install in an interactive terminal (ssh -t)")
    password = getpass.getpass("New root password for Proxmox PAM login: ")
    if len(password) < 8 or password != getpass.getpass("Confirm new password: "):
        raise ValueError("passwords must match and contain at least eight characters")
    return subprocess.check_output(
        ["openssl", "passwd", "-6", "-stdin"],
        text=True,
        input=password + "\n",
        timeout=10,
    ).strip()


def answer(
    args: argparse.Namespace, network: NetworkPlan, key: str, hashed: str
) -> str:
    """Render the Proxmox unattended installer answer file."""
    quote = json.dumps
    return f"""[global]
keyboard = "en-us"
country = "de"
fqdn = {quote(args.fqdn)}
mailto = {quote(args.email)}
timezone = {quote(args.timezone)}
root-password-hashed = {quote(hashed)}
root-ssh-keys = [{quote(key)}]
reboot-on-error = false
reboot-mode = "power-off"

{network.answer_section()}

[disk-setup]
filesystem = "zfs"
zfs.raid = "raid1"
zfs.ashift = 12
disk-list = ["vda", "vdb"]

[first-boot]
source = "from-iso"
ordering = "before-network"
"""


def install(
    args: argparse.Namespace,
    disks: list[TargetDisk],
    network: NetworkPlan,
    files: dict[str, str],
    key: str,
    target_firmware: str,
) -> None:
    """Prepare the ISO, confirm both disks, and run the installer under KVM."""
    for tool in (
        "proxmox-auto-install-assistant",
        "xorriso",
        "qemu-system-x86_64",
        "sfdisk",
        "mtype",
        "mcopy",
        "mdir",
    ):
        if not shutil.which(tool):
            raise ValueError(f"missing {tool}: run pve-install-hetzner prepare first")
    if target_firmware == "uefi":
        for image in (OVMF_CODE, OVMF_VARS):
            if (
                not image.is_file()
                or not os.access(image, os.R_OK)
                or not image.stat().st_size
            ):
                raise ValueError(
                    f"UEFI target requires a readable OVMF image at {image}; run pve-install-hetzner prepare"
                )
    with tempfile.TemporaryDirectory(dir="/root", prefix="pve-install-") as temp:
        work = Path(temp)
        iso: Path = args.iso or work / DEFAULT_ISO
        if args.iso is None:
            subprocess.run(
                [
                    "curl",
                    "-fL",
                    "--proto",
                    "=https",
                    "--retry",
                    "3",
                    "-o",
                    iso,
                    f"https://enterprise.proxmox.com/iso/{DEFAULT_ISO}",
                ],
                check=True,
                timeout=1800,
            )
        with iso.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        verified_iso = ISO_BY_SHA256.get(digest)
        if verified_iso is None or (args.iso is None and verified_iso != DEFAULT_ISO):
            raise ValueError(f"unexpected SHA-256 for {iso.name}: {digest}")
        print(f"Verified installation media: {verified_iso}")
        if shutil.disk_usage(work).free < 2 * iso.stat().st_size + GIB:
            raise ValueError(
                "insufficient rescue workspace to build the installation ISO"
            )
        toml = work / "answer.toml"
        toml.write_text(answer(args, network, key, password_hash()), encoding="utf-8")
        hook = work / "first-boot"
        hook.write_text(first_boot(files), encoding="utf-8")
        hook.chmod(0o700)
        cdrom = work / "install.iso"
        subprocess.run(
            ["proxmox-auto-install-assistant", "validate-answer", toml],
            check=True,
            timeout=60,
        )
        subprocess.run(
            [
                "proxmox-auto-install-assistant",
                "prepare-iso",
                iso,
                "--fetch-from",
                "iso",
                "--answer-file",
                toml,
                "--on-first-boot",
                hook,
                "--tmp",
                work,
                "--output",
                cdrom,
            ],
            check=True,
            timeout=900,
        )
        subprocess.run(
            [
                "xorriso",
                "-osirrox",
                "on",
                "-indev",
                cdrom,
                "-extract",
                "/boot/linux26",
                work / "kernel",
                "-extract",
                "/boot/initrd.img",
                work / "initrd",
            ],
            check=True,
            timeout=900,
        )
        qemu: list[str | Path] = [
            "qemu-system-x86_64",
            "-enable-kvm",
            "-machine",
            "q35",
            "-cpu",
            "host",
            "-smp",
            "4",
            "-m",
            "6144",
            "-no-reboot",
            "-display",
            "none",
            "-monitor",
            "none",
            *network.qemu_args(),
            "-kernel",
            work / "kernel",
            "-initrd",
            work / "initrd",
            "-cdrom",
            cdrom,
            "-append",
            "ramdisk_size=16777216 rw quiet console=ttyS0,115200 proxmox-start-auto-installer",
        ]
        if target_firmware == "uefi":
            variables = work / "vars.fd"
            shutil.copyfile(OVMF_VARS, variables)
            qemu.extend(
                [
                    "-drive",
                    f"if=pflash,format=raw,readonly=on,file={OVMF_CODE}",
                    "-drive",
                    f"if=pflash,format=raw,file={variables}",
                ]
            )
        for i, (path, node) in enumerate(disks):
            qemu.extend(
                [
                    "-drive",
                    f"file={path},format=raw,cache=none,if=none,id=d{i}",
                    "-device",
                    (
                        f"virtio-blk-pci,drive=d{i},logical_block_size={node['log-sec']},"
                        f"physical_block_size={node['phy-sec']}"
                    ),
                ]
            )
        available = re.search(
            r"^MemAvailable:\s+(\d+)",
            Path("/proc/meminfo").read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        if not available or int(available[1]) < 8 * 1024**2:
            raise ValueError(
                "QEMU needs 8 GiB of available rescue memory after ISO preparation"
            )
        phrase = "ERASE " + " ".join(str(path) for path, _ in disks)
        print(
            f"All partitions and data on the selected disks will be overwritten.\nType {phrase}"
        )
        if input("> ") != phrase:
            raise ValueError("disk erasure cancelled")
        if target_disks(args.disk) != disks:
            raise ValueError("disk inventory changed after preview")
        if (
            network_config(
                args.guest_subnet, args.guest_ipv6, args.uplink_name, args.pin_nic
            )
            != network
        ):
            raise ValueError(
                "physical NICs or public network configuration changed after preview"
            )
        with tempfile.NamedTemporaryFile(
            prefix="pve-console-", suffix=".log", dir="/root", delete=False
        ) as log:
            print(f"Installing. Watch progress with tail -f {log.name}", flush=True)
            with subprocess.Popen([*qemu, "-serial", f"file:{log.name}"]) as vm:
                try:
                    if vm.wait(timeout=2700):
                        raise ValueError(f"QEMU failed; inspect {log.name}")
                finally:
                    if vm.poll() is None:
                        vm.kill()
            if b"Installation done, powering off..." not in log.read():
                raise ValueError(
                    f"installer success was not confirmed; inspect {log.name}"
                )


def argument_parser() -> argparse.ArgumentParser:
    """Construct the rescue commands and their execution options."""
    p = argparse.ArgumentParser(prog="pve-install-hetzner", description=__doc__)
    p.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version('pve-install-hetzner')}",
    )
    commands = p.add_subparsers(dest="action", required=True)
    commands.add_parser("prepare", help="install the native tools in rescue")
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument(
        "--answer-file",
        type=Path,
        metavar="PATH",
        required=True,
        help="read a pve-install-hetzner TOML answer file",
    )
    commands.add_parser(
        "plan", parents=[options], allow_abbrev=False, help="preview the installation"
    )
    commands.add_parser(
        "install",
        parents=[options],
        allow_abbrev=False,
        help="install on the selected disks",
    )
    return p


def main() -> None:
    """Check the rescue environment and dispatch the requested installation step."""
    p = argument_parser()
    args = p.parse_args()
    if (
        os.geteuid()
        or platform.machine() != "x86_64"
        or not Path("/root/.oldroot/nfs").is_dir()
        or platform.freedesktop_os_release().get("VERSION_CODENAME") != "trixie"
        or not Path("/dev/kvm").is_char_device()
    ):
        p.error("requires root in amd64 Hetzner Debian 13 rescue with KVM enabled")
    if args.action == "prepare":
        script = resources.files("pve_install_hetzner").joinpath("prepare-rescue.sh")
        with resources.as_file(script) as path:
            subprocess.run(["/bin/bash", path], check=True, timeout=1800)
        return

    load_answers(args)
    missing = [
        field
        for field, value in (
            ("host.fqdn", args.fqdn),
            ("host.email", args.email),
            ("storage.disks", args.disk),
            (
                "access.ssh-public-key-file or access.ssh-public-key",
                args.ssh_key or args.ssh_public_key,
            ),
        )
        if not value
    ]
    if missing:
        p.error("missing required answers: " + ", ".join(missing))
    if len(args.disk) != 2:
        p.error("storage.disks requires exactly two disks for the mirror")
    args.timezone = args.timezone or "UTC"
    args.target_firmware = args.target_firmware or "auto"
    args.guest_subnet = args.guest_subnet or "192.168.20.0/24"
    args.repository = args.repository or "no-subscription"
    if args.repository not in ("no-subscription", "enterprise"):
        p.error("installation.repository must be no-subscription or enterprise")
    if args.target_firmware not in ("auto", "bios", "uefi"):
        p.error("installation.target-firmware must be auto, bios or uefi")
    args.uplink_name = args.uplink_name or "nic0"
    args.pin_nic = args.pin_nic or []
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if not re.fullmatch(rf"{label}(?:\.{label})+", args.fqdn) or len(args.fqdn) > 253:
        p.error("use a lowercase, fully qualified DNS hostname")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", args.email):
        p.error("enter a notification email address")
    if (
        not Path("/usr/share/zoneinfo", args.timezone)
        .resolve()
        .is_relative_to("/usr/share/zoneinfo")
        or not (Path("/usr/share/zoneinfo") / args.timezone).is_file()
    ):
        p.error("use an installed IANA timezone")
    os.umask(0o077)
    disks = target_disks(args.disk)
    key = read_public_key(args)
    network = network_config(
        args.guest_subnet, args.guest_ipv6, args.uplink_name, args.pin_nic
    )
    files = target_files(args, network.address, network.interfaces, network.sysctl)
    rescue, secure_boot = detect_rescue_firmware()
    automatic = args.target_firmware == "auto"
    target = rescue if automatic else args.target_firmware
    selection = "automatic" if automatic else "explicit override"
    next_boot = f"Select a mirror disk in {FIRMWARE_NAMES[target]} mode"
    print(f"{args.fqdn} | {args.iso or DEFAULT_ISO} | ZFS RAID1 | {args.repository}")
    print(f"Rescue boot mode       {FIRMWARE_NAMES[rescue]}")
    print(f"Disk boot mode         {FIRMWARE_NAMES[target]} ({selection})")
    print(f"Rescue Secure Boot     {secure_boot}")
    print(
        f"Target Secure Boot     {'Must be disabled' if target == 'uefi' else 'Not applicable to BIOS'}"
    )
    print(f"Next physical boot     {next_boot}")
    for path, node in disks:
        print(f"{path}: {node['model']} {node['serial']} ({node['size']} bytes)")
        print(f"  {disk_health(path)}")
    print(network.preview())
    print(network.interfaces)
    if secure_boot == "enabled":
        message = (
            "Installation blocked: disable Secure Boot in firmware and restart rescue."
        )
        if args.action == "install":
            p.error(message)
        print(message)
    if args.action == "install":
        with open("/run/lock/pve-rescue-install.lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            install(args, disks, network, files, key, target)
            pin_root_pool([path for path, _ in disks], target)
        print(
            f"Installer finished. {next_boot}, then connect with:\n"
            f"ssh -L 8006:127.0.0.1:8006 root@{network.address}\nOpen https://localhost:8006/"
        )


def interrupted(signum: int, _frame: FrameType | None) -> None:
    """Unwind the current installation when rescue receives a termination signal."""
    raise SystemExit(f"Interrupted by {signal.Signals(signum).name}")


def entry_point() -> None:
    """Run the CLI with signal handling and report operator-facing errors on stderr."""
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)
    try:
        main()
    except (
        ValueError,
        OSError,
        subprocess.SubprocessError,
        EOFError,
        KeyboardInterrupt,
    ) as exc:
        sys.exit(f"Installation stopped: {exc}")
