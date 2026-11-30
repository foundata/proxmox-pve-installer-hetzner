# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Check rescue inventory, installed bridge membership and NIC pinning."""

import argparse
import json
import tomllib
from pathlib import Path

import pytest

from pve_install_hetzner import guidance
from pve_install_hetzner import hetzner_network as net
from pve_install_hetzner.answer_files import load_answers

UPLINK = "52:54:00:ab:00:01"
SPARE = "52:54:00:ab:00:02"
OTHER = "52:54:00:ab:00:03"
SUBNET = "192.168.20.0/24"


@pytest.fixture
def rescue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[net.Link], list[net.Route], list[net.Route]]:
    for name in ("enp1s0", "enp2s0", "enp3s0", "enp2s0vf"):
        (tmp_path / name / "device").mkdir(parents=True)
    (tmp_path / "enp2s0vf/device/physfn").symlink_to(tmp_path / "enp2s0/device")
    monkeypatch.setattr(net, "SYS_CLASS_NET", tmp_path)
    uplink: net.Link = {
        "ifname": "enp1s0",
        "link_type": "ether",
        "address": UPLINK,
        "addr_info": [
            {
                "local": "203.0.113.7",
                "prefixlen": 24,
                "family": "inet",
                "scope": "global",
            }
        ],
    }
    links: list[net.Link] = [
        {"ifname": "enp3s0", "link_type": "ether", "address": OTHER, "addr_info": []},
        uplink,
        {"ifname": "enp2s0", "link_type": "ether", "address": SPARE, "addr_info": []},
        {"ifname": "dummy0", "link_type": "ether", "address": UPLINK, "addr_info": []},
        {
            "ifname": "enp2s0vf",
            "link_type": "ether",
            "address": UPLINK,
            "addr_info": [],
        },
    ]
    links[0]["altnames"] = ["lan3"]
    routes4: list[net.Route] = [{"dev": "enp1s0", "gateway": "203.0.113.1"}]
    routes6: list[net.Route] = []

    def ip_output(*args: str) -> bytes:
        records = {
            ("address", "show"): links,
            ("-4", "route", "show", "default"): routes4,
            ("-6", "route", "show", "default"): routes6,
        }
        return json.dumps(records[args]).encode()

    monkeypatch.setattr(net, "ip_output", ip_output)
    return links, routes4, routes6


def test_default_network(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
) -> None:
    plan = net.network_config(SUBNET, None)
    assert plan.uplink == net.NetworkPort("enp1s0", UPLINK, "nic0")
    assert plan.other_ports == (
        net.NetworkPort("enp2s0", SPARE, None),
        net.NetworkPort("enp3s0", OTHER, None),
    )
    assert "bridge-ports nic0\n" in plan.interfaces
    assert "iface nic0 inet manual\n" in plan.interfaces
    assert "bridge-ports none\n" in plan.interfaces
    assert plan.mac == UPLINK
    assert plan.address == "203.0.113.7"
    assert "via 203.0.113.1 dev wanbr01" in plan.interfaces
    assert "iface vmbr0 inet static\n    address 192.168.20.1/24" in plan.interfaces
    assert "192.168.20.1/24" in plan.interfaces
    assert all(mac in plan.preview() for mac in (UPLINK, SPARE, OTHER))
    assert "dummy0" not in plan.preview()
    config = tomllib.loads(plan.answer_section())["network"]
    assert config == {
        "source": "from-dhcp",
        "interface-name-pinning": {"enabled": True, "mapping": {UPLINK: "nic0"}},
    }
    assert SPARE not in " ".join(plan.qemu_args())


def test_multiple_pins(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
) -> None:
    plan = net.network_config(SUBNET, None, "wan0", [f"{SPARE.upper()}=nas0"])
    assert "bridge-ports wan0\n" in plan.interfaces
    assert "nas0" not in plan.interfaces
    assert plan.other_ports[0] == net.NetworkPort("enp2s0", SPARE, "nas0")
    assert tomllib.loads(plan.answer_section())["network"]["interface-name-pinning"][
        "mapping"
    ] == {UPLINK: "wan0", SPARE: "nas0"}
    assert plan.qemu_args() == [
        "-netdev",
        "user,id=wan,restrict=on",
        "-device",
        f"virtio-net-pci,netdev=wan,mac={UPLINK}",
        "-netdev",
        "hubport,id=spare1,hubid=1",
        "-device",
        f"virtio-net-pci,netdev=spare1,mac={SPARE}",
    ]
    both = net.network_config(SUBNET, None, "wan0", [f"{OTHER}=nas1", f"{SPARE}=nas0"])
    assert len({arg for arg in both.qemu_args() if arg.startswith("hubport,")}) == 2


