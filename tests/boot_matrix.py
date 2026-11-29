# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Install and cold boot disposable disk images under KVM on a prepared rescue host."""

import argparse
import json
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from pve_install_hetzner import cli, media, pve_boot
from pve_install_hetzner import hetzner_network as net
from pve_install_hetzner.disks import GIB, DiskNode, TargetDisk
from pve_install_hetzner.guidance import WEB_ACCESS
from pve_install_hetzner.storage import (
    validate_disk_count,
    validate_layout,
    virtio_disk_name,
)

DISK_COUNT = {
    "ext4": 1,
    "xfs": 1,
    "zfs-single": 1,
    "zfs-mirror": 2,
    "zfs-stripe": 2,
    "zfs-raid10": 4,
    "zfs-raidz1": 3,
    "zfs-raidz2": 4,
    "zfs-raidz3": 5,
}
WAN = "52:54:00:98:44:01"
SPARE = "52:54:00:98:44:02"


def virtual_network(
    work: Path, uplink_name: str, uplink_bridge: str, guest_bridge: str
) -> net.NetworkPlan:
    """Render the installed network for QEMU user-mode networking."""
    links = []
    for name, mac in (("enp1s0", WAN), ("enp2s0", SPARE)):
        (work / name / "device").mkdir(parents=True)
        links.append(
            {
                "ifname": name,
                "link_type": "ether",
                "address": mac,
                "addr_info": [
                    {
                        "local": "10.0.2.15",
                        "prefixlen": 24,
                        "family": "inet",
                        "scope": "global",
                    },
                    {
                        "local": "2001:db8:4::15",
                        "prefixlen": 64,
                        "family": "inet6",
                        "scope": "global",
                    },
                ]
                if mac == WAN
                else [],
            }
        )
    output = {
        ("address", "show"): links,
        ("-4", "route", "show", "default"): [{"dev": "enp1s0", "gateway": "10.0.2.2"}],
        ("-6", "route", "show", "default"): [{"dev": "enp1s0", "gateway": "fe80::f00"}],
    }
    with (
        patch.object(net, "SYS_CLASS_NET", work),
        patch.object(
            net, "ip_output", side_effect=lambda *args: json.dumps(output[args])
        ),
    ):
        return net.network_config(
            "192.168.20.0/24",
            "2001:db8:4:0:1000::/80",
            uplink_name,
            [f"{SPARE}=storage0"],
            uplink_bridge=uplink_bridge,
            guest_bridge=guest_bridge,
        )


def create_disks(work: Path, count: int, sector_size: int) -> list[TargetDisk]:
    """Allocate fresh sparse images in a private directory created by this test."""
    disks = []
    for index in range(count):
        disk = work / f"disk{index}.raw"
        with disk.open("xb") as new:
            new.truncate(20 * GIB)
        node: DiskNode = {
            "name": virtio_disk_name(index),
            "type": "disk",
            "size": disk.stat().st_size,
            "ro": False,
            "model": "QEMU disk",
            "serial": f"test{index}",
            "wwn": None,
            "diskseq": index + 1,
            "log-sec": sector_size,
            "phy-sec": sector_size,
            "mountpoints": [],
        }
        disks.append((disk, node))
    return disks


