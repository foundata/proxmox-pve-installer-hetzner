# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Render and run the installed node's one-time gateway setup."""

import ipaddress
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

CONFIG = Path("/etc/pve-install-hetzner")
STATE = Path("/var/lib/pve-install-hetzner")
SETUP_SCRIPT = "/usr/local/lib/pve-install-hetzner/gateway-setup.py"
POLICY = "pve-install-hetzner-forwarding.service"
SETUP = "pve-install-hetzner-gateway.service"
SDN = "/cluster/sdn"


def gateway_services() -> dict[str, str]:
    """Load forwarding rules on every boot and provision optional packages once."""
    return {
        SETUP_SCRIPT: Path(__file__).read_text(encoding="utf-8"),
        f"/etc/systemd/system/{POLICY}": f"""[Unit]
Description=Load Proxmox guest forwarding policy
DefaultDependencies=no
After=local-fs.target systemd-sysctl.service nftables.service
Before=network-pre.target networking.service shutdown.target
Conflicts=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f {CONFIG}/forwarding-guard.nft
ExecStart=/usr/sbin/nft -f {CONFIG}/gateway.nft
ExecStart=/usr/sbin/sysctl -p {CONFIG}/forwarding.conf

[Install]
WantedBy=networking.service multi-user.target
""",
        f"/etc/systemd/system/{SETUP}": f"""[Unit]
Description=Set up guest networking for Proxmox VE
After=network-online.target pve-cluster.service pvedaemon.service
Wants=network-online.target
ConditionPathExists=!{STATE}/gateway-ready

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {SETUP_SCRIPT}
TimeoutStartSec=20min
Restart=on-failure
RestartSec=2min

[Install]
WantedBy=multi-user.target
""",
    }


def sdn_files(
    zone: str, wan_vnet: str, lan_vnet: str, transit_subnet: str, dns_server: str | None
) -> dict[str, str]:
    """Describe the SDN objects to create only after pmxcfs and networking are up."""
    config = {
        "zone": zone,
        "wan": wan_vnet,
        "lan": lan_vnet,
        "transit": transit_subnet,
        "dns": dns_server,
    }
    return {str(CONFIG / "sdn.json"): json.dumps(config, indent=2) + "\n"}


def pvesh(*args: str) -> str:
    """Request a JSON response from the node's native SDN API."""
    return subprocess.check_output(
        ["pvesh", *args, "--output-format", "json"], text=True, timeout=180
    )


def provision_sdn(zone: str, wan: str, lan: str, transit: str, dns: str | None) -> None:
    """Create the simple zone and both VNets in one locked SDN transaction."""
    network = ipaddress.IPv4Network(transit)
    lease = str(network[2])
    subnet_path = f"{SDN}/vnets/{wan}/subnets"
    subnet_id = f"{zone}-{network.network_address}-{network.prefixlen}"
    # A power loss between requests leaves a pending configuration and native lock.
    # Resume only our own transaction, and never commit another operator's changes.
    local_lock = STATE / "sdn-token"
    native_lock = Path("/etc/pve/sdn/.lock")
    native_lock.parent.mkdir(exist_ok=True)
    if (
        local_lock.is_file()
        and native_lock.is_file()
        and (local_lock.read_bytes() == native_lock.read_bytes())
    ):
        token = local_lock.read_text()
    else:
        token = json.loads(pvesh("create", f"{SDN}/lock"))
        local_lock.write_text(token)
    lock = ["--lock-token", token]
    try:
        # Existing object checks support an interrupted transaction. Refuse to
        # adopt a differently configured network, including one with SDN SNAT.
        zone_args = {"type": "simple", "ipam": "pve", "dhcp": "dnsmasq"}
        ensure_object(f"{SDN}/zones", "zone", zone, zone_args, lock)
        for name, alias in (
            (wan, "Firewall VM 0 WAN (transit to PVE)"),
            (lan, "Workload LAN 0"),
        ):
            ensure_object(
                f"{SDN}/vnets",
                "vnet",
                name,
                {"type": "vnet", "zone": zone, "alias": alias},
                lock,
            )
        subnet_args = {
            "type": "subnet",
            "gateway": str(network[1]),
            "dhcp-range": f"start-address={lease},end-address={lease}",
        }
        if dns:
            subnet_args["dhcp-dns-server"] = dns
        ensure_object(
            subnet_path,
            "subnet",
            str(network),
            subnet_args,
            lock,
            existing_id=subnet_id,
        )
        pvesh("set", SDN, *lock, "--release-lock", "1")
    except Exception:
        # The lock was acquired with no pre-existing pending changes. PVE's
        # successful rollback also releases the token.
        if native_lock.exists() and native_lock.read_text() == token:
            pvesh("create", f"{SDN}/rollback", *lock, "--release-lock", "1")
        raise
    local_lock.unlink(missing_ok=True)

    # SDN apply starts a per-node worker. Its return alone does not confirm
    # that ifupdown and the managed DHCP instance are ready.
    for _ in range(90):
        if (
            all(Path("/sys/class/net", v, "bridge").exists() for v in (wan, lan))
            and subprocess.run(
                ["systemctl", "is-active", "--quiet", f"dnsmasq@{zone}"], check=False
            ).returncode
            == 0
        ):
            break
        time.sleep(1)
    else:
        raise RuntimeError(
            f"SDN apply did not bring up {wan}, {lan} and dnsmasq@{zone}"
        )
    route_hook = Path("/etc/network/if-up.d/pve-install-hetzner-ipv6")
    if route_hook.is_file():
        subprocess.run([route_hook], env={**os.environ, "IFACE": wan}, check=True)


