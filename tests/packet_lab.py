# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Isolated Linux clients for exercising the installer's generated firewall rules."""

import ipaddress
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import Self

from pve_install_hetzner.gateway import CONFIG_DIR, GatewaySettings, nft_config

HTTPS_SERVER = """
import http.server, ipaddress, socket, ssl, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        body = self.client_address[0].encode()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
address, port, cert, key = sys.argv[1:]
class Server(http.server.HTTPServer):
    address_family = socket.AF_INET6 if ipaddress.ip_address(address).version == 6 else socket.AF_INET
server = Server((address, int(port)), Handler)
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.load_cert_chain(cert, key)
server.socket = tls.wrap_socket(server.socket, server_side=True)
print("ready", flush=True)
server.serve_forever()
"""


def invoke(ns: str, *cmd: str) -> list[str]:
    return ["ip", "netns", "exec", ns, *cmd] if ns else list(cmd)


class PacketLab:
    """A network namespace containing a router and disposable test endpoints."""

    def __init__(self, outer_namespaces: list[str]) -> None:
        self.outer_namespaces = outer_namespaces
        self.directory = TemporaryDirectory(prefix="pve-gateway-")
        self.root = Path(self.directory.name)
        self.processes: list[subprocess.Popen[str]] = []

    def __enter__(self) -> Self:
        # Refuse to touch an existing network or mount namespace, even as real root.
        for namespace, outer in zip(("net", "mnt"), self.outer_namespaces, strict=True):
            if os.readlink(f"/proc/self/ns/{namespace}") == outer:
                raise RuntimeError(
                    f"the packet lab requires a private {namespace} namespace"
                )
        if [row["ifname"] for row in json.loads(self.run("", "ip", "-j", "link"))] != [
            "lo"
        ]:
            raise RuntimeError("the packet lab requires an empty network namespace")
        self.run("", "mount", "-t", "tmpfs", "tmpfs", "/run")
        self.run("", "ip", "link", "set", "lo", "up")
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-noenc",
                "-subj",
                "/CN=gateway.test",
                "-days",
                "1",
                "-keyout",
                str(self.root / "key.pem"),
                "-out",
                str(self.root / "cert.pem"),
            ],
            check=True,
            capture_output=True,
            timeout=15,
        )
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        for process in self.processes:
            process.terminate()
            process.communicate(timeout=5)
        self.directory.cleanup()

    def run(self, ns: str, *cmd: str) -> str:
        return subprocess.check_output(invoke(ns, *cmd), text=True, timeout=15).strip()

    def namespace(self, name: str) -> None:
        self.run("", "ip", "netns", "add", name)
        self.run(name, "ip", "link", "set", "lo", "up")

    def link(self, left_ns: str, left_if: str, right_ns: str, right_if: str) -> None:
        # Put the veth peers in separate namespaces before assigning their final names.
        self.run(
            "", "ip", "link", "add", "end-l", "type", "veth", "peer", "name", "end-r"
        )
        for temporary, ns, name in (
            ("end-l", left_ns, left_if),
            ("end-r", right_ns, right_if),
        ):
            if ns:
                self.run("", "ip", "link", "set", temporary, "netns", ns)
            self.run(ns, "ip", "link", "set", temporary, "name", name)
            self.run(ns, "ip", "link", "set", name, "up")

    def http(self, ns: str, address: str, port: int) -> None:
        proc = subprocess.Popen(
            invoke(
                ns,
                sys.executable,
                "-c",
                HTTPS_SERVER,
                address,
                str(port),
                str(self.root / "cert.pem"),
                str(self.root / "key.pem"),
            ),
            text=True,
            stdout=subprocess.PIPE,
        )
        self.processes.append(proc)
        if proc.stdout is None or proc.stdout.readline().strip() != "ready":
            raise RuntimeError(f"HTTPS server failed on {address}:{port}")

    def query(self, ns: str, address: str, port: int, *, succeeds: bool = True) -> str:
        host = f"[{address}]" if ":" in address else address
        response = subprocess.run(
            invoke(
                ns,
                "curl",
                "--silent",
                "--show-error",
                "--fail",
                "--insecure",
                "--noproxy",
                "*",
                "--max-time",
                "4",
                f"https://{host}:{port}/",
            ),
            capture_output=True,
            text=True,
            timeout=8,
        )
        if (response.returncode == 0) != succeeds:
            raise AssertionError(
                f"HTTPS from {ns or 'router'} to {host}:{port}: curl exited {response.returncode}: {response.stderr.strip()}"
            )
        return response.stdout.strip()

    def policy(
        self,
        settings: GatewaySettings,
        public: str,
        subnet: str,
        uplink: str,
        internal: str,
        prefixes: list[str],
        publish4: str = "",
        publish6: str = "",
    ) -> None:
        rules = nft_config(
            settings,
            ipaddress.IPv4Address(public),
            ipaddress.IPv4Network(subnet),
            uplink,
            internal,
            [ipaddress.IPv6Network(p) for p in prefixes],
        )
        path = self.root / "gateway.nft"
        path.write_text(rules.replace(CONFIG_DIR, str(self.root)))
        (self.root / "publish-ipv4.nft").write_text(publish4 + "\n")
        (self.root / "publish-ipv6.nft").write_text(publish6 + "\n")
        self.run("", "nft", "--check", "--file", str(path))
        self.run("", "nft", "--file", str(path))
