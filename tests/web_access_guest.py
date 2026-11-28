# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Probe an installed guest's web service from separate IPv4 and IPv6 clients."""

import http.client
import json
import ssl
import subprocess
import sys
from pathlib import Path

KEY = Path("/run/pve-matrix-client-key")
SERVER4 = "192.0.2.1"
SERVER6 = "2001:db8:1::1"


def run(*command: str) -> None:
    subprocess.run(command, check=True, timeout=15)


def probe(host: str, port: int, permitted: bool) -> None:
    """Require a Proxmox response or a refused connection before TLS completes."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    for path in ("/", "/api2/json/access/domains"):
        conn = http.client.HTTPSConnection(host, port, timeout=4, context=context)
        try:
            try:
                conn.connect()
            except (ConnectionRefusedError, ConnectionResetError, ssl.SSLEOFError):
                if permitted:
                    raise
                continue
            if not permitted:
                raise ValueError(
                    f"TLS accepted a denied client for {host}:{port}{path}"
                )
            conn.request("GET", path)
            response = conn.getresponse()
            body = response.read()
            if response.status != 200:
                raise ValueError(f"{host}:{port}{path} returned HTTP {response.status}")
            if path == "/":
                if b"Proxmox" not in body:
                    raise ValueError("missing Proxmox login page")
            elif not any(item["realm"] == "pam" for item in json.loads(body)["data"]):
                raise ValueError("PAM realm missing from Proxmox API response")
        finally:
            conn.close()


def check_web_clients(mode: str, bridge: str) -> None:
    run("ip", "addr", "add", SERVER4 + "/24", "dev", bridge)
    run("ip", "-6", "addr", "add", SERVER6 + "/64", "dev", bridge, "nodad")
    run("ip", "-6", "addr", "add", "fd00:1::1/64", "dev", bridge, "nodad")
    for name, ipv4, ipv6 in (
        ("allowed", "192.0.2.11", "2001:db8:1::11"),
        ("denied", "192.0.2.21", "fd00:1::21"),
    ):
        run("ip", "netns", "add", name)
        veth = f"web-{name}"
        run(
            "ip",
            "link",
            "add",
            veth,
            "type",
            "veth",
            "peer",
            "name",
            "client",
            "netns",
            name,
        )
        run("ip", "link", "set", veth, "master", bridge)
        run("ip", "link", "set", veth, "up")
        run("ip", "-n", name, "link", "set", "lo", "up")
        run("ip", "-n", name, "link", "set", "client", "up")
        run("ip", "-n", name, "addr", "add", ipv4 + "/24", "dev", "client")
        run(
            "ip",
            "-n",
            name,
            "-6",
            "addr",
            "add",
            ipv6 + "/64",
            "dev",
            "client",
            "nodad",
        )
        if name == "denied":
            # Use the same target for both clients. This client is outside ::/1.
            run(
                "ip",
                "-n",
                name,
                "-6",
                "route",
                "add",
                SERVER6 + "/128",
                "via",
                "fd00:1::1",
            )
        allowed = mode == "public" or (mode == "allowlist" and name == "allowed")
        for host in (SERVER4, SERVER6):
            run(
                "ip",
                "netns",
                "exec",
                name,
                "python3",
                __file__,
                host,
                "8006",
                str(allowed),
            )
        print(
            f"{name} ({ipv4}, {ipv6}): direct HTTPS UI/API "
            + ("passed" if allowed else "refused before TLS"),
            flush=True,
        )

    # Establish an actual SSH connection from the client's namespace. The generated
    # matrix identity authenticates to this disposable guest only.
    client = ["ip", "netns", "exec", "denied"]
    ssh = [
        "ssh",
        "-F",
        "/dev/null",
        "-oBatchMode=yes",
        "-oIdentitiesOnly=yes",
        "-oStrictHostKeyChecking=accept-new",
        "-oUserKnownHostsFile=/run/web-matrix-known",
        "-oConnectTimeout=5",
        "-oExitOnForwardFailure=yes",
        "-i",
        str(KEY),
        "-S",
        "/run/web-matrix-control",
    ]
    run(
        *client, *ssh, "-fNM", "-L", "127.0.0.1:18006:127.0.0.1:8006", f"root@{SERVER4}"
    )
    try:
        run(*client, "python3", __file__, "127.0.0.1", "18006", "True")
        print("Outside client: SSH tunnel HTTPS UI/API passed", flush=True)
    finally:
        run(*client, *ssh, "-O", "exit", f"root@{SERVER4}")


if __name__ == "__main__":
    if len(sys.argv) == 3:
        try:
            check_web_clients(sys.argv[1], sys.argv[2])
        finally:
            KEY.unlink(missing_ok=True)
    else:
        probe(sys.argv[1], int(sys.argv[2]), sys.argv[3] == "True")
