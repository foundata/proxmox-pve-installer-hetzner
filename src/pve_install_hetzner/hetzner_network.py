# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Render a standalone PVE node's configuration from its Hetzner rescue network."""

import ipaddress
import json
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NotRequired, TypedDict

from .gateway import (
    CONFIG_DIR,
    IPV6_OFF_HOOK,
    NFT_CONFIG,
    NFT_GUARD,
    TRANSIT_HOOK,
    GatewaySettings,
    NetworkOptionError,
    forwarding_guard,
    ipv6_off_files,
    nft_config,
    radvd_config,
    transit_routes,
)

SYS_CLASS_NET = Path("/sys/class/net")
DEFAULT_UPLINK_BRIDGE = "wanbr01"
DEFAULT_GUEST_BRIDGE = "vmbr0"


class Route(TypedDict):
    """Default route fields consumed from iproute2 JSON output."""

    dev: str
    gateway: str
    metric: NotRequired[int]
    prefsrc: NotRequired[str]


class Address(TypedDict):
    """IP address fields used to derive the installed network configuration."""

    local: str
    family: str
    scope: str
    prefixlen: int


class Link(TypedDict):
    """Fields used to identify the physical ports and current uplink addresses."""

    ifname: str
    link_type: str
    address: str
    permaddr: NotRequired[str]
    altnames: NotRequired[list[str]]
    addr_info: list[Address]


@dataclass(frozen=True)
class NetworkPort:
    """A physical rescue interface and its optional installation-time pin."""

    rescue_name: str
    mac: str
    installed_name: str | None


@dataclass(frozen=True)
class NetworkPlan:
    """Network configuration and the inventory reviewed before erasing disks."""

    uplink: NetworkPort
    other_ports: tuple[NetworkPort, ...]
    uplink_bridge: str
    guest_bridge: str
    address: str
    interfaces: str
    sysctl: str
    routing: tuple[str, ...]
    files: dict[str, str] = field(default_factory=dict)
    ipv6_mode: str | None = None
    management_ipv6: str | None = None

    @property
    def mac(self) -> str:
        """Return the hardware MAC of the installed management interface."""
        return self.uplink.mac

    def preview(self) -> str:
        """Display every physical port and the names selected for installation."""
        rows = ["Rescue interface | MAC address       | Installed name | Bridge"]
        for port in (self.uplink, *self.other_ports):
            bridge = self.uplink_bridge if port == self.uplink else "none"
            rows.append(
                f"{port.rescue_name:16} | {port.mac} | "
                f"{port.installed_name or '(unpinned)':14} | {bridge}"
            )
        return "\n".join(rows)

    def answer_section(self) -> str:
        """Give the upstream installer a MAC-to-name mapping for each selected port."""
        mapping = "\n".join(
            f"{json.dumps(port.mac)} = {json.dumps(port.installed_name)}"
            for port in (self.uplink, *self.other_ports)
            if port.installed_name is not None
        )
        return f"""[network]
source = "from-dhcp"

[network.interface-name-pinning]
enabled = true
[network.interface-name-pinning.mapping]
{mapping}"""

    def qemu_args(self) -> list[str]:
        """Expose selected MACs to the installer, with DHCP only on the uplink."""
        args = [
            "-netdev",
            "user,id=wan,restrict=on",
            "-device",
            f"virtio-net-pci,netdev=wan,mac={self.mac}",
        ]
        # An isolated hub per spare lets the installer write its .link rule.
        for index, port in enumerate(self.other_ports, start=1):
            if port.installed_name is not None:
                args.extend(
                    [
                        "-netdev",
                        f"hubport,id=spare{index},hubid={index}",
                        "-device",
                        f"virtio-net-pci,netdev=spare{index},mac={port.mac}",
                    ]
                )
        return args


def validate_interface_name(name: str) -> None:
    """Check the upstream installer pinning rules and the loopback reservation."""
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{1,14}", name):
        raise ValueError(
            f"invalid installed interface name {name!r}: use 2 to 15 ASCII "
            "letters, digits or underscores, starting with a letter"
        )
    if name in {"lo", "all", "default"} or re.fullmatch(
        r"(?:bond|vlan|vmbr)[0-9]+", name
    ):
        raise ValueError(f"reserved installed interface name: {name!r}")
    if re.fullmatch(r"eth[0-9]+", name):
        raise ValueError(f"name {name!r} can race with kernel interface enumeration")


