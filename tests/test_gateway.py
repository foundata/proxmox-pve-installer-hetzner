# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Check schema 3 network ownership, access exceptions and IPv6 route placement."""

from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Interface

import pytest

from pve_install_hetzner import hetzner_network as net
from pve_install_hetzner.gateway import (
    IPV6_OFF_HOOK,
    NFT_CONFIG,
    NFT_GUARD,
    TRANSIT_HOOK,
    GatewaySettings,
)


def render(
    settings: GatewaySettings, host6: str | None = "2001:db8:1::2/64"
) -> net.NetworkPlan:
    lan = "lan0" if settings.firewall else "vmbr0"
    return net.gateway_plan(
        settings,
        net.NetworkPort("eth0", "52:54:00:01:02:03", "nic0"),
        (),
        "hetzwan0",
        lan,
        IPv4Address("192.0.2.2"),
        IPv4Network(
            settings.transit_subnet if settings.firewall else "192.168.200.0/24"
        ),
        "",
        [],
        IPv6Interface(host6) if host6 else None,
        IPv6Address("fe80::1") if host6 else None,
    )


@pytest.mark.parametrize("gateway", ["pve", "firewall-vm"])
def test_public_ipv6_choice(gateway: str) -> None:
    plan = render(GatewaySettings(gateway=gateway))
    assert plan.ipv6_mode == "host-only"
    assert "address 2001:db8:1::2/64" in plan.interfaces
    assert "ipv6.conf.all.forwarding=1" not in plan.sysctl
    assert 'iifname "hetzwan0" drop' in plan.files[NFT_CONFIG]
    assert 'oifname "hetzwan0" drop' in plan.files[NFT_CONFIG]
    assert render(GatewaySettings(gateway=gateway), None).ipv6_mode == "off"
    off = render(GatewaySettings(gateway=gateway, ipv6="off"))
    assert "inet6" not in off.interfaces
    assert "disable_ipv6" not in off.sysctl
    assert f"/bin/sh {IPV6_OFF_HOOK} hetzwan0 nic0" in off.interfaces
    assert "scope global dynamic" in off.files[IPV6_OFF_HOOK]
    policy = off.files["/etc/sysctl.d/91-pve-install-hetzner-ipv6.conf"]
    assert "net.ipv6.conf.hetzwan0.accept_ra=0" in policy
    assert "net.ipv6.conf.nic0.autoconf=0" in policy
    with pytest.raises(ValueError, match="default route"):
        render(GatewaySettings(gateway=gateway, ipv6="host-only"), None)


def test_flat_slaac(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        net, "resolvers", lambda: "nameserver 2001:db8:2::53\nnameserver 192.0.2.53\n"
    )
    plan = render(GatewaySettings(ipv6="host-and-guests"))
    assert "2001:db8:1::2/128" in plan.interfaces
    assert "2001:db8:1::1/64" in plan.interfaces
    assert "neigh replace proxy 2001:db8:1::2 dev vmbr0" in plan.interfaces
    ra = plan.files["/etc/radvd.conf"]
    assert "interface vmbr0" in ra and "prefix 2001:db8:1::/64" in ra
    assert "RDNSS 2001:db8:2::53" in ra and "192.0.2.53" not in ra
    assert "forwarding=1" in plan.sysctl
    assert "ct status dnat accept" in plan.files[NFT_CONFIG]
    with pytest.raises(ValueError, match="SLAAC requires"):
        render(GatewaySettings(ipv6="host-and-guests"), "2001:db8:1::2/80")


def test_firewall_transit_routing() -> None:
    plan = render(
        GatewaySettings(
            gateway="firewall-vm",
            ipv6="host-and-guests",
            routed_ipv6=("2001:db8:1::100", "2001:db8:2::/64"),
        )
    )
    assert "iface fw0wan" not in plan.interfaces and "iface lan0" not in plan.interfaces
    assert "address 2001:db8:1::2/128" in plan.interfaces
    assert "via fe80::2 dev fw0wan" in plan.files[TRANSIT_HOOK]
    assert "route replace 2001:db8:1::100/128" in plan.files[TRANSIT_HOOK]
    assert "route replace 2001:db8:2::/64" in plan.files[TRANSIT_HOOK]
    assert "/etc/radvd.conf" not in plan.files
    assert any("192.168.199.2 (DHCP)" in row for row in plan.routing)
    rules = plan.files[NFT_CONFIG]
    assert "ip daddr 192.0.2.2 tcp dport { 22, 8006 } return" in rules
    assert "ip daddr 192.0.2.2 dnat ip to 192.168.199.2" in rules
    assert "ip saddr 192.168.199.2 masquerade" in rules
    assert "udp dport" not in rules
    assert "flush ruleset" not in rules


@pytest.mark.parametrize(
    "routes",
    [
        (),
        ("2001:db8:1::/64",),
        ("fe80::2",),
        ("2001:db8:2::/64", "2001:db8:2::100"),
        ("bad",),
    ],
)
def test_invalid_firewall_routes(routes: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="IPv6"):
        render(
            GatewaySettings(
                gateway="firewall-vm", ipv6="host-and-guests", routed_ipv6=routes
            )
        )


def test_explicit_host_exceptions() -> None:
    settings = GatewaySettings(
        gateway="firewall-vm", host_tcp_ports=(2222,), host_ping=False
    )
    rules = render(settings).files[NFT_CONFIG]
    assert "tcp dport { 2222 } return" in rules
    assert "echo-request" not in rules
    assert "destination-unreachable" in rules


def test_failure_guard_matches_firewall_host_exceptions() -> None:
    flat = render(GatewaySettings()).files[NFT_GUARD]
    assert "chain input" not in flat and "policy drop" in flat
    firewall = render(
        GatewaySettings(gateway="firewall-vm", host_tcp_ports=(2200,), host_ping=False)
    ).files[NFT_GUARD]
    dest = 'iifname "hetzwan0" ip daddr 192.0.2.2'
    assert f"{dest} ct state established,related accept" in firewall
    assert f"{dest} tcp dport {{ 2200 }} accept" in firewall
    assert (
        f"{dest} icmp type {{ destination-unreachable, time-exceeded, parameter-problem }} accept"
        in firewall
    )
    assert f"{dest} drop" in firewall
    assert "echo-request" not in firewall
