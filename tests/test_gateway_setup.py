# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Check the SDN bootstrap and repeatable application of filtering before routing."""

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from pve_install_hetzner import first_boot, gateway_setup


def test_rule_order_and_boot_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    run, write = Mock(), Mock()
    monkeypatch.setattr(first_boot, "write_file", write)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    services = gateway_setup.gateway_services()
    policy = services[f"/etc/systemd/system/{gateway_setup.POLICY}"]
    assert policy.index("/usr/sbin/nft -f") < policy.index("/usr/sbin/sysctl -p")
    assert "Before=network-pre.target networking.service" in policy
    assert "WantedBy=networking.service" in policy
    assert policy.index("forwarding-guard.nft") < policy.index("gateway.nft")
    files = {
        "/etc/pve-install-hetzner/gateway.nft": "# policy\n",
        "/etc/sysctl.d/90-pve-guest-routing.conf": "net.ipv4.ip_forward=1\n",
    }
    first_boot.configure(files, zfs=False)
    write.assert_any_call(
        Path("/etc/pve-install-hetzner/forwarding.conf"),
        files["/etc/sysctl.d/90-pve-guest-routing.conf"],
    )
    commands = [call.args[0] for call in run.call_args_list]
    assert [command[0] for command in commands if command[0] in ("nft", "sysctl")] == [
        "nft",
        "nft",
        "sysctl",
    ]
    assert ["systemctl", "start", "--no-block", gateway_setup.SETUP] in commands


def test_sdn_retries_check_existing_objects(monkeypatch: pytest.MonkeyPatch) -> None:
    response = [{"subnet": "zone0-192.168.200.0-30"}]
    expected = {
        "type": "subnet",
        "gateway": "192.168.200.1",
        "dhcp-range": "start-address=192.168.200.2,end-address=192.168.200.2",
    }
    current = {
        **expected,
        "dhcp-range": [
            {"start-address": "192.168.200.2", "end-address": "192.168.200.2"}
        ],
    }
    api = Mock(side_effect=[json.dumps(response), json.dumps(current)])
    monkeypatch.setattr(gateway_setup, "pvesh", api)
    path = "/cluster/sdn/vnets/fw0wan/subnets"
    gateway_setup.ensure_object(
        path,
        "subnet",
        "192.168.200.0/30",
        expected,
        [],
        existing_id=response[0]["subnet"],
    )
    assert all(call.args[0] == "get" for call in api.call_args_list)
    api.side_effect = [json.dumps(response), json.dumps({**current, "snat": 1})]
    with pytest.raises(RuntimeError, match="SDN SNAT"):
        gateway_setup.ensure_object(
            path,
            "subnet",
            "192.168.200.0/30",
            expected,
            [],
            existing_id=response[0]["subnet"],
        )
    api.side_effect = [
        json.dumps(response),
        json.dumps({**current, "gateway": "192.168.200.2"}),
    ]
    with pytest.raises(RuntimeError, match="different gateway"):
        gateway_setup.ensure_object(
            path,
            "subnet",
            "192.168.200.0/30",
            expected,
            [],
            existing_id=response[0]["subnet"],
        )


def test_firewall_has_no_workload_subnet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    requests = gateway_setup.sdn_files(
        "zone0", "fw0wan", "lan0", "192.168.200.0/30", "198.51.100.2"
    )
    monkeypatch.setattr(gateway_setup, "STATE", tmp_path)
    real_path = Path

    def fake_path(first: str, *rest: str) -> Path:
        path = tmp_path / real_path(first, *rest).relative_to("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        if rest and rest[-1] == "bridge":
            path.mkdir(exist_ok=True)
        return path

    monkeypatch.setattr(gateway_setup, "Path", fake_path)
    api = Mock(
        side_effect=lambda action, path, *args: (
            '"token"' if path.endswith("/lock") else ("[]" if action == "get" else "")
        )
    )
    monkeypatch.setattr(gateway_setup, "pvesh", api)
    monkeypatch.setattr(
        subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0))
    )
    gateway_setup.provision_sdn(**json.loads(next(iter(requests.values()))))
    changes = [
        call.args
        for call in api.call_args_list
        if call.args[0] == "create" and not call.args[1].endswith("lock")
    ]
    assert len(changes) == 4
    subnets = [args for args in changes if args[1].endswith("/subnets")]
    assert len(subnets) == 1
    assert subnets[0][1] == "/cluster/sdn/vnets/fw0wan/subnets"
    assert "start-address=192.168.200.2,end-address=192.168.200.2" in subnets[0]
    assert "198.51.100.2" in subnets[0]
    assert all("--lock-token" in args for args in changes)
    assert ("set", "/cluster/sdn", "--lock-token", "token", "--release-lock", "1") in [
        call.args for call in api.call_args_list
    ]
    assert not (tmp_path / "sdn-token").exists()


def test_flat_setup_selects_only_firewall_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gateway_setup, "STATE", tmp_path)
    monkeypatch.setattr(gateway_setup, "CONFIG", tmp_path)
    monkeypatch.setattr(
        Path, "is_file", lambda self: self.name == "proxmox-firewall.service"
    )
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/sbin/nft")
    api, run = Mock(), Mock()
    monkeypatch.setattr(gateway_setup, "pvesh", api)
    monkeypatch.setattr(subprocess, "run", run)
    gateway_setup.setup()
    api.assert_called_once_with(
        "set", "/nodes/localhost/firewall/options", "--nftables", "1"
    )
    run.assert_called_once_with(
        ["systemctl", "start", gateway_setup.POLICY], check=True
    )
    assert (tmp_path / "gateway-ready").exists()
