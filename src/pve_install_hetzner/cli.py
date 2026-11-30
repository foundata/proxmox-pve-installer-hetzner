# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Install a standalone Proxmox VE node from a Hetzner rescue shell."""

import argparse
import fcntl
import ipaddress
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from functools import partial
from importlib import resources
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from types import FrameType

from . import media, terminal
from .answer_files import load_answers, save_answers
from .disks import GIB, TargetDisk, disk_inventory, target_disks
from .gateway import GatewaySettings, NetworkOptionError
from .gateway_setup import gateway_services, sdn_files
from .guidance import (
    WEB_ACCESS,
    complete_options,
    edit_settings,
    password_hash,
    read_public_key,
    select_disks,
)
from .health import disk_health
from .hetzner_network import NetworkPlan, network_config, nic_inventory, resolvers
from .pve_boot import detect_rescue_firmware, verify_installation
from .storage import disk_setup, validate_disk_count, validate_layout
from .web_access import native_web_allow_from, web_mode_sources

FIRMWARE_NAMES = {"bios": "Legacy BIOS", "uefi": "UEFI"}
OVMF_CODE = Path("/usr/share/OVMF/OVMF_CODE_4M.fd")
OVMF_VARS = Path("/usr/share/OVMF/OVMF_VARS_4M.fd")
PREVIEW_TOOLS = {
    "ssh-keygen": "openssh-client",
    "lsblk": "util-linux",
    "ip": "iproute2",
}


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
    sources = web_mode_sources(args.web_access, args.web_allow_from)
    if args.web_access in ("public", "allowlist"):
        # Only pveproxy receives this drop-in. SPICE reads the same defaults
        # file without the environment variable and stays bound to loopback.
        settings = (
            "# The web service opts in via its systemd drop-in. SPICE stays on loopback.\n"
            f'if [ "${{PVE_WEB_ACCESS:-}}" = {args.web_access} ]; then\n'
            "    unset LISTEN_IP\n"
        )
        if args.web_access == "allowlist":
            allowed = native_web_allow_from(sources)
            # The native deny policy rejects unmatched peers. Loopback permits
            # node-local clients, including workstation connections over SSH.
            settings += f'    POLICY=deny\n    ALLOW_FROM="{allowed}"\n'
        files["/etc/default/pveproxy"] += settings + "fi\n"
        files["/etc/systemd/system/pveproxy.service.d/web-access.conf"] = (
            f"[Service]\nEnvironment=PVE_WEB_ACCESS={args.web_access}\n"
        )
    if args.repository == "no-subscription":
        files["/etc/apt/sources.list.d/proxmox.sources"] = (
            "Types: deb\nURIs: http://download.proxmox.com/debian/pve\n"
            "Suites: trixie\nComponents: pve-no-subscription\n"
            "Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg\n"
        )
    return files


def first_boot(files: dict[str, str], *, zfs: bool = True) -> str:
    """Embed the standalone first-boot hook and its settings in one executable."""
    template = (
        resources.files("pve_install_hetzner")
        .joinpath("first_boot.py")
        .read_text(encoding="utf-8")
    )
    return "#!/usr/bin/python3\n" + template + f"\nconfigure({files!r}, zfs={zfs!r})\n"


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

{disk_setup(args.layout, len(args.disk))}

