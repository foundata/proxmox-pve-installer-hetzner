# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Validate the numeric client networks accepted by the native web proxy."""

import ipaddress


def validate_web_sources(values: list[str]) -> list[str]:
    """Normalize IPv4/IPv6 addresses and strict CIDRs, retaining their input order."""
    sources: list[str] = []
    for value in values:
        try:
            # Net::IP expects numeric IPv6 without zone IDs, or CIDR prefix lengths.
            _, slash, prefix = value.partition("/")
            if "%" in value or (
                slash and not (prefix.isascii() and prefix.isdecimal())
            ):
                raise ValueError
            net = ipaddress.ip_network(value, strict=True)
        except ValueError as exc:
            raise ValueError(
                f"invalid web source {value!r}: use a numeric IPv4/IPv6 address "
                "or a CIDR with its network address"
            ) from exc
        source = str(net.network_address) if net.num_addresses == 1 else str(net)
        if source not in sources:
            sources.append(source)
    return sources


def web_mode_sources(web_access: str, values: list[str]) -> list[str]:
    """Require source networks exactly when using allowlisted web access."""
    if web_access not in ("public", "ssh-tunnel", "allowlist"):
        raise ValueError(f"unknown web access mode: {web_access}")
    if web_access == "allowlist" and not values:
        raise ValueError(
            "allowlist web access requires at least one web-allow-from address or network"
        )
    if web_access != "allowlist" and values:
        raise ValueError("web-allow-from requires allowlist web access")
    return validate_web_sources(values)


def native_web_allow_from(sources: list[str]) -> str:
    """Encode reviewed sources for pveproxy's IPv4-mapped peer normalization."""
    mapped = ipaddress.IPv6Network("::ffff:0:0/96")
    allowed = ["127.0.0.1", "::1"]
    for source in sources:
        net = ipaddress.ip_network(source)
        if isinstance(net, ipaddress.IPv6Network) and net.overlaps(mapped):
            if net.subnet_of(mapped):
                # The proxy sees IPv4-mapped peers as IPv4, including single hosts.
                ipv4 = ipaddress.IPv4Network(
                    (int(net.network_address) & 0xFFFFFFFF, net.prefixlen - 96)
                )
                allowed.append(
                    str(ipv4.network_address) if ipv4.prefixlen == 32 else str(ipv4)
                )
            else:
                # Proxmox also tries to convert *supernets* of the mapped range.
                # Net::IP accepts inclusive ranges. These preserve native IPv6 access
                # without matching IPv4 peers or passing an ambiguous prefix upstream.
                if net.network_address < mapped.network_address:
                    allowed.append(
                        f"{net.network_address}-{mapped.network_address - 1}"
                    )
                if net.broadcast_address > mapped.broadcast_address:
                    allowed.append(
                        f"{mapped.broadcast_address + 1}-{net.broadcast_address}"
                    )
        else:
            allowed.append(source)
    return ",".join(dict.fromkeys(allowed))
