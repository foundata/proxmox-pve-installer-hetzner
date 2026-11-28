# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Check gateway traffic in disposable namespaces without changing host networking."""

import argparse
import ipaddress
import os
import subprocess
import sys
import time
from pathlib import Path

from packet_lab import PacketLab

from pve_install_hetzner.gateway import (
    IPV6_OFF_HOOK,
    GatewaySettings,
    ipv6_off_files,
    radvd_config,
)


def check_slaac(lab: PacketLab) -> None:
    """Check automatic addressing and routing with a newly attached guest."""
    prefix = ipaddress.IPv6Network("2001:db8:1::/64")
    conf = lab.root / "radvd.conf"
    conf.write_text(radvd_config("vmbr0", prefix, "nameserver 2001:db8:2::1\n"))
    lab.run("", "radvd", "-c", "-C", str(conf))
    proc = subprocess.Popen(
        ["radvd", "-n", "-C", str(conf), "-m", "stderr_clean"], text=True
    )
    lab.processes.append(proc)
    lab.namespace("slaac")
    lab.link("", "guest1", "slaac", "eth0")
    lab.run("", "ip", "link", "set", "guest1", "master", "vmbr0")
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        route = lab.run("slaac", "ip", "-6", "route", "show", "default")
        addresses = lab.run("slaac", "ip", "-6", "address", "show", "scope", "global")
        if (
            "proto ra" in route
            and "2001:db8:1:" in addresses
            and "tentative" not in addresses
        ):
            assert (
                ipaddress.IPv6Address(lab.query("slaac", "2001:db8:2::1", 443))
                in prefix
            )
            break
        if proc.poll() is not None:
            raise RuntimeError(f"radvd exited with status {proc.returncode}")
        time.sleep(0.3)
    else:
        raise RuntimeError("workload did not receive a default route via SLAAC")

    # Treat the same RA-advertising network as an uplink for a node in IPv6 off mode.
    hook = ipv6_off_files(["eth0"])[IPV6_OFF_HOOK]
    lab.run("slaac", "sh", "-ec", hook, "ipv6-off", "eth0")
    assert not lab.run("slaac", "ip", "-6", "route", "show", "default")
    assert not lab.run("slaac", "ip", "-6", "addr", "show", "scope", "global")
    assert "fe80:" in lab.run("slaac", "ip", "-6", "addr", "show", "scope", "link")
    assert lab.run("slaac", "sysctl", "-n", "net.ipv6.conf.eth0.accept_ra") == "0"


