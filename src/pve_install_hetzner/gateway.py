# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Generate routing and scoped nftables rules for the two installed gateways."""

import ipaddress
import re
from dataclasses import dataclass

CONFIG_DIR = "/etc/pve-install-hetzner"
IPV6_OFF_HOOK = f"{CONFIG_DIR}/ipv6-off.sh"
NFT_GUARD = f"{CONFIG_DIR}/forwarding-guard.nft"
NFT_CONFIG = f"{CONFIG_DIR}/gateway.nft"
TRANSIT_HOOK = "/etc/network/if-up.d/pve-install-hetzner-ipv6"
IPV6_ERRORS = (
    "destination-unreachable, packet-too-big, time-exceeded, parameter-problem"
)


class NetworkOptionError(ValueError):
    """A network conflict the operator can resolve by editing the named options."""

    def __init__(self, message: str, *options: str) -> None:
        super().__init__(message)
        self.options = options


def validate_sdn_id(name: str) -> None:
    """Use a PVE SDN identifier that cannot be confused with a managed interface."""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{1,7}", name):
        raise ValueError(
            "SDN names require 2 to 8 ASCII letters or digits, starting with a letter"
        )
    if name in {"lo", "all", "default", "none", "local"} or name.startswith(
        ("fwbr", "fwln", "fwpr", "tap", "veth")
    ):
        raise ValueError(f"reserved SDN name: {name!r}")


@dataclass(frozen=True)
class GatewaySettings:
    """Schema 3 gateway choices. A missing IPv6 choice follows rescue availability."""

    gateway: str = "pve"
    ipv6: str | None = None
    zone: str = "zone0"
    wan_vnet: str = "fw0wan"
    transit_subnet: str = "192.168.199.0/30"
    host_tcp_ports: tuple[int, ...] = (22, 8006)
    host_ping: bool = True
    routed_ipv6: tuple[str, ...] = ()

    @property
    def firewall(self) -> bool:
        return self.gateway == "firewall-vm"

    def validate(self, guest_bridge: str) -> None:
        if self.gateway not in {"pve", "firewall-vm"}:
            raise NetworkOptionError("unknown network gateway", "gateway")
        if self.ipv6 not in {None, "off", "host-only", "host-and-guests"}:
            raise NetworkOptionError("unknown IPv6 mode", "ipv6")
        if self.firewall:
            for option, value in (
                ("zone", self.zone),
                ("wan_vnet", self.wan_vnet),
                ("guest_bridge", guest_bridge),
            ):
                try:
                    validate_sdn_id(value)
                except ValueError as exc:
                    raise NetworkOptionError(str(exc), option) from exc
            if len({self.zone, self.wan_vnet, guest_bridge}) != 3:
                raise NetworkOptionError(
                    "SDN zone, firewall WAN and workload VNet need distinct names",
                    "zone",
                    "wan_vnet",
                    "guest_bridge",
                )
            if any(
                type(port) is not int or not 1 <= port <= 65535
                for port in self.host_tcp_ports
            ):
                raise NetworkOptionError(
                    "host TCP ports must be integers from 1 to 65535", "host_tcp_ports"
                )
            if len(set(self.host_tcp_ports)) != len(self.host_tcp_ports):
                raise NetworkOptionError("duplicate host TCP port", "host_tcp_ports")
        if self.routed_ipv6 and not (self.firewall and self.ipv6 == "host-and-guests"):
            raise NetworkOptionError(
                "routed IPv6 addresses require firewall gateway with host-and-guests IPv6",
                "ipv6",
                "routed_ipv6",
            )

    def routed_prefixes(
        self, host: ipaddress.IPv6Address
    ) -> list[ipaddress.IPv6Network]:
        """Check the operator-supplied IPv6 allocations for the appliance."""
        if not self.routed_ipv6:
            raise NetworkOptionError(
                "supply IPv6 addresses or prefixes routed to the firewall",
                "routed_ipv6",
            )
        prefixes: list[ipaddress.IPv6Network] = []
        for value in self.routed_ipv6:
            try:
                network = ipaddress.IPv6Network(value)
            except ValueError as exc:
                raise NetworkOptionError(
                    f"invalid routed IPv6 prefix: {value}", "routed_ipv6"
                ) from exc
            if (
                not network.subnet_of(ipaddress.IPv6Network("2000::/3"))
                or host in network
            ):
                raise NetworkOptionError(
                    f"routed IPv6 prefix {network} must be global unicast and exclude the host",
                    "routed_ipv6",
                )
            if any(network.overlaps(other) for other in prefixes):
                raise NetworkOptionError(
                    f"overlapping routed IPv6 prefix {network}", "routed_ipv6"
                )
            prefixes.append(network)
        return prefixes


def host_ipv4_exceptions(settings: GatewaySettings) -> list[str]:
    """Return IPv4 protocol matches retained by the host, including ICMP errors."""
    matches = []
    if settings.host_tcp_ports:
        ports = ", ".join(map(str, sorted(settings.host_tcp_ports)))
        matches.append(f"tcp dport {{ {ports} }}")
    icmp = ["destination-unreachable", "time-exceeded", "parameter-problem"]
    if settings.host_ping:
        icmp.append("echo-request")
    matches.append(f"icmp type {{ {', '.join(icmp)} }}")
    return matches