@pytest.mark.parametrize(
    ("uplink", "pins", "error"),
    [
        ("a", [], "invalid installed interface name"),
        ("a" * 16, [], "invalid installed interface name"),
        ("0nic", [], "invalid installed interface name"),
        ("ümlaut", [], "invalid installed interface name"),
        ("bad-name", [], "invalid installed interface name"),
        ("lo", [], "reserved installed interface name"),
        ("all", [], "reserved installed interface name"),
        ("default", [], "reserved installed interface name"),
        ("eth0", [], "race with kernel interface enumeration"),
        ("lan3", [], "belongs to another interface"),
        ("vmbr2", [], "reserved installed interface name"),
        ("bond0", [], "reserved installed interface name"),
        ("vlan42", [], "reserved installed interface name"),
        ("enp2s0", [], "belongs to another interface"),
        ("dummy0", [], "belongs to another interface"),
        ("nic0", [f"{SPARE}=enp3s0"], "belongs to another interface"),
        ("nic0", [f"{UPLINK}=custom0"], "duplicate pin for MAC"),
        ("nic0", [f"{SPARE}=nic0"], "duplicate installed interface name"),
        ("nic0", [f"{SPARE}=data0", f"{SPARE.upper()}=data1"], "duplicate pin for MAC"),
        (
            "nic0",
            [f"{SPARE}=data0", f"{OTHER}=data0"],
            "duplicate installed interface name",
        ),
        ("nic0", ["01:01:01:01:01:01=wan0"], "invalid unicast Ethernet MAC"),
        ("nic0", ["00:00:00:00:00:00=wan0"], "invalid unicast Ethernet MAC"),
        ("nic0", ["52:54:00:ab:00:99=wan0"], "no physical rescue interface"),
        ("nic0", [f"{SPARE}=foo\nbar"], "invalid installed interface name"),
        ("nic0", ["data0"], "expected MAC=NAME"),
    ],
)
def test_invalid_pin(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
    uplink: str,
    pins: list[str],
    error: str,
) -> None:
    with pytest.raises(ValueError, match=error):
        net.network_config(SUBNET, None, uplink, pins)


def test_plan_recheck(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
) -> None:
    links, routes, _ = rescue
    pins = [f"{SPARE}=storage0"]
    original = net.network_config(SUBNET, None, "enp1s0", pins)
    links.reverse()
    assert original == net.network_config(SUBNET, None, "enp1s0", pins)
    routes[0]["gateway"] = "203.0.113.2"
    assert original != net.network_config(SUBNET, None, "enp1s0", pins)
    links[:] = [link for link in links if link["ifname"] != "enp2s0"]
    with pytest.raises(ValueError, match="no physical rescue interface"):
        net.network_config(SUBNET, None, "enp1s0", pins)


def test_ambiguous_rescue_network(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
) -> None:
    links, routes, _ = rescue
    routes.append(routes[0])
    with pytest.raises(ValueError, match="one -4 default route"):
        net.network_config(SUBNET, None)
    routes.pop()
    routes[0]["dev"] = "dummy0"
    with pytest.raises(ValueError, match="physical Ethernet"):
        net.network_config(SUBNET, None)
    routes[0]["dev"] = "enp1s0"
    links[0]["address"] = UPLINK
    with pytest.raises(ValueError, match="ambiguous physical MAC"):
        net.network_config(SUBNET, None)
    links[0]["address"] = OTHER
    links[1]["addr_info"].append(links[1]["addr_info"][0])
    with pytest.raises(ValueError, match="one global IPv4"):
        net.network_config(SUBNET, None)