def check_pve(lab: PacketLab) -> None:
    lab.namespace("outside")
    lab.namespace("workload")
    lab.link("", "hetzwan0", "outside", "wan")
    lab.run("", "ip", "link", "add", "vmbr0", "type", "bridge")
    lab.run("", "ip", "link", "set", "vmbr0", "up")
    lab.link("", "guest0", "workload", "lan")
    lab.run("", "ip", "link", "set", "guest0", "master", "vmbr0")
    lab.run("workload", "sysctl", "-qw", "net.ipv6.conf.lan.accept_ra=0")
    for ns, device, v4, v6 in [
        ("", "hetzwan0", "192.0.2.2/24", "2001:db8:1::2/128"),
        ("outside", "wan", "192.0.2.1/24", "2001:db8:2::1/64"),
        ("", "vmbr0", "192.168.200.1/24", "2001:db8:1::1/64"),
        ("workload", "lan", "192.168.200.10/24", "2001:db8:1::10/64"),
    ]:
        lab.run(ns, "ip", "addr", "add", v4, "dev", device)
        lab.run(ns, "ip", "-6", "addr", "add", v6, "dev", device, "nodad")
    lab.run("workload", "ip", "route", "add", "default", "via", "192.168.200.1")
    lab.run("workload", "ip", "-6", "route", "add", "default", "via", "2001:db8:1::1")
    lab.run("", "ip", "-6", "addr", "add", "fe80::2/64", "dev", "hetzwan0", "nodad")
    lab.run("outside", "ip", "-6", "addr", "add", "fe80::1/64", "dev", "wan", "nodad")
    lab.run(
        "outside",
        "ip",
        "-6",
        "route",
        "add",
        "2001:db8:1::/64",
        "via",
        "fe80::2",
        "dev",
        "wan",
    )
    lab.run(
        "", "ip", "-6", "route", "add", "default", "via", "fe80::1", "dev", "hetzwan0"
    )
    lab.run("outside", "ip", "route", "add", "192.168.200.0/24", "via", "192.0.2.2")
    lab.run(
        "",
        "sysctl",
        "-qw",
        "net.ipv4.ip_forward=1",
        "net.ipv6.conf.all.forwarding=1",
        "net.ipv6.conf.vmbr0.proxy_ndp=1",
    )
    lab.run(
        "", "ip", "-6", "neigh", "replace", "proxy", "2001:db8:1::2", "dev", "vmbr0"
    )

    def load(ipv6: str, publish4: str = "", publish6: str = "") -> None:
        lab.policy(
            GatewaySettings(ipv6=ipv6),
            "192.0.2.2",
            "192.168.200.0/24",
            "hetzwan0",
            "vmbr0",
            ["2001:db8:1::/64"] if ipv6 == "host-and-guests" else [],
            publish4,
            publish6,
        )

    for ns, addr, port in [
        ("outside", "192.0.2.1", 443),
        ("outside", "2001:db8:2::1", 443),
        ("workload", "192.168.200.10", 443),
        ("workload", "2001:db8:1::10", 443),
        ("", "192.0.2.2", 8006),
        ("", "2001:db8:1::2", 8006),
    ]:
        lab.http(ns, addr, port)

    load("host-and-guests")
    check_slaac(lab)
    assert lab.query("workload", "192.0.2.1", 443) == "192.0.2.2"
    assert lab.query("workload", "2001:db8:2::1", 443) == "2001:db8:1::10"
    assert lab.query("workload", "2001:db8:1::2", 8006) == "2001:db8:1::10"
    lab.query("outside", "192.168.200.10", 443, succeeds=False)
    lab.query("outside", "2001:db8:1::10", 443, succeeds=False)
    publish4 = 'iifname "hetzwan0" ip daddr 192.0.2.2 tcp dport 443 dnat ip to 192.168.200.10:443'
    publish6 = 'iifname "hetzwan0" oifname "vmbr0" ip6 daddr 2001:db8:1::10 tcp dport 443 accept'
    load("host-and-guests", publish4, publish6)
    assert lab.query("outside", "192.0.2.2", 443) == "192.0.2.1"
    assert lab.query("outside", "2001:db8:1::10", 443) == "2001:db8:2::1"
    for mode in ("host-only", "off"):
        load(mode)
        lab.query("workload", "2001:db8:2::1", 443, succeeds=False)
        lab.query("outside", "2001:db8:1::10", 443, succeeds=False)
        assert lab.query("outside", "192.0.2.2", 8006) == "192.0.2.1"
        if mode == "host-only":
            assert lab.query("outside", "2001:db8:1::2", 8006) == "2001:db8:2::1"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gateways", nargs="*", choices=["pve", "firewall-vm"])
    parser.add_argument("--isolated", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument(
        "--ipv6",
        choices=["off", "host-only", "host-and-guests"],
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()
    for gateway in args.gateways or ["pve", "firewall-vm"]:
        if not args.isolated:
            outer = [os.readlink(f"/proc/self/ns/{ns}") for ns in ("net", "mnt")]
            modes = (
                ["off", "host-only", "host-and-guests"]
                if gateway == "firewall-vm"
                else ["host-and-guests"]
            )
            for mode in [args.ipv6] if args.ipv6 else modes:
                subprocess.run(
                    [
                        "unshare",
                        "--user",
                        "--map-root-user",
                        "--mount",
                        "--net",
                        "--",
                        sys.executable,
                        str(Path(__file__).resolve()),
                        "--isolated",
                        *outer,
                        "--ipv6",
                        mode,
                        gateway,
                    ],
                    check=True,
                )
            continue
        with PacketLab(args.isolated) as lab:
            if gateway == "pve":
                check_pve(lab)
            else:
                from firewall_packets import check_firewall

                check_firewall(lab, args.ipv6)
        print(f"Gateway packet checks passed: {gateway} ({args.ipv6})", flush=True)


if __name__ == "__main__":
    main()
