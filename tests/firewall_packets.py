# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise a firewall VM with two isolated workload LANs using real packets."""

import ipaddress
import subprocess

from packet_lab import PacketLab

from pve_install_hetzner.gateway import (
    GatewaySettings,
    forwarding_guard,
    transit_routes,
)

PUBLIC = "198.51.100.2"
CLIENT = "198.51.100.1"
CLIENT6 = "2001:db8:ffff::1"
HOST6 = "2001:db8:200::2"
GUEST = "192.168.200.10"
GUEST6 = "2001:db8:200:1::10"
PREFIX = "2001:db8:200:1::/64"


def _attach(lab: PacketLab, bridge: str, node: str, nic: str) -> None:
    port = f"{node}-{nic}"
    lab.link("", port, node, nic)
    lab.run("", "ip", "link", "set", port, "master", bridge)


def _address(lab: PacketLab, ns: str, nic: str, cidr: str) -> None:
    options = ["nodad"] if ":" in cidr else []
    lab.run(ns, "ip", "address", "replace", cidr, "dev", nic, *options)


def _layout(lab: PacketLab) -> None:
    for node in ("outside", "appliance", "workload", "neighbour", "isolated"):
        lab.namespace(node)
    lab.link("", "hetzwan0", "outside", "wan")
    for bridge in ("fw0wan", "lan0", "lan1"):
        lab.run("", "ip", "link", "add", bridge, "type", "bridge")
        lab.run("", "ip", "link", "set", bridge, "up")
    for bridge, nic in (("fw0wan", "wan"), ("lan0", "net1"), ("lan1", "net2")):
        _attach(lab, bridge, "appliance", nic)
    _attach(lab, "lan0", "workload", "net0")
    _attach(lab, "lan0", "neighbour", "net0")
    _attach(lab, "lan1", "isolated", "net0")

    for ns in ("", "appliance"):
        lab.run(
            ns,
            "sysctl",
            "-qw",
            "net.ipv4.ip_forward=1",
            "net.ipv6.conf.all.forwarding=1",
        )
    _address(lab, "", "hetzwan0", PUBLIC + "/32")
    _address(lab, "outside", "wan", CLIENT + "/24")
    lab.run("", "ip", "route", "add", CLIENT + "/32", "dev", "hetzwan0")
    lab.run("", "ip", "route", "add", "default", "via", CLIENT)
    _address(lab, "", "fw0wan", "192.168.199.1/30")
    _address(lab, "appliance", "wan", "192.168.199.2/30")
    _address(lab, "appliance", "net1", "192.168.200.1/24")
    _address(lab, "appliance", "net2", "192.168.201.1/24")
    _address(lab, "workload", "net0", GUEST + "/24")
    lab.run("appliance", "ip", "route", "add", "default", "via", "192.168.199.1")
    lab.run("workload", "ip", "route", "add", "default", "via", "192.168.200.1")
    lab.run(
        "appliance",
        "nft",
        """
        table ip appliance {
            chain publish {
                type nat hook prerouting priority dstnat; policy accept;
                iifname "wan" ip daddr 192.168.199.2 tcp dport 443 dnat to 192.168.200.10
            }
            chain egress {
                type nat hook postrouting priority srcnat; policy accept;
                oifname "wan" ip saddr 192.168.200.0/24 masquerade
            }
            chain observe {
                type filter hook input priority filter; policy accept;
                iifname "wan" ip daddr 192.168.199.2 udp dport 22 counter
                iifname "wan" ip daddr 192.168.199.2 udp dport 8006 counter
            }
        }
        """,
    )


def _ipv6(lab: PacketLab, mode: str) -> None:
    _address(lab, "outside", "wan", CLIENT6 + "/128")
    _address(lab, "outside", "wan", "fe80::1/64")
    _address(lab, "", "hetzwan0", "fe80::7/64")
    if mode != "off":
        _address(lab, "", "hetzwan0", HOST6 + "/128")
    lab.run(
        "", "ip", "-6", "route", "add", "default", "via", "fe80::1", "dev", "hetzwan0"
    )
    lab.run(
        "outside",
        "ip",
        "-6",
        "route",
        "add",
        "2001:db8:200::/56",
        "via",
        "fe80::7",
        "dev",
        "wan",
    )
    _address(lab, "appliance", "wan", "fe80::2/64")
    _address(lab, "appliance", "net1", "2001:db8:200:1::1/64")
    _address(lab, "workload", "net0", GUEST6 + "/64")
    lab.run(
        "workload", "ip", "-6", "route", "add", "default", "via", "2001:db8:200:1::1"
    )
    lab.run(
        "appliance",
        "ip",
        "-6",
        "route",
        "add",
        "default",
        "via",
        "fe80::1",
        "dev",
        "wan",
    )
    # Deliberately provision the route even in the negative cases. The host must
    # enforce host-only/off even when another service turns on global forwarding.
    hook = transit_routes("fw0wan", [ipaddress.IPv6Network(PREFIX)])
    lab.run("", "env", "IFACE=fw0wan", "sh", "-ec", hook)
    for ns, addr in (
        ("workload", "fe80::10"),
        ("neighbour", "fe80::11"),
        ("isolated", "fe80::22"),
    ):
        _address(lab, ns, "net0", addr + "/64")


