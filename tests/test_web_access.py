# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Check native web ACL settings and normalization of client source networks."""

import argparse
import ipaddress
import subprocess

import pytest

from pve_install_hetzner import cli
from pve_install_hetzner.web_access import (
    native_web_allow_from,
    validate_web_sources,
    web_mode_sources,
)


def test_numeric_sources_keep_input_order() -> None:
    assert validate_web_sources(
        [
            "198.51.100.7",
            "2001:0DB8::10/128",
            "198.51.100.7/32",
            "2001:db8::/64",
            "0.0.0.0/0",
            "::/0",
            "2001:db8::10",
        ]
    ) == ["198.51.100.7", "2001:db8::10", "2001:db8::/64", "0.0.0.0/0", "::/0"]


@pytest.mark.parametrize(
    "source",
    [
        "",
        "all",
        "bad.example",
        "198.51.100.1/24",
        "2001:db8::/129",
        "::1%lo",
        "::1%$(id)",
        "127.0.0.1;id",
        "192.0.2.0/255.255.255.0",
        "1.2.3.4,::1",
        "192.0.2.1:8006",
        "192.0.2.10-192.0.2.20",
    ],
)
def test_reject_invalid_source(source: str) -> None:
    with pytest.raises(ValueError, match="invalid web source"):
        validate_web_sources([source])


@pytest.mark.parametrize(
    ("mode", "sources"),
    [
        ("public", ["192.0.2.0/24"]),
        ("ssh-tunnel", ["192.0.2.1"]),
        ("allowlist", []),
        ("unknown", []),
    ],
)
def test_sources_bound_to_mode(mode: str, sources: list[str]) -> None:
    with pytest.raises(ValueError):
        web_mode_sources(mode, sources)


@pytest.mark.parametrize("mode", ["public", "allowlist", "ssh-tunnel"])
def test_effective_defaults_for_each_proxy(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "resolvers", lambda: "nameserver 192.0.2.53\n")
    sources = ["198.51.100.0/24", "::1", "2001:db8::1"] if mode == "allowlist" else []
    args = argparse.Namespace(
        fqdn="node.example.org",
        repository="enterprise",
        web_access=mode,
        web_allow_from=sources,
    )
    files = cli.target_files(args, "192.0.2.1", "", "")
    defaults = files["/etc/default/pveproxy"]
    dropin = files.get("/etc/systemd/system/pveproxy.service.d/web-access.conf", "")
    assert ("Environment=PVE_WEB_ACCESS=" + mode in dropin) == (mode != "ssh-tunnel")
    for service_mode in (mode, ""):
        result = subprocess.check_output(
            ["sh"],
            input=defaults
            + '\nprintf "%s|%s|%s" "${LISTEN_IP-}" "${POLICY-}" "${ALLOW_FROM-}"\n',
            text=True,
            env={"PVE_WEB_ACCESS": service_mode},
        )
        if service_mode == "allowlist":
            assert result == "|deny|127.0.0.1,::1,198.51.100.0/24,2001:db8::1"
        elif service_mode == "public":
            assert result == "||"
        else:
            assert result == "127.0.0.1||"


@pytest.mark.parametrize(
    ("source", "native"),
    [
        ("::ffff:192.0.2.11", "192.0.2.11"),
        ("::ffff:c000:20b", "192.0.2.11"),
        ("::ffff:192.0.2.0/120", "192.0.2.0/24"),
        ("::ffff:0:0/96", "0.0.0.0/0"),
    ],
)
def test_mapped_sources_match_native_ipv4_peers(source: str, native: str) -> None:
    reviewed = validate_web_sources([source])
    assert reviewed == [
        str(ipaddress.ip_network(source))
        if "/" in source
        else str(ipaddress.ip_address(source))
    ]
    assert native_web_allow_from(reviewed).split(",") == ["127.0.0.1", "::1", native]


@pytest.mark.parametrize("source", ["::/0", "::/1", "::/80", "::fffe:0:0/95"])
def test_wide_ipv6_never_grants_ipv4(source: str) -> None:
    network = ipaddress.IPv6Network(source)
    mapped = ipaddress.IPv6Network("::ffff:0:0/96")
    ranges = native_web_allow_from(validate_web_sources([source])).split(",")[2:]
    reconstructed = [mapped]
    for entry in ranges:
        first, last = map(ipaddress.IPv6Address, entry.split("-"))
        segments = list(ipaddress.summarize_address_range(first, last))
        assert all(not segment.overlaps(mapped) for segment in segments)
        reconstructed.extend(segments)
    assert list(ipaddress.collapse_addresses(reconstructed)) == [network]