def ensure_object(
    path: str,
    kind: str,
    name: str,
    properties: dict[str, str],
    lock: list[str],
    *,
    existing_id: str | None = None,
) -> None:
    """Create an absent object, or check that a retry found the same object."""
    identifier = existing_id or name
    objects = json.loads(pvesh("get", path))
    if any(item.get(kind) == identifier for item in objects):
        obj = json.loads(pvesh("get", f"{path}/{identifier}"))
        for key, expected in properties.items():
            actual = obj.get(key)
            if key == "dhcp-range":
                if actual == [
                    dict(field.split("=", 1) for field in expected.split(","))
                ]:
                    continue
            if actual != expected:
                raise RuntimeError(
                    f"Existing {kind} {identifier} has a different {key}"
                )
        if obj.get("snat"):
            raise RuntimeError(f"Existing subnet {identifier} enables SDN SNAT")
        return
    args = [f"--{kind}", name]
    for key, value in properties.items():
        args.extend([f"--{key}", value])
    pvesh("create", path, *args, *lock)


def setup() -> None:
    """Keep host management online while fetching guest services and applying SDN."""
    sdn = CONFIG / "sdn.json"
    ra = Path("/etc/radvd.conf").is_file()
    packages = []
    if not Path("/usr/lib/systemd/system/proxmox-firewall.service").is_file():
        packages.append("proxmox-firewall")
    if not shutil.which("nft"):
        packages.append("nftables")
    if sdn.exists():
        # Mask the distributor's catch-all DNS service before installing it.
        # PVE manages the zone-specific dnsmasq@<zone> instance separately.
        subprocess.run(["systemctl", "mask", "--now", "dnsmasq.service"], check=True)
        if not Path("/usr/lib/systemd/system/dnsmasq@.service").exists():
            packages.append("dnsmasq")
    if ra and not shutil.which("radvd"):
        packages.append("radvd")
    if packages:
        apt = ["apt-get", "-o", "DPkg::Lock::Timeout=180", "-o", "Acquire::Retries=3"]
        # The ISO provides Debian sources even before an enterprise PVE
        # subscription is activated. DNS, RA and nft are Debian packages.
        debian = Path("/etc/apt/sources.list.d/debian.sources")
        if "proxmox-firewall" not in packages and debian.is_file():
            apt += [
                "-o",
                f"Dir::Etc::sourcelist={debian}",
                "-o",
                "Dir::Etc::sourceparts=-",
            ]
        subprocess.run([*apt, "update"], check=True)
        subprocess.run(
            [*apt, "install", "--yes", "--no-install-recommends", *packages],
            check=True,
            env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
        )
    subprocess.run(["systemctl", "start", POLICY], check=True)
    # Legacy guest firewall bridges change conntrack behavior for IPv4 NAT.
    # Set only the backend; the operator controls cluster/host/guest policies.
    pvesh("set", "/nodes/localhost/firewall/options", "--nftables", "1")
    if ra:
        subprocess.run(["systemctl", "enable", "--now", "radvd.service"], check=True)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sdn.exists():
        provision_sdn(**json.loads(sdn.read_text()))
    (STATE / "gateway-ready").touch()


if __name__ == "__main__":
    setup()