def test_permanent_mac_and_ipv6(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
) -> None:
    links, _, routes6 = rescue
    changed = "52:54:00:ab:00:ff"
    links[1]["address"] = changed
    links[1]["permaddr"] = UPLINK
    links[1]["addr_info"].append(
        {"local": "2001:db8::2", "prefixlen": 64, "family": "inet6", "scope": "global"}
    )
    routes6.append({"dev": "enp1s0", "gateway": "fe80::1"})
    plan = net.network_config(
        SUBNET, "2001:db8:0:0:1000::/80", uplink_bridge="pub42", guest_bridge="lan2"
    )
    assert plan.mac == UPLINK
    assert f"hwaddress {changed}" in plan.interfaces
    assert "gateway fe80::1" in plan.interfaces
    assert "net.ipv6.conf.all.forwarding=1" in plan.sysctl
    assert "iface pub42 inet6 static\n    address 2001:db8::2/64" in plan.interfaces
    assert (
        "iface lan2 inet6 static\n    address 2001:db8::1000:0:0:1/80"
        in plan.interfaces
    )
    assert "dev pub42" in plan.interfaces
    assert "-o pub42 -j MASQUERADE" in plan.interfaces
    assert "pub42" in plan.preview() and "vmbr" not in plan.interfaces
    assert any("lan2" in row and "NAT via pub42" in row for row in plan.routing)


@pytest.mark.parametrize(
    ("public", "private", "error"),
    [
        ("wanbr01", "wanbr01", "distinct names"),
        ("nic0", "lan2", "pinned NIC"),
        ("wanbr01", "storage0", "pinned NIC"),
        ("wanbr01", "enp3s0", "rescue interface"),
        ("lan3", "lan2", "rescue interface"),
        ("123", "lan2", "invalid bridge name"),
        ("_wan", "lan2", "invalid bridge name"),
        ("wan_hetz001", "lan2", "invalid bridge name"),
        ("public;id", "lan2", "invalid bridge name"),
        ("wanbr01", "guestbridge", "invalid bridge name"),
        ("lo", "lan2", "reserved bridge name"),
        ("wanbr01", "fwbr100", "reserved bridge name"),
    ],
)
def test_invalid_bridges(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
    public: str,
    private: str,
    error: str,
) -> None:
    with pytest.raises(ValueError, match=error):
        net.network_config(
            SUBNET,
            None,
            "nic0",
            [f"{SPARE}=storage0"],
            uplink_bridge=public,
            guest_bridge=private,
        )


def test_rescue_preferred_route_and_address(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
) -> None:
    links, routes, _ = rescue
    next(link for link in links if link["ifname"] == "enp1s0")["addr_info"].append(
        {"local": "203.0.113.22", "family": "inet", "scope": "global", "prefixlen": 24}
    )
    routes[0]["prefsrc"] = "203.0.113.22"
    routes.append({"dev": "enp2s0", "gateway": "203.0.113.55", "metric": 99})
    assert net.network_config(SUBNET, None).address == "203.0.113.22"
    del routes[0]["prefsrc"]
    with pytest.raises(ValueError, match="one global IPv4"):
        net.network_config(SUBNET, None)