def check_firewall(lab: PacketLab, mode: str) -> None:
    """Run in a fresh namespace for one firewall IPv6 mode."""
    _layout(lab)
    _ipv6(lab, mode)
    prefixes = [PREFIX] if mode == "host-and-guests" else []
    lab.policy(
        GatewaySettings(gateway="firewall-vm", ipv6=mode, routed_ipv6=tuple(prefixes)),
        PUBLIC,
        "192.168.199.0/30",
        "hetzwan0",
        "fw0wan",
        prefixes,
    )
    for port in (22, 8006):
        lab.http("", PUBLIC, port)
    lab.http("outside", CLIENT, 443)
    lab.http("outside", CLIENT6, 443)
    lab.http("workload", GUEST, 443)
    lab.http("workload", GUEST6, 443)
    if mode != "off":
        lab.http("", HOST6, 8006)

    for port in (22, 8006):
        assert lab.query("outside", PUBLIC, port) == CLIENT
    assert lab.query("outside", PUBLIC, 443) == CLIENT
    assert lab.query("workload", CLIENT, 443) == PUBLIC
    lab.query("outside", HOST6, 8006, succeeds=mode != "off")
    lab.query("outside", GUEST6, 443, succeeds=bool(prefixes))
    if prefixes:
        assert lab.query("workload", CLIENT6, 443) == GUEST6
    else:
        lab.query("workload", CLIENT6, 443, succeeds=False)

    # UDP on these port numbers still belongs to the appliance.
    for port in (22, 8006):
        lab.run(
            "outside",
            "python3",
            "-c",
            f"import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.sendto(b'probe', ('{PUBLIC}', {port}))",
        )
    observed = lab.run(
        "appliance", "nft", "list", "chain", "ip", "appliance", "observe"
    )
    for port in (22, 8006):
        assert f"udp dport {port} counter packets 1 " in observed, observed

    # Same-LAN link-local works. LAN 1's address cannot be reached on LAN 0.
    lab.run("workload", "ping", "-6", "-c1", "-w2", "fe80::11%net0")
    lab.run("workload", "sh", "-ec", "! ping -6 -c1 -w1 fe80::22%net0")
    lab.run("appliance", "ip", "link", "set", "wan", "down")
    for port in (22, 8006):
        assert lab.query("outside", PUBLIC, port) == CLIENT
    lab.query("outside", PUBLIC, 443, succeeds=False)
    lab.query("workload", CLIENT, 443, succeeds=False)
    lab.query("outside", GUEST6, 443, succeeds=False)
    lab.query("workload", CLIENT6, 443, succeeds=False)

    # Even a guest which chooses the host bridge as its IPv6 gateway cannot
    # reach the Internet through the host's public uplink.
    _address(lab, "", "lan0", "fe80::b/64")
    lab.run(
        "workload",
        "ip",
        "-6",
        "route",
        "replace",
        "default",
        "via",
        "fe80::b",
        "dev",
        "net0",
    )
    lab.query("workload", CLIENT6, 443, succeeds=False)

    if mode == "host-and-guests":
        # A failed policy reload must not expose host services on appliance ports.
        lab.http("", PUBLIC, 8443)
        lab.run(
            "",
            "nft",
            forwarding_guard(
                GatewaySettings(gateway="firewall-vm"),
                ipaddress.IPv4Address(PUBLIC),
                "hetzwan0",
            ),
        )
        broken = lab.root / "broken.nft"
        broken.write_text("deliberate syntax error\n")
        assert (
            subprocess.run(
                ["nft", "-f", str(broken)], capture_output=True, timeout=5
            ).returncode
            != 0
        )
        assert lab.query("", PUBLIC, 8443) == PUBLIC
        lab.query("outside", PUBLIC, 8443, succeeds=False)
        for port in (22, 8006):
            assert lab.query("outside", PUBLIC, port) == CLIENT
        assert lab.query("", CLIENT, 443) == PUBLIC