def check_pool(status: str, layout: str, disk_count: int) -> None:
    """Check the number of healthy leaves and native vdev groupings in rpool."""
    entries = re.findall(r"^\s*(\S+)\s+ONLINE\s+\d+\s+\d+\s+\d+\s*$", status, re.M)
    groups = [
        name for name in entries if re.fullmatch(r"(mirror|raidz[123])-\d+", name)
    ]
    expected = {
        "zfs-mirror": ["mirror-0"],
        "zfs-raid10": [f"mirror-{index}" for index in range(disk_count // 2)],
        "zfs-raidz1": ["raidz1-0"],
        "zfs-raidz2": ["raidz2-0"],
        "zfs-raidz3": ["raidz3-0"],
    }.get(layout, [])
    if (
        not entries
        or entries[0] != "rpool"
        or groups != expected
        or len(entries) - len(groups) - 1 != disk_count
    ):
        raise ValueError(f"unexpected {layout} topology:\n{status}")


def check_regenerated_entries(ssh: list[str], firmware: str, disk_count: int) -> None:
    """Refresh every guest ESP and verify its regenerated kernel arguments."""
    esps = [f"/dev/{virtio_disk_name(index)}2" for index in range(disk_count)]
    script = r"""set -eu
firmware=$1
shift
guid=$(zpool get -H -o value guid rpool)
dataset=$(findmnt -n -o SOURCE /)
expected="root=ZFS=$guid/${dataset#rpool/}"
if [ "$firmware" = uefi ]; then
    source=/etc/kernel/cmdline
else
    source=/etc/default/grub.d/zfs.cfg
fi
# A unique marker distinguishes regeneration from the entries pinned before first boot.
sed -i 's/root=ZFS=/pve_matrix_refresh=1 root=ZFS=/' "$source"
proxmox-boot-tool refresh
esp=$(mktemp -d)
trap 'mountpoint -q "$esp" && umount "$esp"; rmdir "$esp"' EXIT
for partition do
    mount -t vfat -o ro,nodev,noexec,nosuid "$partition" "$esp"
    if [ "$firmware" = uefi ]; then
        set -- "$esp"/loader/entries/proxmox-*.conf
    else
        set -- "$esp/grub/grub.cfg"
    fi
    for entry do
        awk -v expected="$expected" -v firmware="$firmware" '
        (firmware == "uefi" && $1 == "options") ||
        (firmware == "bios" && $1 == "linux" && $2 ~ /vmlinuz-/) {
            seen=1; root=""; marker=0
            for (i=2; i<=NF; i++) {
                if ($i ~ /^root=/) root=$i
                if ($i == "pve_matrix_refresh=1") marker=1
            }
            if (root != expected || !marker) {
                print "Unexpected regenerated boot arguments in " FILENAME ": " $0 > "/dev/stderr"
                exit 1
            }
        }
        END { if (!seen) exit 1 }
        ' "$entry"
    done
    umount "$esp"
done
"""
    subprocess.run(
        [*ssh, "sh", "-s", "--", firmware, *esps],
        input=script,
        text=True,
        check=True,
        timeout=300,
    )


def cold_boot(
    work: Path,
    disks: list[Path],
    layout: str,
    firmware: str,
    key: Path,
    sector_size: int,
    network: net.NetworkPlan,
    web_access: str,
) -> None:
    """Boot only installed disks with fresh firmware and verify the system over SSH."""
    with socket.socket() as ssh_socket, socket.socket() as web_socket:
        ssh_socket.bind(("127.0.0.1", 0))
        web_socket.bind(("127.0.0.1", 0))
        port = ssh_socket.getsockname()[1]
        web_port = web_socket.getsockname()[1]
    # Reverse NIC order to exercise hardware-address pinning across a topology change.
    command: list[str | Path] = [
        "qemu-system-x86_64",
        "-enable-kvm",
        "-cpu",
        "host",
        "-machine",
        "q35",
        "-m",
        "3072",
        "-smp",
        "2",
        "-no-reboot",
        "-nographic",
        "-monitor",
        "none",
        "-netdev",
        "hubport,id=spare,hubid=1",
        "-device",
        f"virtio-net-pci,netdev=spare,mac={SPARE}",
        "-netdev",
        f"user,id=wan,restrict=on,hostfwd=tcp:127.0.0.1:{port}-10.0.2.15:22,"
        f"hostfwd=tcp:127.0.0.1:{web_port}-10.0.2.15:8006",
        "-device",
        f"virtio-net-pci,netdev=wan,mac={WAN}",
    ]
    if firmware == "uefi":
        variables = work / "fresh-vars.fd"
        shutil.copyfile(cli.OVMF_VARS, variables)
        command += [
            "-drive",
            f"if=pflash,format=raw,readonly=on,file={cli.OVMF_CODE}",
            "-drive",
            f"if=pflash,format=raw,file={variables}",
        ]
    for index, disk in enumerate(disks):
        command += [
            "-drive",
            f"file={disk},if=none,id=d{index},format=raw,cache=none",
            "-device",
            f"virtio-blk-pci,drive=d{index},logical_block_size={sector_size},physical_block_size={sector_size}",
        ]

    ssh = [
        "ssh",
        "-F",
        "/dev/null",
        "-oBatchMode=yes",
        "-oIdentitiesOnly=yes",
        "-oStrictHostKeyChecking=accept-new",
        f"-oUserKnownHostsFile={work / 'known_hosts'}",
        "-oConnectTimeout=2",
        "-i",
        str(key),
        "-p",
        str(port),
        "root@127.0.0.1",
    ]
    serial = work / "boot.log"
    with (
        serial.open("wb") as console,
        subprocess.Popen(command, stdout=console, stderr=console) as vm,
    ):
        try:
            deadline = time.monotonic() + 300
            while vm.poll() is None and time.monotonic() < deadline:
                try:
                    probe = subprocess.run(
                        [*ssh, "true"], capture_output=True, timeout=5
                    )
                except subprocess.TimeoutExpired:
                    continue
                if probe.returncode == 0:
                    break
                time.sleep(2)
            else:
                raise ValueError(
                    "SSH unavailable after cold boot:\n"
                    + serial.read_bytes()[-4000:].decode(errors="replace")
                )

            checks = f"""set -eu
test "$(systemctl show -p Result --value proxmox-first-boot-network-pre.service)" = success
test "$(cat /sys/block/vda/queue/logical_block_size)" = "{sector_size}"
test "$(cat /sys/class/net/{network.uplink.installed_name}/address)" = '{WAN}'
test "$(cat /sys/class/net/storage0/address)" = '{SPARE}'
test "$(basename "$(readlink /sys/class/net/{network.uplink.installed_name}/master)")" = {network.uplink_bridge}
test ! -e /sys/class/net/storage0/master
test -z "$(ip -o address show dev storage0 scope global)"
ip -4 route show default | grep -Fq 'via 10.0.2.2 dev {network.uplink_bridge}'
ip -4 -o address show dev {network.guest_bridge} | grep -Fq '192.168.20.1/24'
ip -6 route show default | grep -Fq 'via fe80::f00 dev {network.uplink_bridge}'
{"test -d" if firmware == "uefi" else "test ! -d"} /sys/firmware/efi
test "$(findmnt -n -o FSTYPE /)" = '{"zfs" if layout.startswith("zfs-") else layout}'
pveversion
curl -kfsS --retry 20 --retry-connrefused --retry-delay 2 https://127.0.0.1:8006/ -o /dev/null
pvesh get /nodes/$(hostname -s)/network --type any_bridge --output-format json |
    python3 -c 'import json, sys; names = {{b["iface"] for b in json.load(sys.stdin)}}; assert set(sys.argv[1:]) <= names' {network.uplink_bridge} {network.guest_bridge}
qm create 100 --net0 virtio,bridge={network.guest_bridge} --net1 virtio,bridge={network.uplink_bridge}
qm destroy 100
# Simulate a guest and upstream router at opposite ends of the installed network.
for pair in 'upstream {network.uplink_bridge}' 'private {network.guest_bridge}'; do
    set -- $pair
    ip netns add "$1"
    ip link add "v-$1" type veth peer name client netns "$1"
    ip link set "v-$1" master "$2"
    ip link set "v-$1" up
    ip -n "$1" link set client up
done
ip -n upstream addr add 10.0.2.253/24 dev client
ip route add 10.0.2.253/32 dev {network.uplink_bridge}
ip -n private addr add 192.168.20.10/24 dev client
ip -n private route add default via 192.168.20.1
ip netns exec private ping -4 -c 2 -W 3 10.0.2.253
ip -n upstream -6 addr add fe80::f00/64 dev client nodad
ip -n upstream -6 addr add 2001:db8:5::1/128 dev client nodad
ip -n upstream -6 route add 2001:db8:4:0:1000::/80 via 2001:db8:4::15 dev client onlink
ip -n private -6 addr add 2001:db8:4:0:1000::10/80 dev client nodad
ip -n private -6 route add default via 2001:db8:4:0:1000::1
ip netns exec private ping -6 -c 2 -W 3 2001:db8:5::1
set -- $SSH_CONNECTION
effective=$(sshd -T -C "user=root,addr=$1,host=$1,laddr=$3,lport=$4")
echo "$effective" | grep -Eq '^permitrootlogin (prohibit-password|without-password)$'
echo "$effective" | grep -Fxq 'pubkeyauthentication yes'
for port in {"8006 3128" if web_access == "ssh-tunnel" else "3128"}; do
    for attempt in $(seq 1 20); do
        sockets=$(ss -H -lnt "sport = :$port" | awk '{{print $4}}')
        [ -n "$sockets" ] && break
        sleep 1
    done
    [ -n "$sockets" ] || {{ echo "Missing listener on $port" >&2; exit 1; }}
    for socket in $sockets; do
        case "$socket" in
            "127.0.0.1:$port"|"[::1]:$port"|"[::ffff:127.0.0.1]:$port") ;;
            *) echo "Non-loopback listener on $socket" >&2; exit 1 ;;
        esac
    done
done
"""
            try:
                subprocess.run([*ssh, checks], check=True, timeout=120)
                page = subprocess.run(
                    [
                        "curl",
                        "--noproxy",
                        "*",
                        "--max-time",
                        "5",
                        "-kfsS",
                        f"https://127.0.0.1:{web_port}/",
                    ],
                    capture_output=True,
                    timeout=10,
                )
                if web_access == "public":
                    page.check_returncode()
                    if b"Proxmox" not in page.stdout:
                        raise ValueError(
                            "web interface did not return the Proxmox login page"
                        )
                elif not page.returncode:
                    raise ValueError(
                        "unexpected direct web access from the QEMU NAT address"
                    )
                # The guest script uses network namespaces so both IP families keep
                # each client's original source address at the web proxy.
                subprocess.run(
                    [*ssh, "umask 077; cat >/run/pve-matrix-client-key"],
                    input=key.read_bytes(),
                    check=True,
                    timeout=10,
                )
                subprocess.run(
                    [
                        *ssh,
                        "cat >/run/pve-matrix-web.py && python3 /run/pve-matrix-web.py "
                        + f"{web_access} {network.guest_bridge}",
                    ],
                    input=Path(__file__).with_name("web_access_guest.py").read_bytes(),
                    check=True,
                    timeout=100,
                )
            except subprocess.CalledProcessError:
                subprocess.run(
                    [
                        *ssh,
                        "systemctl --no-pager -l status spiceproxy.service pveproxy.service; "
                        "systemctl list-jobs --no-pager; ss -H -lnt; "
                        "journalctl -b --no-pager -u proxmox-first-boot-network-pre "
                        "-u spiceproxy -u pveproxy -n 60",
                    ],
                    timeout=20,
                )
                raise
            if layout.startswith("zfs-"):
                status = subprocess.check_output(
                    [*ssh, "zpool status rpool"], text=True, timeout=15
                )
                check_pool(status, layout, len(disks))
                check_regenerated_entries(ssh, firmware, len(disks))
        finally:
            vm.terminate()
            try:
                vm.wait(timeout=10)
            except subprocess.TimeoutExpired:
                vm.kill()


def run_case(
    layout: str,
    count: int,
    firmware: str,
    iso: Path,
    parent: Path,
    sector_size: int,
    uplink_name: str,
    uplink_bridge: str,
    guest_bridge: str,
    web_access: str,
) -> None:
    """Exercise production media creation, installation, verification and disk boot."""
    with tempfile.TemporaryDirectory(dir=parent, prefix=f"{layout}-{firmware}-") as tmp:
        work = Path(tmp)
        disks = create_disks(work, count, sector_size)
        paths = [disk for disk, _ in disks]
        identities = [disk.stat() for disk in paths]

        def image_targets(requested: list[str]) -> list[TargetDisk]:
            if requested != [str(disk) for disk in paths] or not all(
                disk.is_file()
                and not disk.is_symlink()
                and disk.stat().st_ino == original.st_ino
                for disk, original in zip(paths, identities, strict=True)
            ):
                raise ValueError(
                    "test disk no longer matches a newly created regular file"
                )
            return disks

        network = virtual_network(work, uplink_name, uplink_bridge, guest_bridge)
        args = argparse.Namespace(
            layout=layout,
            disk=list(map(str, paths)),
            guest_subnet="192.168.20.0/24",
            guest_ipv6="2001:db8:4:0:1000::/80",
            uplink_name=uplink_name,
            uplink_bridge=uplink_bridge,
            guest_bridge=guest_bridge,
            web_access=web_access,
            web_allow_from=["::/1", "::ffff:192.0.2.11"]
            if web_access == "allowlist"
            else [],
            pin_nic=[f"{SPARE}=storage0"],
            fqdn="pve.matrix.test",
            email="root@example.org",
            timezone="UTC",
            repository="enterprise",
            iso=iso,
            unattended=True,
        )
        validate_layout(layout, disks, firmware)
        key = work / "id_ed25519"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key],
            check=True,
            timeout=10,
        )
        public_key = key.with_suffix(".pub").read_text().strip()
        hashed = subprocess.check_output(
            ["openssl", "passwd", "-6", "-stdin"],
            input=secrets.token_urlsafe(32),
            text=True,
            timeout=10,
        ).strip()
        files = cli.target_files(
            args, network.address, network.interfaces, network.sysctl
        )
        # The restricted guest has no upstream DNS. A local refusal lets the
        # first-boot template update finish before systemd starts the SPICE proxy.
        files["/etc/resolv.conf"] = "nameserver 127.0.0.1\n"
        # Use the disposable inventory when the installer rechecks its targets.
        with (
            patch.object(cli, "target_disks", image_targets),
            patch.object(cli, "network_config", return_value=network),
        ):
            cli.install(
                args,
                disks,
                network,
                files,
                public_key,
                hashed,
                firmware,
                release=media.resolve(None, iso),
            )
        # Unlike a block device, a regular raw file cannot report its sector size.
        native_output = pve_boot.output

        def image_output(command: str, *args: str | Path) -> str:
            if command == "sfdisk":
                return native_output(command, "--sector-size", str(sector_size), *args)
            return native_output(command, *args)

        with patch.object(pve_boot, "output", image_output):
            pve_boot.verify_installation(layout, paths, firmware)
        cold_boot(work, paths, layout, firmware, key, sector_size, network, web_access)
        print(
            f"PASS {layout} {firmware} ({count} disks, {sector_size}-byte sectors, {uplink_name}, {web_access})",
            flush=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, default=Path("/root"))
    parser.add_argument("--layout", choices=DISK_COUNT, action="append")
    parser.add_argument("--firmware", choices=["bios", "uefi"], action="append")
    parser.add_argument(
        "--disk-count", type=int, help="override the disk count for one layout"
    )
    parser.add_argument("--sector-size", type=int, choices=(512, 4096), default=512)
    parser.add_argument(
        "--uplink-name", default="nic0", help="installed public interface name"
    )
    parser.add_argument("--web-access", choices=WEB_ACCESS, default="public")
    parser.add_argument("--uplink-bridge", default=net.DEFAULT_UPLINK_BRIDGE)
    parser.add_argument("--guest-bridge", default=net.DEFAULT_GUEST_BRIDGE)
    args = parser.parse_args()
    if args.sector_size == 4096 and "bios" in (args.firmware or []):
        parser.error("native 4K disks require UEFI")
    firmwares = args.firmware or (
        ["uefi"] if args.sector_size == 4096 else ["bios", "uefi"]
    )
    if args.disk_count is not None and len(args.layout or []) != 1:
        parser.error("--disk-count requires exactly one --layout")
    for layout in args.layout or DISK_COUNT:
        count = args.disk_count if args.disk_count is not None else DISK_COUNT[layout]
        validate_disk_count(layout, count)
        for firmware in firmwares:
            print(f"Installing {layout} in {firmware} mode", flush=True)
            run_case(
                layout,
                count,
                firmware,
                args.iso.resolve(strict=True),
                args.work_dir,
                args.sector_size,
                args.uplink_name,
                args.uplink_bridge,
                args.guest_bridge,
                args.web_access,
            )


if __name__ == "__main__":
    main()