[first-boot]
source = "from-iso"
ordering = "before-network"
"""


def prepare_rescue(*packages: str, timeout: float = 1800) -> None:
    """Let a running package operation finish before cancelling preparation."""
    package = resources.files("pve_install_hetzner")
    stop_reason: str | None = None
    waiting = False

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        nonlocal stop_reason
        if stop_reason is None:
            stop_reason = signal.Signals(signum).name
            # Remember signals during spawn and cleanup. Interrupt only the first wait.
            if waiting:
                raise InterruptedError

    previous = {}
    try:
        for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            previous[sig] = signal.signal(sig, request_stop)
        with (
            resources.as_file(package) as directory,
            subprocess.Popen(
                ["/bin/bash", directory / "prepare-rescue.sh", *packages],
                stdin=subprocess.DEVNULL,
                stdout=sys.stderr,
                start_new_session=True,
            ) as shell,
        ):
            try:
                try:
                    waiting = True
                    if stop_reason is None:
                        shell.wait(timeout=timeout)
                finally:
                    waiting = False
            except InterruptedError:
                if stop_reason is None:
                    raise
            except subprocess.TimeoutExpired:
                stop_reason = f"{timeout:g}-second time limit"
            if stop_reason is not None:
                # Bash defers its TERM trap until its current foreground command exits.
                shell.terminate()
                print(
                    f"Stopping rescue preparation ({stop_reason}). "
                    "Waiting for the current command to finish.",
                    file=sys.stderr,
                    flush=True,
                )
                shell.wait()
            elif shell.returncode:
                raise subprocess.CalledProcessError(shell.returncode, shell.args)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if stop_reason is not None:
        raise ValueError(f"rescue preparation stopped ({stop_reason})")


def installation_tools(layout: str, firmware: str, *, download: bool) -> dict[str, str]:
    """Map required installation and boot verification tools to Debian packages."""
    tools = {
        "proxmox-auto-install-assistant": "proxmox-auto-install-assistant",
        "xorriso": "xorriso",
        "qemu-system-x86_64": "qemu-system-x86",
        "sfdisk": "fdisk",
    }
    if download:
        tools["curl"] = "curl"
    if layout in ("ext4", "xfs"):
        tools["grub-fstest"] = "grub-common"
    else:
        tools.update(blkid="util-linux", mtype="mtools", mcopy="mtools", mdir="mtools")
    if firmware == "uefi":
        tools.update(
            {str(OVMF_CODE): "ovmf", str(OVMF_VARS): "ovmf", "mtype": "mtools"}
        )
    return tools


def missing_dependencies(tools: dict[str, str]) -> list[str]:
    missing = []
    for tool in tools:
        if tool.startswith("/"):
            image = Path(tool)
            if not (
                image.is_file() and os.access(image, os.R_OK) and image.stat().st_size
            ):
                missing.append(tool)
        elif not shutil.which(tool):
            missing.append(tool)
    return missing


def ensure_rescue_tools(tools: dict[str, str]) -> None:
    """Install missing packages once, including when two rescue sessions need them."""
    if not missing_dependencies(tools):
        return
    with open("/run/lock/pve-rescue-packages.lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        missing = missing_dependencies(tools)
        if missing:
            packages = sorted({tools[tool] for tool in missing})
            terminal.phase(
                f"Installing packages in the live rescue system: {', '.join(packages)}"
            )
            prepare_rescue(*packages)
            if remaining := missing_dependencies(tools):
                raise ValueError(f"rescue tools still missing: {', '.join(remaining)}")


def check_workspace(free: int, iso_bytes: int, *, download: bool) -> None:
    """Reserve space for the source download, the build tree and the output ISO."""
    required = (3 if download else 2) * iso_bytes + GIB
    if free < required:
        raise ValueError(
            f"insufficient rescue workspace: need {required / GIB:.1f} GiB free"
        )


def check_memory() -> None:
    available = re.search(
        r"^MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text(), re.MULTILINE
    )
    if not available or int(available[1]) < 8 * 1024**2:
        raise ValueError("QEMU needs 8 GiB of available rescue memory")


def selected_network(args: argparse.Namespace) -> NetworkPlan:
    """Build the network for both the operator's preview and the final recheck."""
    settings = None
    subnet = args.guest_subnet
    if getattr(args, "schema_version", 1) == 3:
        if args.gateway == "firewall-vm":
            subnet = args.transit_subnet
            settings = GatewaySettings(
                gateway=args.gateway,
                ipv6=args.ipv6,
                zone=args.zone,
                wan_vnet=args.wan_vnet,
                transit_subnet=subnet,
                host_tcp_ports=tuple(args.host_tcp_ports),
                host_ping=args.host_ping,
                routed_ipv6=tuple(args.routed_ipv6 or ()),
            )
        else:
            settings = GatewaySettings(ipv6=args.ipv6)
    network = network_config(
        subnet,
        args.guest_ipv6,
        args.uplink_name,
        args.pin_nic,
        uplink_bridge=args.uplink_bridge,
        guest_bridge=args.guest_bridge,
        topology=settings,
    )
    if settings and settings.firewall:
        management_endpoints(args, network)
    return network