def forwarding_guard(
    settings: GatewaySettings, public: ipaddress.IPv4Address, uplink: str
) -> str:
    """Keep management reachable if loading the full forwarding policy fails."""
    lines = [
        "destroy table inet pve_install_hetzner",
        "table inet pve_install_hetzner {",
        "    chain forward { type filter hook forward priority filter; policy drop; }",
    ]
    if settings.firewall:
        dest = f'iifname "{uplink}" ip daddr {public}'
        lines.extend(
            [
                "    chain input {",
                "        type filter hook input priority filter; policy accept;",
                f"        {dest} ct state established,related accept",
            ]
        )
        lines.extend(
            f"        {dest} {match} accept" for match in host_ipv4_exceptions(settings)
        )
        lines.extend([f"        {dest} drop", "    }"])
    return "\n".join([*lines, "}"]) + "\n"


def nft_config(
    settings: GatewaySettings,
    public: ipaddress.IPv4Address,
    subnet: ipaddress.IPv4Network,
    uplink: str,
    internal: str,
    prefixes: list[ipaddress.IPv6Network],
) -> str:
    """Replace only the installer table, atomically, even when already loaded."""
    firewall = settings.firewall
    private = str(subnet[2]) if firewall else str(subnet)
    inbound = f'iifname "{uplink}" oifname "{internal}"'
    outbound = f'iifname "{internal}" oifname "{uplink}"'
    rules = [
        "destroy table inet pve_install_hetzner",
        "table inet pve_install_hetzner {",
        "    chain prerouting {",
        "        type nat hook prerouting priority dstnat; policy accept;",
    ]
    if firewall:
        dest = f'iifname "{uplink}" ip daddr {public}'
        rules.extend(
            f"        {dest} {match} return" for match in host_ipv4_exceptions(settings)
        )
        rules.append(f"        {dest} dnat ip to {subnet[2]}")
    else:
        rules.append(f'        include "{CONFIG_DIR}/publish-ipv4.nft"')
    rules.extend(
        [
            "    }",
            "    chain postrouting {",
            "        type nat hook postrouting priority srcnat; policy accept;",
            f"        {outbound} ip saddr {private} masquerade",
            "    }",
            "    chain forward {",
            "        type filter hook forward priority filter; policy accept;",
            f"        {outbound} ip saddr {private} accept",
            f"        {inbound} ip daddr {private} ct state established,related accept",
            f"        {inbound} ip daddr {private} ct status dnat accept",
        ]
    )
    if prefixes:
        allowed = ", ".join(map(str, prefixes))
        rules.append(f"        {outbound} ip6 saddr {{ {allowed} }} accept")
        if firewall:
            rules.append(f"        {inbound} ip6 daddr {{ {allowed} }} accept")
        else:
            rules.extend(
                [
                    f"        {inbound} ip6 daddr {{ {allowed} }} ct state established,related accept",
                    f"        {inbound} ip6 daddr {{ {allowed} }} icmpv6 type {{ {IPV6_ERRORS} }} accept",
                    f'        include "{CONFIG_DIR}/publish-ipv6.nft"',
                ]
            )
    else:
        # A second uplink or VNet must not accidentally route guest IPv6 either.
        rules.extend(
            [
                f'        iifname "{internal}" oifname != "{internal}" meta nfproto ipv6 drop',
                f'        oifname "{internal}" iifname != "{internal}" meta nfproto ipv6 drop',
            ]
        )
    # Other interfaces and same-LAN guest traffic retain their own firewall policy.
    rules.extend(
        [
            f'        iifname "{uplink}" drop',
            f'        oifname "{uplink}" drop',
            "    }",
            "}",
        ]
    )
    return "\n".join(rules) + "\n"


def ipv6_off_files(devices: list[str]) -> dict[str, str]:
    """Prevent SLAAC on managed host links, including interfaces created by SDN."""
    return {
        "/etc/sysctl.d/91-pve-install-hetzner-ipv6.conf": "".join(
            f"-net.ipv6.conf.{name}.{setting}=0\n"
            for name in devices
            for setting in ("accept_ra", "autoconf")
        ),
        # A physical link can receive an RA before first boot writes the sysctls.
        # A WAN post-up hook removes only dynamic global addresses and RA routes.
        IPV6_OFF_HOOK: """#!/bin/sh
set -eu
for dev do
    sysctl -qw "net.ipv6.conf.$dev.accept_ra=0" "net.ipv6.conf.$dev.autoconf=0"
    ip -6 address flush dev "$dev" scope global dynamic
    ip -6 route flush dev "$dev" proto ra
done
""",
    }


def transit_routes(transit: str, prefixes: list[ipaddress.IPv6Network]) -> str:
    """Apply service routes after ifupdown2 brings the SDN-generated VNet up."""
    routes = "".join(
        f"ip -6 route replace {prefix} via fe80::2 dev {transit}\n"
        for prefix in prefixes
    )
    return (
        f'#!/bin/sh\nset -eu\n[ "${{IFACE:-}}" = "{transit}" ] || exit 0\n'
        f"ip -6 addr replace fe80::1/64 dev {transit} nodad\n" + routes
    )


def radvd_config(bridge: str, prefix: ipaddress.IPv6Network, dns: str) -> str:
    """Advertise the on-link /64 and any upstream IPv6 resolvers from rescue."""
    servers = [
        line.split()[1]
        for line in dns.splitlines()
        if line.startswith("nameserver ") and ":" in line
    ]
    rdnss = f"    RDNSS {' '.join(servers)} {{}};\n" if servers else ""
    return (
        f"interface {bridge} {{\n    AdvSendAdvert on;\n"
        f"    prefix {prefix} {{ AdvOnLink on; AdvAutonomous on; }};\n" + rdnss + "};\n"
    )