def validate_bridge_name(name: str) -> None:
    """Check the Proxmox VE bridge naming convention and reserved network names."""
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,9}", name):
        raise ValueError(
            f"invalid bridge name {name!r}: use 1 to 10 ASCII letters, digits or "
            "underscores, starting with a letter"
        )
    # fwbr+ matches the firewall bridges in the guest conntrack rule below.
    if name in {"lo", "all", "default", "none"} or name.startswith("fwbr"):
        raise ValueError(f"reserved bridge name: {name!r}")


def normalize_mac(address: str) -> str:
    """Return a canonical 48-bit unicast Ethernet address."""
    mac = address.lower()
    if (
        not re.fullmatch(r"(?:[a-f0-9]{2}:){5}[a-f0-9]{2}", mac)
        or int(mac[:2], 16) & 1
        or mac == "00:00:00:00:00:00"
    ):
        raise ValueError(f"invalid unicast Ethernet MAC address: {address!r}")
    return mac


def parse_nic_pin(spec: str) -> tuple[str, str]:
    """Validate a MAC=NAME option before matching it to physical hardware."""
    address, sep, name = spec.partition("=")
    if not sep:
        raise ValueError(f"expected MAC=NAME for network.nic-pins, got {spec!r}")
    validate_interface_name(name)
    return normalize_mac(address), name


def physical_interfaces(links: list[Link]) -> dict[str, str]:
    """Identify the rescue system's physical Ethernet ports by permanent MAC."""
    physical: dict[str, str] = {}
    for link in links:
        name = link["ifname"]
        device = SYS_CLASS_NET / name / "device"
        if (
            link["link_type"] != "ether"
            or not device.exists()
            or (device / "physfn").exists()
        ):
            continue
        mac = normalize_mac(link.get("permaddr", link["address"]))
        if mac in physical.values():
            raise ValueError(f"ambiguous physical MAC address in rescue: {mac}")
        physical[name] = mac

    return physical


def nic_inventory() -> str:
    """List ports available for pinning independently of draft guest settings."""
    links: list[Link] = json.loads(ip_output("address", "show"))
    ports = physical_interfaces(links)
    route = default_route("-4")
    return "\n".join(
        f"{name}: {mac}"
        + (" (rescue uplink)" if route and route["dev"] == name else "")
        for name, mac in sorted(ports.items())
    )


def plan_ports(
    links: list[Link],
    rescue_uplink: str,
    uplink_name: str,
    pin_nic: Sequence[str],
    uplink_bridge: str,
    guest_bridge: str,
    extra_names: Sequence[tuple[str, str]] = (),
) -> tuple[NetworkPort, tuple[NetworkPort, ...]]:
    """Match requested names to permanent physical MACs, including unused ports."""
    validate_interface_name(uplink_name)
    physical = physical_interfaces(links)
    owners = {
        name: link["ifname"]
        for link in links
        for name in (link["ifname"], *link.get("altnames", []))
    }
    if rescue_uplink not in physical:
        raise ValueError(
            f"the rescue uplink {rescue_uplink!r} must be a physical Ethernet interface"
        )
    pins = {physical[rescue_uplink]: uplink_name}
    for spec in pin_nic:
        mac, target = parse_nic_pin(spec)
        if mac not in physical.values():
            raise NetworkOptionError(
                f"no physical rescue interface with MAC {mac}", "pin_nic"
            )
        if mac in pins:
            raise NetworkOptionError(f"duplicate pin for MAC {mac}", "pin_nic")
        if target in pins.values():
            options = (
                ("uplink_name", "pin_nic") if target == uplink_name else ("pin_nic",)
            )
            raise NetworkOptionError(
                f"duplicate installed interface name {target!r}", *options
            )
        pins[mac] = target

    if uplink_bridge == guest_bridge:
        raise NetworkOptionError(
            "the public and private bridges need distinct names",
            "uplink_bridge",
            "guest_bridge",
        )
    for option, bridge in (
        ("uplink_bridge", uplink_bridge),
        ("guest_bridge", guest_bridge),
        *extra_names,
    ):
        validate_bridge_name(bridge)
        if bridge in owners:
            raise NetworkOptionError(
                f"bridge name {bridge!r} belongs to rescue interface {owners[bridge]!r}",
                option,
            )
        if bridge in pins.values():
            raise NetworkOptionError(
                f"bridge name {bridge!r} is also a pinned NIC name",
                option,
                "uplink_name" if bridge == uplink_name else "pin_nic",
            )

    ports = {}
    for name, mac in sorted(physical.items()):
        installed_name = pins.get(mac)
        if installed_name is not None and owners.get(installed_name, name) != name:
            raise NetworkOptionError(
                f"installed name {installed_name!r} belongs to another interface",
                "uplink_name" if name == rescue_uplink else "pin_nic",
            )
        ports[name] = NetworkPort(name, mac, installed_name)
    return ports.pop(rescue_uplink), tuple(ports.values())