def management_endpoints(
    args: argparse.Namespace, network: NetworkPlan
) -> tuple[str | None, str | None]:
    """Find host addresses compatible with the web allowlist and port forwarding."""
    direct = args.web_access != "ssh-tunnel"
    public6 = network.management_ipv6
    ports = (
        args.host_tcp_ports
        if getattr(args, "gateway", None) == "firewall-vm"
        else (22, 8006)
    )
    ssh = network.address if 22 in ports else public6
    web = None
    if direct:
        families = {4, 6}
        if args.web_access == "allowlist":
            families = set()
            for value in args.web_allow_from:
                source = ipaddress.ip_network(value)
                mapped = (
                    isinstance(source, ipaddress.IPv6Network)
                    and source.network_address.ipv4_mapped
                )
                families.add(4 if mapped else source.version)
        if 8006 in ports and 4 in families:
            web = network.address
        elif 6 in families:
            web = public6
    if web is None and ssh is None:
        raise NetworkOptionError(
            "no remote management path: reserve TCP 22 for SSH or TCP 8006 for direct HTTPS",
            "host_tcp_ports",
            "web_access",
            "ipv6",
        )
    return web, ssh


def print_login_instructions(args: argparse.Namespace, network: NetworkPlan) -> None:
    """Show direct HTTPS access when available and an SSH tunnel in every mode."""
    reboot = terminal.style("Reboot the server.", "1", stream=sys.stdout)
    print(f"\nInstaller finished. {reboot}")
    web, ssh = management_endpoints(args, network)
    if web:
        authority = f"[{web}]" if ":" in web else web
        source = (
            f" from an allowed source ({', '.join(args.web_allow_from)})"
            if args.web_access == "allowlist"
            else ""
        )
        print(f"Open https://{authority}:8006/ in your workstation's browser{source}.")
    if args.web_access == "ssh-tunnel":
        print("The web interface is restricted to loopback.")
    if ssh is None:
        ssh = "PVE_MANAGEMENT_ADDRESS"
        print(
            "\nTCP 22 on the public IPv4 address is forwarded to the firewall VM.\n"
            "Replace PVE_MANAGEMENT_ADDRESS with a reachable PVE address before using this tunnel."
        )
    print(
        "\nTo connect through SSH, run on your workstation:\n"
        f"ssh -i ~/.ssh/your-private-key -N -L 127.0.0.1:8006:127.0.0.1:8006 root@{ssh}\n"
        "Use the private key matching the public key you supplied during installation.\n"
        "Leave the tunnel open and browse to https://localhost:8006/."
    )
    print("\nSign in as root@pam with the root password you set during installation.")


def planned_files(args: argparse.Namespace, network: NetworkPlan) -> dict[str, str]:
    """Bundle the reviewed topology with the host's access and boot settings."""
    files = target_files(args, network.address, network.interfaces, network.sysctl)
    if network.ipv6_mode is None:
        return files
    resolver_addresses = [
        ipaddress.ip_address(line.split()[1])
        for line in files["/etc/resolv.conf"].splitlines()
    ]
    ipv4_dns = [address for address in resolver_addresses if address.version == 4]
    if network.ipv6_mode == "off":
        if not ipv4_dns:
            raise ValueError("IPv6 is off but rescue supplies only IPv6 DNS servers")
        files["/etc/resolv.conf"] = "".join(
            f"nameserver {address}\n" for address in ipv4_dns
        )
    files.update(network.files)
    files.update(gateway_services())
    if args.gateway == "firewall-vm":
        dns = str(ipv4_dns[0]) if ipv4_dns else None
        files.update(
            sdn_files(
                args.zone, args.wan_vnet, network.guest_bridge, args.transit_subnet, dns
            )
        )
    return files


