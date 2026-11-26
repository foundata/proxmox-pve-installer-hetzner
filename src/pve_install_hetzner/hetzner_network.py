# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Render a standalone PVE node's configuration from its Hetzner rescue network."""

import ipaddress
import json
import re
import subprocess
from pathlib import Path
from typing import TypedDict


class Route(TypedDict):
    """Default route fields consumed from iproute2 JSON output."""

    dev: str
    gateway: str


class Address(TypedDict):
    """IP address fields used to derive the installed network configuration."""

    local: str
    family: str
    scope: str
    prefixlen: int


class Link(TypedDict):
    """Link information for the physical rescue uplink."""

    address: str
    addr_info: list[Address]


def ip_output(*args: str) -> bytes:
    """Read iproute2 JSON output for the requested network objects."""
    return subprocess.check_output(["ip", "-j", *args], timeout=30)


def default_route(family: str) -> Route | None:
    """Return the unique default route, or None if the address family has none."""
    routes: list[Route] = json.loads(ip_output(family, "route", "show", "default"))
    if not routes:
        return None
    if len(routes) != 1 or not routes[0].get("gateway"):
        raise ValueError(f"expected one {family} default route with a gateway")
    return routes[0]


def network_config(
    private_subnet: str, guest_ipv6: str | None
) -> tuple[str, str, str, str]:
    """Render host and guest interfaces using the rescue addresses and gateway."""
    route = default_route("-4")
    if route is None:
        raise ValueError("expected one -4 default route with a gateway")
    nic = route["dev"]
    if not (Path("/sys/class/net") / nic / "device").exists():
        raise ValueError("the rescue uplink must be a physical Ethernet interface")
    links: list[Link] = json.loads(ip_output("address", "show", "dev", nic))
    (link,) = links
    mac = link["address"]
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
        raise ValueError("expected a 48-bit Ethernet address")
    addresses = [a for a in link["addr_info"] if a["scope"] == "global"]
    (public,) = [
        ipaddress.IPv4Interface(f"{a['local']}/{a['prefixlen']}")
        for a in addresses
        if a["family"] == "inet"
    ]
    gateway = ipaddress.IPv4Address(route["gateway"])
    subnet = ipaddress.IPv4Network(private_subnet)
    if subnet.prefixlen > 30 or not any(
        subnet.subnet_of(ipaddress.IPv4Network(n))
        for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise ValueError(
            "guest subnet must be RFC 1918 with room for a gateway and a guest"
        )
    if subnet.overlaps(public.network) or gateway in subnet:
        raise ValueError("guest subnet overlaps the uplink")

    # A /32 and a link route force same-subnet traffic through Hetzner's router.
    interfaces = f"""auto lo
iface lo inet loopback

iface uplink0 inet manual

auto vmbr0
iface vmbr0 inet static
    address {public.ip}/32
    hwaddress {mac}
    bridge-ports uplink0
    bridge-stp off
    bridge-fd 0
    post-up ip route replace {gateway}/32 dev vmbr0
    post-up ip route replace default via {gateway} dev vmbr0
"""
    v6route = default_route("-6")
    ipv6 = [
        ipaddress.IPv6Interface(f"{a['local']}/{a['prefixlen']}")
        for a in addresses
        if a["family"] == "inet6"
    ]
    if v6route or ipv6:
        if len(ipv6) != 1 or not v6route or v6route["dev"] != nic:
            raise ValueError(
                "expected one global IPv6 address and default route on the uplink"
            )
        interfaces += f"""
iface vmbr0 inet6 static
    address {ipv6[0]}
    gateway {ipaddress.IPv6Address(v6route["gateway"])}
"""

    nat = f"POSTROUTING -s {subnet} -o vmbr0 -j MASQUERADE"
    zone = "PREROUTING -i fwbr+ -j CT --zone 1"
    interfaces += f"""
auto vmbr1
iface vmbr1 inet static
    address {subnet[1]}/{subnet.prefixlen}
    bridge-ports none
    bridge-stp off
    bridge-fd 0
    post-up iptables-legacy -t nat -C {nat} || iptables-legacy -t nat -A {nat}
    post-down iptables-legacy -t nat -D {nat}
    post-up iptables-legacy -t raw -C {zone} || iptables-legacy -t raw -I {zone}
    post-down iptables-legacy -t raw -D {zone}
"""
    sysctl = "net.ipv4.ip_forward=1\n"
    if guest_ipv6:
        guest = ipaddress.IPv6Network(guest_ipv6)
        if (
            not ipv6
            or not guest.subnet_of(ipv6[0].network)
            or ipv6[0].ip in guest
            or guest.prefixlen > 126
        ):
            raise ValueError(
                "guest IPv6 prefix must be a separate subnet within the routed allocation"
            )
        interfaces += (
            f"\niface vmbr1 inet6 static\n    address {guest[1]}/{guest.prefixlen}\n"
        )
        sysctl += "net.ipv6.conf.all.forwarding=1\n"

    return (
        mac,
        str(public.ip),
        interfaces + "\nsource /etc/network/interfaces.d/*\n",
        sysctl,
    )


def resolvers() -> str:
    """Select up to three upstream DNS servers usable by the installed host."""
    for path in ("/run/systemd/resolve/resolv.conf", "/etc/resolv.conf"):
        if not Path(path).is_file():
            continue
        servers = []
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[0] == "nameserver":
                address = ipaddress.ip_address(fields[1])
                if not address.is_loopback and not address.is_link_local:
                    servers.append(f"nameserver {address}\n")
        if servers:
            return "".join(servers[:3])
    raise ValueError(
        "no usable upstream nameserver in the rescue resolver configuration"
    )