def test_guide_repairs_network_with_rescue_inventory(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, routes, _ = rescue
    routes[0]["gateway"] = "10.0.0.1"
    args = argparse.Namespace(action="plan", answer_file=None)
    load_answers(args)
    args.gateway = "pve"
    args.fqdn = "pve.example.org"
    args.ssh_public_key = "fixture"
    args.disk = ["/dev/a", "/dev/b"]
    answers = iter(
        [
            "admin@example.org",
            "guest-subnet",
            "203.0.113.0/24",
            "10.0.0.0/24",
            "pin-nic",
            f"{SPARE}=nic0",
            "",
            "uplink-name",
            "wan0",
            "",
            "guest-subnet",
            "10.10.10.0/24",
            "",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    guidance.complete_options(
        args,
        interactive=True,
        disk_inventory=lambda: [],
        nic_inventory=net.nic_inventory,
        validate_network=lambda: net.network_config(
            args.guest_subnet, args.guest_ipv6, args.uplink_name, args.pin_nic
        ),
    )
    assert next(answers, None) is None
    assert args.email == "admin@example.org"
    assert args.pin_nic == [f"{SPARE}=nic0"]
    assert args.guest_subnet == "10.10.10.0/24"
    output = capsys.readouterr().err
    for diagnostic in (
        "RFC 1918",
        f"enp2s0: {SPARE}",
        "duplicate installed interface name",
        "overlaps the uplink",
    ):
        assert diagnostic in output


def test_guide_can_correct_a_pin_from_the_answer_file(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = argparse.Namespace(action="plan", answer_file=None)
    load_answers(args)
    args.gateway = "pve"
    args.email = "admin@example.org"
    args.ssh_public_key = "fixture"
    args.disk = ["/dev/a", "/dev/b"]
    args.pin_nic = [f"{UPLINK}=wrong0"]
    answers = iter(["pve.example.org", "", "pin-nic", f"{SPARE}=spare0", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    guidance.complete_options(
        args,
        interactive=True,
        disk_inventory=lambda: [],
        nic_inventory=net.nic_inventory,
        validate_network=lambda: net.network_config(
            args.guest_subnet, args.guest_ipv6, args.uplink_name, args.pin_nic
        ),
    )
    assert args.pin_nic == [f"{SPARE}=spare0"]


def test_native_gateway_selection(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
) -> None:
    from pve_install_hetzner.gateway import GatewaySettings

    links, _, routes6 = rescue
    settings = GatewaySettings(gateway="firewall-vm")
    kwargs = {"uplink_bridge": "hetzwan0", "guest_bridge": "lan0"}
    plan = net.network_config(None, None, topology=settings, **kwargs)
    assert plan.ipv6_mode == "off"
    assert "iptables-legacy" not in plan.interfaces
    assert "iface hetzwan0 inet static" in plan.interfaces
    assert "iface lan0 " not in plan.interfaces
    with pytest.raises(ValueError, match="rescue interface"):
        net.network_config(
            None,
            None,
            topology=GatewaySettings(gateway="firewall-vm", wan_vnet="enp2s0"),
            **kwargs,
        )
    with pytest.raises(ValueError, match="/30"):
        net.network_config(
            None,
            None,
            topology=GatewaySettings(
                gateway="firewall-vm", transit_subnet="192.168.200.0/24"
            ),
            **kwargs,
        )
    routes6.extend(
        [
            {"dev": "dummy0", "gateway": "fe80::1"},
            {"dev": "dummy1", "gateway": "fe80::2"},
        ]
    )
    links[1]["addr_info"].append(
        {"local": "2001:db8::1", "prefixlen": 64, "family": "inet6", "scope": "global"}
    )
    assert (
        net.network_config(None, None, topology=settings, **kwargs).ipv6_mode == "off"
    )
    assert (
        net.network_config(
            None,
            None,
            topology=GatewaySettings(gateway="firewall-vm", ipv6="off"),
            **kwargs,
        ).ipv6_mode
        == "off"
    )


@pytest.mark.parametrize(
    ("gateway", "lan", "subnet"),
    [("pve", "vmbr0", "192.168.200.0/24"), ("firewall-vm", "lan0", "192.168.199.0/30")],
)
def test_reviewed_gateway_reloads_identically(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
    gateway: str,
    lan: str,
    subnet: str,
) -> None:
    from pve_install_hetzner import cli
    from pve_install_hetzner.answer_files import save_answers

    answer = tmp_path / "answers.toml"
    answer.write_text(
        f'schema-version = 3\nnetwork.gateway = "{gateway}"\n'
        'host.fqdn = "node.example.org"\nhost.email = "ops@example.org"\n'
        'access.ssh-public-key = "test"\nstorage.disks = ["/dev/a", "/dev/b"]\n'
    )

    def preview(path: Path) -> tuple[argparse.Namespace, net.NetworkPlan]:
        args = cli.argument_parser().parse_args(["plan", "--answer-file", str(path)])
        load_answers(args)
        guidance.complete_options(args, interactive=False, disk_inventory=lambda: [])
        return args, cli.selected_network(args)

    args, network = preview(answer)
    assert network.guest_bridge == lan
    assert network.ipv6_mode == "off"
    monkeypatch.setattr(
        cli, "resolvers", lambda: "nameserver 2001:db8::53\nnameserver 192.0.2.53\n"
    )
    files = cli.planned_files(args, network)
    assert files["/etc/resolv.conf"] == "nameserver 192.0.2.53\n"
    if gateway == "firewall-vm":
        settings = json.loads(files["/etc/pve-install-hetzner/sdn.json"])
        assert settings["transit"] == subnet
        assert settings["dns"] == "192.0.2.53"
    else:
        assert subnet in files["/etc/pve-install-hetzner/gateway.nft"]
    args.ipv6 = network.ipv6_mode
    saved = tmp_path / "reviewed.toml"
    save_answers(args, saved)
    assert preview(saved)[1] == network
    monkeypatch.setattr(cli, "resolvers", lambda: "nameserver 2001:db8::53\n")
    with pytest.raises(ValueError, match="only IPv6 DNS"):
        cli.planned_files(args, network)


def test_login_instructions_follow_reserved_management_ports(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from pve_install_hetzner import cli
    from pve_install_hetzner.gateway import GatewaySettings

    network = net.network_config(
        None,
        None,
        uplink_bridge="hetzwan0",
        guest_bridge="lan0",
        topology=GatewaySettings(gateway="firewall-vm"),
    )
    args = argparse.Namespace(
        gateway="firewall-vm", host_tcp_ports=[22], web_access="public"
    )
    assert cli.management_endpoints(args, network) == (None, network.address)
    args.host_tcp_ports = [8006]
    assert cli.management_endpoints(args, network) == (network.address, None)
    cli.print_login_instructions(args, network)
    output = capsys.readouterr().out
    assert f"Open https://{network.address}:8006/" in output
    assert "root@PVE_MANAGEMENT_ADDRESS" in output
    assert "TCP 22 on the public IPv4 address is forwarded to the firewall VM" in output
    args.web_access = "ssh-tunnel"
    with pytest.raises(ValueError, match="no remote management path"):
        cli.management_endpoints(args, network)
    links, _, routes = rescue
    links[1]["addr_info"].append(
        {"local": "2001:db8::2", "prefixlen": 64, "family": "inet6", "scope": "global"}
    )
    routes.append({"dev": "enp1s0", "gateway": "fe80::1"})
    dual = net.network_config(
        None,
        None,
        uplink_bridge="hetzwan0",
        guest_bridge="lan0",
        topology=GatewaySettings(gateway="firewall-vm"),
    )
    assert cli.management_endpoints(args, dual) == (None, "2001:db8::2")
    cli.print_login_instructions(args, dual)
    output = capsys.readouterr().out
    assert "root@2001:db8::2" in output
    assert "Open https://" not in output


@pytest.mark.parametrize("gateway", [None, "pve", "firewall-vm"])
@pytest.mark.parametrize(
    ("mode", "sources", "ipv6", "web"),
    [
        ("public", [], True, "203.0.113.7"),
        ("ssh-tunnel", [], True, None),
        ("allowlist", ["198.51.100.0/24"], True, "203.0.113.7"),
        ("allowlist", ["2001:db8:1::/64"], True, "[2001:db8::2]"),
        ("allowlist", ["2001:db8:1::/64"], False, None),
        ("allowlist", ["::ffff:198.51.100.7"], True, "203.0.113.7"),
        ("allowlist", ["::ffff:0:0/96"], True, "203.0.113.7"),
        ("allowlist", ["::/0"], True, "[2001:db8::2]"),
        ("allowlist", ["2001:db8:1::/64", "198.51.100.7"], True, "203.0.113.7"),
    ],
)
def test_login_instructions_respect_web_sources(
    rescue: tuple[list[net.Link], list[net.Route], list[net.Route]],
    capsys: pytest.CaptureFixture[str],
    gateway: str | None,
    mode: str,
    sources: list[str],
    ipv6: bool,
    web: str | None,
) -> None:
    from pve_install_hetzner import cli
    from pve_install_hetzner.gateway import GatewaySettings

    links, _, routes = rescue
    if ipv6:
        links[1]["addr_info"].append(
            {
                "local": "2001:db8::2",
                "prefixlen": 64,
                "family": "inet6",
                "scope": "global",
            }
        )
        routes.append({"dev": "enp1s0", "gateway": "fe80::1"})
    network = net.network_config(
        SUBNET,
        None,
        uplink_bridge="hetzwan0",
        guest_bridge="lan0",
        topology=GatewaySettings(gateway=gateway) if gateway else None,
    )
    args = argparse.Namespace(
        gateway=gateway,
        host_tcp_ports=[22, 8006],
        web_access=mode,
        web_allow_from=sources,
    )
    cli.print_login_instructions(args, network)
    output = capsys.readouterr().out
    if web is None:
        assert "Open https://" not in output
    else:
        assert f"Open https://{web}:8006/" in output
    assert (
        "ssh -i ~/.ssh/your-private-key -N -L "
        "127.0.0.1:8006:127.0.0.1:8006 root@203.0.113.7" in output
    )
    assert "browse to https://localhost:8006/" in output
    assert "Sign in as root@pam" in output
