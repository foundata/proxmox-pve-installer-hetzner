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