def verify_selection(
    args: argparse.Namespace, disks: list[TargetDisk], network: NetworkPlan
) -> None:
    """Recheck ownership and identity at the last point before opening the targets."""
    if target_disks(args.disk) != disks:
        raise ValueError("disk inventory changed after preview")
    if selected_network(args) != network:
        raise ValueError(
            "physical NICs or public network configuration changed after preview"
        )


def qemu_command(
    cdrom: Path,
    disks: list[TargetDisk],
    network: NetworkPlan,
    efi_variables: Path | None,
) -> list[str | Path]:
    """Build the KVM installer command from the reviewed devices and prepared media."""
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
        cdrom.with_name("kernel"),
        "-initrd",
        cdrom.with_name("initrd"),
        "-cdrom",
        cdrom,
        "-append",
        "ramdisk_size=16777216 rw quiet console=ttyS0,115200 proxmox-start-auto-installer",
    ]
    if efi_variables is not None:
        qemu.extend(
            [
                "-drive",
                f"if=pflash,format=raw,readonly=on,file={OVMF_CODE}",
                "-drive",
                f"if=pflash,format=raw,file={efi_variables}",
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
    return qemu


def _wait_for_installer(vm: subprocess.Popen[bytes], log_fd: int, timeout: int) -> int:
    """Report elapsed time and serial log activity while waiting for QEMU to exit."""
    started = last_output = monotonic()
    deadline = started + timeout
    next_report = started + 60
    size = os.fstat(log_fd).st_size
    while True:
        try:
            return vm.wait(timeout=max(0, min(next_report, deadline) - monotonic()))
        except subprocess.TimeoutExpired:
            now = monotonic()
            if now >= deadline:
                raise

        current_size = os.fstat(log_fd).st_size
        if current_size != size:
            last_output = now
            size = current_size
        elapsed = int(now - started)
        quiet_minutes = int((now - last_output) // 60)
        status = f"{elapsed} seconds elapsed"
        if quiet_minutes >= 5:
            status += f", no serial output for {quiet_minutes} minutes; installation may be stalled"
        terminal.phase(f"Still installing… ({status})")
        next_report = started + (elapsed // 60 + 1) * 60


def install(
    args: argparse.Namespace,
    disks: list[TargetDisk],
    network: NetworkPlan,
    files: dict[str, str],
    key: str,
    hashed: str,
    target_firmware: str,
    *,
    release: media.Release,
) -> None:
    """Authorize the selected disks before preparing rescue tools or ISO media."""
    if not args.unattended:
        phrase = "ERASE " + " ".join(str(path) for path, _ in disks)
        terminal.tell("")
        terminal.heading("Erase the selected disks")
        terminal.tell(
            "Once the ISO is verified, installation will overwrite all data on the selected disks. "
            "Press Ctrl+C to cancel."
        )
        while True:
            terminal.tell(f"Type exactly:\n{phrase}")
            if terminal.ask("Erase confirmation") == phrase:
                break
            terminal.problem("The phrase did not match. Try again.")
    ensure_rescue_tools(
        installation_tools(args.layout, target_firmware, download=args.iso is None)
    )
    _run_installer(
        args, disks, network, files, key, hashed, target_firmware, release=release
    )


def _run_installer(
    args: argparse.Namespace,
    disks: list[TargetDisk],
    network: NetworkPlan,
    files: dict[str, str],
    key: str,
    hashed: str,
    target_firmware: str,
    *,
    release: media.Release,
) -> None:
    """Verify and prepare the ISO, recheck the hardware and launch the installer."""
    with tempfile.TemporaryDirectory(dir="/root", prefix="pve-install-") as temp:
        work = Path(temp)
        iso: Path = args.iso or work / release.filename
        if args.iso is None:
            url = media.download_url(release.filename)
            free = shutil.disk_usage(work).free
            check_workspace(free, release.size or 1, download=True)
            limit = release.size or max(1, (free - GIB) // 3)
            terminal.phase(f"Downloading installation ISO from {url}")
            subprocess.run(
                [
                    "curl",
                    "-fL",
                    "--globoff",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "--max-filesize",
                    str(limit),
                    "--retry",
                    "3",
                    "-o",
                    iso,
                    url,
                ],
                stdout=sys.stderr,
                check=True,
                timeout=1800,
            )
        terminal.phase("Checking installation ISO checksum")
        media.verify_digest(iso, media.file_digest(iso), release)
        terminal.phase(f"Verified ISO checksum for {release.filename}")
        check_workspace(
            shutil.disk_usage(work).free, iso.stat().st_size, download=False
        )
        toml = work / "answer.toml"
        toml.write_text(answer(args, network, key, hashed), encoding="utf-8")
        hook = work / "first-boot"
        hook.write_text(
            first_boot(files, zfs=args.layout.startswith("zfs-")), encoding="utf-8"
        )
        hook.chmod(0o700)
        cdrom = work / "install.iso"
        terminal.phase("Preparing unattended installation media")
        subprocess.run(
            ["proxmox-auto-install-assistant", "validate-answer", toml],
            stdout=sys.stderr,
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
            stdout=sys.stderr,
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
            stdout=sys.stderr,
            check=True,
            timeout=900,
        )
        efi_variables = None
        if target_firmware == "uefi":
            efi_variables = work / "vars.fd"
            shutil.copyfile(OVMF_VARS, efi_variables)
        qemu = qemu_command(cdrom, disks, network, efi_variables)
        check_memory()
        verify_selection(args, disks, network)
        with tempfile.NamedTemporaryFile(
            prefix="pve-console-", suffix=".log", dir="/root", delete=False
        ) as log:
            terminal.phase(
                "Installing Proxmox VE. Allow at least a few minutes.\n"
                f"Follow the serial log (e.g. in another SSH session) with tail -f {log.name}"
            )
            with subprocess.Popen([*qemu, "-serial", f"file:{log.name}"]) as vm:
                limit_seconds = 45 * 60
                try:
                    if _wait_for_installer(vm, log.fileno(), limit_seconds):
                        raise ValueError(f"QEMU failed; inspect {log.name}")
                except subprocess.TimeoutExpired:
                    raise ValueError(
                        f"QEMU installation timed out after {limit_seconds} seconds. "
                        f"See {log.name}"
                    ) from None
                finally:
                    if vm.poll() is None:
                        vm.kill()
                    # The Popen context waits for the child before the log is read.
            if b"Installation done, powering off..." not in log.read():
                raise ValueError(
                    f"installer success was not confirmed; inspect {log.name}"
                )


def argument_parser() -> argparse.ArgumentParser:
    """Construct the rescue commands and their execution options."""
    p = argparse.ArgumentParser(
        prog="pve-install-hetzner",
        description=__doc__,
        epilog="Run without a subcommand in a terminal for a guided installation.",
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version('pve-install-hetzner')}",
    )
    commands = p.add_subparsers(dest="action", required=True)
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument(
        "--answer-file",
        type=Path,
        metavar="PATH",
        help="read a pve-install-hetzner TOML answer file",
    )
    plan = commands.add_parser(
        "plan", parents=[options], allow_abbrev=False, help="preview the installation"
    )
    plan.add_argument(
        "--save-answer-file",
        type=Path,
        metavar="PATH",
        help="save the reviewed answers to a TOML file",
    )
    run = commands.add_parser(
        "install",
        parents=[options],
        allow_abbrev=False,
        help="install on the selected disks",
    )
    run.add_argument(
        "--unattended",
        action="store_true",
        help="authorize erasure of the specified disks without prompting",
    )
    return p


def review_action(action: str, network: NetworkPlan) -> str:
    preview = action == "plan"
    rows = [
        terminal.Row(
            "finish", "Finish preview" if preview else "Continue installation"
        ),
        terminal.Row("details", "Show /etc/network/interfaces"),
        terminal.Row("settings", "Edit settings"),
        terminal.Row("disks", "Change disks"),
    ]
    if not preview:
        rows.append(terminal.Row("cancel", "Cancel"))
    while True:
        choice = terminal.choose("Review the plan", rows, rows[0].key)
        if choice != "details":
            return choice
        terminal.heading("/etc/network/interfaces")
        terminal.tell(network.interfaces)


def review_plan(
    args: argparse.Namespace,
    network: NetworkPlan,
    *,
    guided: bool,
    parser: argparse.ArgumentParser,
) -> tuple[list[TargetDisk], str, dict[str, str], media.Release]:
    """Inspect the selected hardware and validate the exact plan being displayed."""
    disks = target_disks(args.disk)
    rescue, secure_boot = detect_rescue_firmware()
    automatic = args.target_firmware == "auto"
    target = rescue if automatic else args.target_firmware
    selection = "automatic" if automatic else "explicit override"
    emit = terminal.tell if guided else print
    if guided:
        terminal.tell("")
        terminal.heading("Installation plan")
    selected = args.pve_version or "latest"
    build = media.LATEST if selected == "latest" else selected
    emit(
        f"{args.fqdn} | {args.iso or f'proxmox-ve_{build}.iso'} | {args.layout} | {args.repository}"
    )
    if guided:
        emit(f"Notification email     {args.email}")
        emit(f"Timezone               {args.timezone}")
        terminal.tell("")
        terminal.heading("Boot firmware")
    emit(f"Rescue boot mode       {FIRMWARE_NAMES[rescue]}")
    emit(f"Disk boot mode         {FIRMWARE_NAMES[target]} ({selection})")
    emit(f"Rescue Secure Boot     {secure_boot}")
    emit(
        f"Target Secure Boot     {'Must be disabled' if target == 'uefi' else 'Not applicable to BIOS'}"
    )
    if target != rescue:
        emit(
            f"The server must be configured to boot its disks in {FIRMWARE_NAMES[target]} mode."
        )
    if guided:
        terminal.tell("")
        terminal.heading("Disks in installation order")
    for index, (choice, (path, node)) in enumerate(
        zip(args.disk, disks, strict=True), 1
    ):
        if args.layout == "zfs-raid10" and index % 2:
            emit(f"Mirror pair {index // 2 + 1}")
        if guided:
            emit(f"{index}. {path}  {node['model']}  {node['size'] / GIB:.1f} GiB")
            emit(f"   Serial {node['serial']}")
            emit(f"   {choice}")
        else:
            emit(
                f"{choice} ({path}): {node['model']} {node['serial']} ({node['size']} bytes)"
            )
        emit(
            f"  Logical sector {node['log-sec']} bytes, physical sector {node['phy-sec']} bytes"
        )
        health = disk_health(path)
        if guided and health.startswith("WARNING:"):
            terminal.problem(health)
        else:
            emit(f"  {health}")
    if guided:
        terminal.tell("")
        terminal.heading("Network")
    emit(network.preview())
    emit(f"Web interface access   {WEB_ACCESS[args.web_access]} (TCP 8006)")
    if args.web_access == "allowlist":
        emit(f"Allowed web clients    {', '.join(args.web_allow_from)}")
        emit("Loopback and SSH-tunnel access are also available.")
    for route in network.routing:
        emit(route)
    if not guided:
        emit(network.interfaces)
    try:
        if secure_boot == "enabled":
            raise ValueError("disable Secure Boot in firmware and restart rescue")
        validate_layout(args.layout, disks, target)
        files = planned_files(args, network)
        check_memory()
        if selected != "latest" and selected not in media.CATALOG:
            media.validate_version(selected)
            ensure_rescue_tools({"curl": "curl", "sqv": "sqv"})
        release = media.resolve(args.pve_version, args.iso)
        if release.size is None:
            emit(
                f"PVE {release.version}: published by Proxmox, untested with this installer"
            )
        if args.iso is not None:
            emit(f"Local installation media: {release.filename} (SHA-256 verified)")
            size = args.iso.stat().st_size
        else:
            url = media.download_url(release.filename)
            emit(f"ISO download URL       {url}")
            size = release.size or media.remote_size(url) or 0
            if not size:
                emit(
                    "ISO size is unknown. Install limits the download to the available rescue workspace."
                )
        check_workspace(
            shutil.disk_usage("/root").free, size, download=args.iso is None
        )
    except ValueError as exc:
        parser.exit(1, f"Installation blocked: {exc}\n")
    return disks, target, files, release


def main() -> None:
    """Check the rescue environment and dispatch the requested installation step."""
    p = argument_parser()
    bare = len(sys.argv) == 1 and sys.stdin.isatty()
    args = p.parse_args(["install"] if bare else None)
    if (
        os.geteuid()
        or platform.machine() != "x86_64"
        or not Path("/root/.oldroot/nfs").is_dir()
        or platform.freedesktop_os_release().get("VERSION_CODENAME") != "trixie"
        or not Path("/dev/kvm").is_char_device()
    ):
        p.error("requires root in amd64 Hetzner Debian 13 rescue with KVM enabled")
    load_answers(args)
    unattended = getattr(args, "unattended", False)
    interactive = sys.stdin.isatty() and not unattended
    if args.action == "install" and not interactive and not unattended:
        p.error("install requires a terminal or explicit --unattended authorization")
    os.umask(0o077)
    guided = interactive

    supplied_key = bool(args.ssh_key or args.ssh_public_key)
    if guided:
        terminal.welcome(preview=args.action == "plan")
    ensure_rescue_tools(PREVIEW_TOOLS)
    complete_options(
        args,
        interactive=interactive,
        disk_inventory=disk_inventory,
        nic_inventory=nic_inventory,
        validate_network=partial(selected_network, args),
    )
    while True:
        key = read_public_key(args, announce=guided and supplied_key)
        supplied_key = False
        network = selected_network(args)
        disks, target, files, release = review_plan(
            args, network, guided=guided, parser=p
        )
        if not guided:
            break
        action = review_action(args.action, network)
        if action == "cancel":
            terminal.tell("Installation cancelled.")
            return
        if action == "finish":
            break
        while True:
            if action == "settings":
                edit_settings(
                    args,
                    nic_inventory,
                    partial(selected_network, args),
                    disk_inventory,
                )
                try:
                    validate_disk_count(args.layout, len(args.disk))
                except ValueError:
                    action = "disks"
                else:
                    break
            selected = select_disks(args.layout, disk_inventory, args.disk)
            if selected is not None:
                args.disk = selected
                break
            action = "settings"

    if args.action == "plan":
        tools = installation_tools(args.layout, target, download=args.iso is None)
        if missing := missing_dependencies(tools):
            print("Install will add missing tools to rescue: " + ", ".join(missing))
        print(
            "Install verifies the source ISO and available workspace before using the disks."
        )
        if args.save_answer_file:
            destination = args.save_answer_file.absolute()
            if network.ipv6_mode is not None:
                args.ipv6 = network.ipv6_mode
            save_answers(args, destination)
            print(f"Saved the reviewed answers to {destination}")
        return
    with open("/run/lock/pve-rescue-install.lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not args.root_password_hash_file:
            ensure_rescue_tools({"openssl": "openssl"})
        hashed = password_hash(args)
        install(args, disks, network, files, key, hashed, target, release=release)
        terminal.phase("Checking installed boot files")
        verify_installation(args.layout, [path for path, _ in disks], target)
    print_login_instructions(args, network)


def interrupted(signum: int, _frame: FrameType | None) -> None:
    """Unwind the current installation when rescue receives a termination signal."""
    raise SystemExit(f"Interrupted by {signal.Signals(signum).name}")


def entry_point() -> None:
    """Run the CLI with signal handling and report operator-facing errors on stderr."""
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Installation stopped by operator.")
    except EOFError:
        sys.exit("Installation stopped because input ended.")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"Installation stopped: {exc}")