def ip_output(*args: str) -> bytes:
    """Read iproute2 JSON output for the requested network objects."""
    return subprocess.check_output(["ip", "-j", *args], timeout=30)


def default_route(family: str) -> Route | None:
    """Select the lowest-metric default route when its gateway is unambiguous."""
    routes: list[Route] = json.loads(ip_output(family, "route", "show", "default"))
    if not routes:
        return None
    metric = min(route.get("metric", 0) for route in routes)
    routes = [route for route in routes if route.get("metric", 0) == metric]
    if len(routes) != 1 or not routes[0].get("gateway") or not routes[0].get("dev"):
        raise ValueError(f"expected one {family} default route with a gateway")
    return routes[0]


def guest_ipv4_network(private_subnet: str) -> ipaddress.IPv4Network:
    """Check that a private IPv4 subnet can hold a gateway and a guest."""
    subnet = ipaddress.IPv4Network(private_subnet)
    if subnet.prefixlen > 30 or not any(
        subnet.subnet_of(ipaddress.IPv4Network(n))
        for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise ValueError(
            "guest subnet must be RFC 1918 with room for a gateway and a guest"
        )
    return subnet


def network_config(
    private_subnet: str | None,
    guest_ipv6: str | None,
    uplink_name: str = "nic0",
    pin_nic: Sequence[str] = (),
    *,
    uplink_bridge: str = DEFAULT_UPLINK_BRIDGE,
    guest_bridge: str = DEFAULT_GUEST_BRIDGE,
    topology: GatewaySettings | None = None,
) -> NetworkPlan:
    """Render host and guest networking from the selected physical rescue NICs."""
    route = default_route("-4")
    if route is None:
        raise ValueError("expected one -4 default route with a gateway")
    nic = route["dev"]
    links: list[Link] = json.loads(ip_output("address", "show"))
    extra_names: list[tuple[str, str]] = []
    if topology:
        topology.validate(guest_bridge)
        if topology.firewall:
            extra_names = [("wan_vnet", topology.wan_vnet), ("zone", topology.zone)]
            if uplink_bridge in (topology.wan_vnet, topology.zone):
                raise NetworkOptionError(
                    "SDN names collide with the uplink bridge",
                    "uplink_bridge",
                    "wan_vnet",
                    "zone",
                )
    uplink, other_ports = plan_ports(
        links, nic, uplink_name, pin_nic, uplink_bridge, guest_bridge, extra_names
    )
    link = next(link for link in links if link["ifname"] == nic)
    # Keep the bridge's active MAC when rescue overrides the hardware address.
    mac = normalize_mac(link["address"])
    addresses = [a for a in link["addr_info"] if a["scope"] == "global"]
    public_addresses = [
        ipaddress.IPv4Interface(f"{a['local']}/{a['prefixlen']}")
        for a in addresses
        if a["family"] == "inet"
    ]
    if source := route.get("prefsrc"):
        public_addresses = [
            address for address in public_addresses if str(address.ip) == source
        ]
    if len(public_addresses) != 1:
        raise ValueError(f"expected one global IPv4 address on the rescue uplink {nic}")
    public = public_addresses[0]
    gateway = ipaddress.IPv4Address(route["gateway"])
    subnet_option = "guest_subnet"
    if topology and topology.firewall:
        private_subnet = topology.transit_subnet
        subnet_option = "transit_subnet"
    if not private_subnet:
        raise NetworkOptionError("a guest subnet is required", subnet_option)
    try:
        subnet = guest_ipv4_network(private_subnet)
    except ValueError as exc:
        raise NetworkOptionError(str(exc), subnet_option) from exc
    if topology and topology.firewall and subnet.prefixlen != 30:
        raise NetworkOptionError(
            "the firewall transit subnet must be a /30", subnet_option
        )
    if subnet.overlaps(public.network) or gateway in subnet:
        raise NetworkOptionError("guest subnet overlaps the uplink", subnet_option)

    # A /32 and a link route force same-subnet traffic through Hetzner's router.
    interfaces = f"""auto lo
iface lo inet loopback

iface {uplink_name} inet manual

auto {uplink_bridge}
iface {uplink_bridge} inet static
    address {public.ip}/32
    hwaddress {mac}
    bridge-ports {uplink_name}
    bridge-stp off
    bridge-fd 0
    post-up ip route replace {gateway}/32 dev {uplink_bridge}
    post-up ip route replace default via {gateway} dev {uplink_bridge}
"""
    routing = [f"{uplink_bridge}  Management IPv4 {public.ip}/32 via {gateway}"]
    try:
        v6route = None if topology and topology.ipv6 == "off" else default_route("-6")
    except ValueError as exc:
        if not topology:
            raise
        if topology.ipv6 is not None:
            raise NetworkOptionError(str(exc), "ipv6") from exc
        v6route = None
    ipv6 = [
        ipaddress.IPv6Interface(f"{a['local']}/{a['prefixlen']}")
        for a in addresses
        if a["family"] == "inet6"
    ]
    if v6route and (source := v6route.get("prefsrc")):
        ipv6 = [address for address in ipv6 if str(address.ip) == source]
    if topology:
        host6 = (
            ipv6[0] if len(ipv6) == 1 and v6route and v6route["dev"] == nic else None
        )
        return gateway_plan(
            topology,
            uplink,
            other_ports,
            uplink_bridge,
            guest_bridge,
            public.ip,
            subnet,
            interfaces,
            routing,
            host6,
            ipaddress.IPv6Address(v6route["gateway"]) if host6 and v6route else None,
        )

    if v6route or ipv6:
        if len(ipv6) != 1 or not v6route or v6route["dev"] != nic:
            raise ValueError(
                "expected one global IPv6 address and default route on the uplink"
            )
        gateway6 = ipaddress.IPv6Address(v6route["gateway"])
        routing.append(f"{uplink_bridge}  Management IPv6 {ipv6[0]} via {gateway6}")
        interfaces += f"""
iface {uplink_bridge} inet6 static
    address {ipv6[0]}
    gateway {gateway6}
"""

    nat = f"POSTROUTING -s {subnet} -o {uplink_bridge} -j MASQUERADE"
    zone = "PREROUTING -i fwbr+ -j CT --zone 1"
    interfaces += f"""
auto {guest_bridge}
iface {guest_bridge} inet static
    address {subnet[1]}/{subnet.prefixlen}
    bridge-ports none
    bridge-stp off
    bridge-fd 0
    post-up iptables-legacy -t nat -C {nat} || iptables-legacy -t nat -A {nat}
    post-down iptables-legacy -t nat -D {nat}
    post-up iptables-legacy -t raw -C {zone} || iptables-legacy -t raw -I {zone}
    post-down iptables-legacy -t raw -D {zone}
"""
    routing.append(
        f"{guest_bridge}  Guest IPv4 {subnet}, gateway {subnet[1]}, NAT via {uplink_bridge}"
    )
    sysctl = "net.ipv4.ip_forward=1\n"
    if guest_ipv6:
        guest = ipaddress.IPv6Network(guest_ipv6)
        if (
            not ipv6
            or not guest.subnet_of(ipv6[0].network)
            or ipv6[0].ip in guest
            or guest.prefixlen > 126
        ):
            raise NetworkOptionError(
                "guest IPv6 prefix must be a separate subnet within the routed allocation",
                "guest_ipv6",
            )
        interfaces += f"\niface {guest_bridge} inet6 static\n    address {guest[1]}/{guest.prefixlen}\n"
        routing.append(f"{guest_bridge}  Routed guest IPv6 {guest}, gateway {guest[1]}")
        sysctl += "net.ipv6.conf.all.forwarding=1\n"

    return NetworkPlan(
        uplink,
        other_ports,
        uplink_bridge,
        guest_bridge,
        str(public.ip),
        interfaces + "\nsource /etc/network/interfaces.d/*\n",
        sysctl,
        tuple(routing),
        management_ipv6=str(ipv6[0].ip) if ipv6 else None,
    )


def gateway_plan(
    settings: GatewaySettings,
    uplink: NetworkPort,
    other_ports: tuple[NetworkPort, ...],
    wan: str,
    lan: str,
    public: ipaddress.IPv4Address,
    subnet: ipaddress.IPv4Network,
    interfaces: str,
    routing: list[str],
    host6: ipaddress.IPv6Interface | None,
    gateway6: ipaddress.IPv6Address | None,
) -> NetworkPlan:
    """Finish a schema 3 plan without mixing SDN-owned and static bridge stanzas."""
    mode = settings.ipv6 or ("host-only" if host6 else "off")
    routing.insert(
        0,
        f"Gateway                {'Firewall gateway, optional subnetting' if settings.firewall else 'PVE gateway, flat network'}",
    )
    routing.append(f"IPv6                   {mode}")
    routed: list[ipaddress.IPv6Network] = []
    files: dict[str, str] = {}
    sysctl = "net.ipv4.ip_forward=1\n"
    if mode == "off":
        devices = [wan, lan]
        if uplink.installed_name:
            devices.append(uplink.installed_name)
        if settings.firewall:
            devices.append(settings.wan_vnet)
        files.update(ipv6_off_files(devices))
        interfaces += (
            f"    post-up /bin/sh {IPV6_OFF_HOOK} {wan} {uplink.installed_name}\n"
        )
    else:
        if not host6 or gateway6 is None:
            raise NetworkOptionError(
                "IPv6 needs a global address and a default route on the rescue uplink",
                "ipv6",
            )
        host_prefix = host6
        if mode == "host-and-guests":
            if not gateway6.is_link_local:
                raise NetworkOptionError(
                    "guest IPv6 requires a link-local upstream gateway", "ipv6"
                )
            if not settings.firewall and host6.network.prefixlen != 64:
                raise NetworkOptionError(
                    "guest SLAAC requires a routed /64 on the uplink", "ipv6"
                )
            host_prefix = ipaddress.IPv6Interface(f"{host6.ip}/128")
            routed = (
                settings.routed_prefixes(host6.ip)
                if settings.firewall
                else [host6.network]
            )
            sysctl += "net.ipv6.conf.all.forwarding=1\n"
        interfaces += f"\niface {wan} inet6 static\n    address {host_prefix}\n    gateway {gateway6}\n"
        routing.append(f"{wan}  Management IPv6 {host_prefix} via {gateway6}")

    if settings.firewall:
        transit = settings.wan_vnet
        routing.extend(
            [
                f"PVE transit address    {subnet[1]}/{subnet.prefixlen} on {transit}",
                f"Firewall WAN lease     {subnet[2]} (DHCP)",
                f"Attach workload VMs to {lan}",
                f"Host TCP ports         {', '.join(map(str, settings.host_tcp_ports)) or 'none'}",
                f"Host IPv4 ping         {'enabled' if settings.host_ping else 'forwarded to firewall'}",
            ]
        )
        if routed:
            files[TRANSIT_HOOK] = transit_routes(transit, routed)
            routing.extend(
                [
                    f"Firewall WAN IPv6      fe80::2/64, gateway fe80::1 on {transit}",
                    f"Routed to firewall     {', '.join(map(str, routed))}",
                ]
            )
    else:
        transit = lan
        interfaces += f"""
auto {lan}
iface {lan} inet static
    address {subnet[1]}/{subnet.prefixlen}
    bridge-ports none
    bridge-stp off
    bridge-fd 0
"""
        routing.append(
            f"{lan}  Guest IPv4 {subnet}, gateway {subnet[1]}, NAT via {wan}"
        )
        files[f"{CONFIG_DIR}/publish-ipv4.nft"] = (
            "# IPv4 DNAT rules for published guest services.\n"
        )
        if routed and host6:
            prefix = routed[0]
            guest_gateway = prefix[1] if prefix[1] != host6.ip else prefix[2]
            # Guests consider the host's /128 on-link. Proxy NDP for it on the LAN.
            interfaces += f"""
iface {lan} inet6 static
    address {guest_gateway}/64
    post-up sysctl -qw net.ipv6.conf.{lan}.proxy_ndp=1
    post-up ip -6 neigh replace proxy {host6.ip} dev {lan}
"""
            files["/etc/radvd.conf"] = radvd_config(lan, prefix, resolvers())
            files[f"{CONFIG_DIR}/publish-ipv6.nft"] = (
                "# IPv6 forwarding permissions for published guest services.\n"
            )
            routing.append(f"{lan}  SLAAC {prefix}, IPv6 gateway {guest_gateway}")
    files[NFT_GUARD] = forwarding_guard(settings, public, wan)
    files[NFT_CONFIG] = nft_config(settings, public, subnet, wan, transit, routed)
    return NetworkPlan(
        uplink,
        other_ports,
        wan,
        lan,
        str(public),
        interfaces + "\nsource /etc/network/interfaces.d/*\n",
        sysctl,
        tuple(routing),
        files,
        mode,
        str(host6.ip) if host6 and mode != "off" else None,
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
