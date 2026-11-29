# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Keep the operator's authorization and hardware recheck ahead of QEMU."""

import argparse
import hashlib
import signal
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, Mock, patch

import pytest

from pve_install_hetzner import cli, media
from pve_install_hetzner.disks import DiskNode, TargetDisk
from pve_install_hetzner.hetzner_network import NetworkPlan, NetworkPort


@dataclass
class Installation:
    args: argparse.Namespace
    disks: list[TargetDisk]
    network: NetworkPlan
    events: Mock
    vm: MagicMock
    log: Path
    release: media.Release

    def run(self, firmware: str = "bios") -> None:
        cli.install(
            self.args,
            self.disks,
            self.network,
            {},
            "test-key",
            "test-hash",
            firmware,
            release=self.release,
        )


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Installation:
    iso = tmp_path / "source.iso"
    iso.write_bytes(b"selected ISO")
    log = tmp_path / "console.log"
    log.write_bytes(b"Installation done, powering off...")
    variables = tmp_path / "ovmf-template"
    variables.write_bytes(b"fresh EFI variables")
    args = argparse.Namespace(
        fqdn="node.example.org",
        email="ops@example.org",
        timezone="UTC",
        layout="zfs-mirror",
        disk=["/dev/disk/by-id/second", "/dev/disk/by-id/first"],
        iso=iso,
        unattended=False,
        guest_subnet="10.0.1.0/24",
        guest_ipv6=None,
        uplink_name="nic0",
        uplink_bridge="wanbr01",
        guest_bridge="vmbr0",
        pin_nic=[],
    )
    disks = [
        (
            Path("/dev/sdb"),
            cast(DiskNode, {"log-sec": 512, "phy-sec": 4096, "diskseq": 10}),
        ),
        (
            Path("/dev/sda"),
            cast(DiskNode, {"log-sec": 512, "phy-sec": 512, "diskseq": 20}),
        ),
    ]
    network = NetworkPlan(
        NetworkPort("eno1", "02:00:00:00:00:01", "nic0"),
        (),
        "wanbr01",
        "vmbr0",
        "192.0.2.1",
        "",
        "",
        (),
    )
    events = Mock()
    vm = MagicMock()
    vm.__enter__.return_value = vm
    vm.wait.return_value = vm.poll.return_value = 0
    events.launch.return_value = vm
    events.prompt.return_value = "ERASE /dev/sdb /dev/sda"
    events.disks.return_value = disks
    events.network.return_value = network

    monkeypatch.setattr("builtins.input", events.prompt)
    monkeypatch.setattr(cli, "target_disks", events.disks)
    monkeypatch.setattr(cli, "network_config", events.network)
    release = media.Release(
        "9.2-1", hashlib.sha256(iso.read_bytes()).hexdigest(), iso.stat().st_size
    )
    monkeypatch.setattr(cli, "ensure_rescue_tools", Mock())
    monkeypatch.setattr(cli, "check_memory", Mock())
    monkeypatch.setattr(cli, "check_workspace", Mock())
    monkeypatch.setattr(cli, "OVMF_VARS", variables)
    monkeypatch.setattr(
        tempfile, "TemporaryDirectory", lambda **_: nullcontext(str(tmp_path))
    )
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", lambda **_: log.open("rb"))
    monkeypatch.setattr(subprocess, "run", Mock())
    monkeypatch.setattr(subprocess, "Popen", events.launch)
    return Installation(args, disks, network, events, vm, log, release)


def test_erase_prompt_retries_until_exact_match(
    installation: Installation, capsys: pytest.CaptureFixture[str]
) -> None:
    phrase = "ERASE /dev/sdb /dev/sda"
    replies = ["", "/dev/sdb /dev/sda", "ERASE /dev/sda /dev/sdb", phrase + " ", phrase]
    installation.events.prompt.side_effect = replies
    installation.run()
    assert [call[0] for call in installation.events.method_calls] == [
        *(["prompt"] * len(replies)),
        "disks",
        "network",
        "launch",
    ]
    output = capsys.readouterr().err
    assert output.count(f"Type exactly:\n{phrase}\n") == len(replies)
    assert "Ctrl+C to cancel" in output


@pytest.mark.parametrize("download", [True, False])
@pytest.mark.parametrize("stop", [KeyboardInterrupt, EOFError])
def test_can_cancel_erase_prompt_after_typo(
    installation: Installation, stop: type[BaseException], download: bool
) -> None:
    installation.events.prompt.side_effect = ["sdads", stop()]
    if download:
        installation.args.iso = None
    with (
        patch.object(cli, "ensure_rescue_tools") as prepare_tools,
        patch.object(subprocess, "run") as prepare_media,
        pytest.raises(stop),
    ):
        installation.run()
    prepare_tools.assert_not_called()
    prepare_media.assert_not_called()
    installation.events.disks.assert_not_called()
    installation.events.launch.assert_not_called()


@pytest.mark.parametrize("unattended", [True, False])
def test_install_downloads_selected_iso_from_mirror(
    installation: Installation, unattended: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = "https://mirror.example.org/pve"
    monkeypatch.setenv(media.ISO_BASE_URL_ENV, base)
    installation.args.unattended = unattended
    installation.args.iso = None
    destination = installation.log.parent / installation.release.filename

    def run(command: list[str | Path], **kwargs: object) -> None:
        if command[0] == "curl":
            if unattended:
                installation.events.prompt.assert_not_called()
            else:
                installation.events.prompt.assert_called_once()
            assert command[-1] == f"{base}/{installation.release.filename}"
            assert command[command.index("-o") + 1] == destination
            assert kwargs["check"] is True
            destination.write_bytes(b"selected ISO")

    with patch.object(subprocess, "run", side_effect=run):
        installation.run()
    installation.events.launch.assert_called_once()


@pytest.mark.parametrize("unavailable", [True, False])
def test_mirror_failure_stops_before_erase(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, unavailable: bool
) -> None:
    base = "https://mirror.example.org/iso"
    monkeypatch.setenv(media.ISO_BASE_URL_ENV, base)
    installation.args.iso = None
    destination = installation.log.parent / installation.release.filename
    destination.write_bytes(b"another official ISO")
    with patch.object(subprocess, "run") as fetch:
        if unavailable:
            fetch.side_effect = subprocess.CalledProcessError(22, "curl")
            with pytest.raises(subprocess.CalledProcessError):
                installation.run()
        else:
            with pytest.raises(ValueError, match="unexpected SHA-256"):
                installation.run()
        fetch.assert_called_once()
        assert fetch.call_args.args[0][-1] == f"{base}/{installation.release.filename}"
    installation.events.prompt.assert_called_once()
    installation.events.disks.assert_not_called()
    installation.events.launch.assert_not_called()


def test_install_with_local_iso_ignores_mirror(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(media.ISO_BASE_URL_ENV, "invalid")
    with patch.object(subprocess, "run") as run:
        installation.run()
    assert all(call.args[0][0] != "curl" for call in run.call_args_list)
    installation.events.launch.assert_called_once()


@pytest.mark.parametrize("changed", ["disk", "network"])
def test_hardware_change_during_media_preparation_stops_install(
    installation: Installation, changed: str
) -> None:
    def prepare(command: list[str | Path], **kwargs: object) -> None:
        if command[0] != "xorriso":
            return
        installation.events.prompt.assert_called_once()
        if changed == "disk":
            (path, node), second = installation.disks
            replaced = node.copy()
            replaced["diskseq"] += 1
            installation.events.disks.return_value = [(path, replaced), second]
        else:
            installation.events.network.return_value = Mock()

    with (
        patch.object(subprocess, "run", side_effect=prepare),
        pytest.raises(ValueError, match="changed after preview"),
    ):
        installation.run()
    installation.events.launch.assert_not_called()


@pytest.mark.parametrize("firmware", ["bios", "uefi"])
def test_confirmation_then_rescan_then_launch_with_reviewed_disks(
    installation: Installation, firmware: str
) -> None:
    installation.run(firmware)
    events = installation.events
    assert [call[0] for call in events.method_calls] == [
        "prompt",
        "disks",
        "network",
        "launch",
    ]
    events.disks.assert_called_once_with(installation.args.disk)
    command = events.launch.call_args.args[0]
    drives = [command[i + 1] for i, flag in enumerate(command) if flag == "-drive"]
    devices = [command[i + 1] for i, flag in enumerate(command) if flag == "-device"]
    assert drives[-2:] == [
        "file=/dev/sdb,format=raw,cache=none,if=none,id=d0",
        "file=/dev/sda,format=raw,cache=none,if=none,id=d1",
    ]
    assert devices[-2:] == [
        "virtio-blk-pci,drive=d0,logical_block_size=512,physical_block_size=4096",
        "virtio-blk-pci,drive=d1,logical_block_size=512,physical_block_size=512",
    ]
    if firmware == "uefi":
        variables = installation.log.parent / "vars.fd"
        assert drives[:-2] == [
            f"if=pflash,format=raw,readonly=on,file={cli.OVMF_CODE}",
            f"if=pflash,format=raw,file={variables}",
        ]
        assert variables.read_bytes() == b"fresh EFI variables"
    else:
        assert len(drives) == 2
    assert command[-2:] == ["-serial", f"file:{installation.log}"]


@pytest.mark.parametrize("failed", [True, False])
def test_guest_outcome_requires_successful_exit_and_serial_marker(
    installation: Installation, failed: bool
) -> None:
    if failed:
        installation.vm.wait.return_value = 1
    else:
        installation.log.write_bytes(b"installation interrupted")
    expected = "QEMU failed" if failed else "success was not confirmed"
    with pytest.raises(ValueError, match=expected) as exc:
        installation.run()
    assert str(installation.log) in str(exc.value)


def test_progress_reports_silence_and_resumes_after_new_serial_output(
    installation: Installation, capsys: pytest.CaptureFixture[str]
) -> None:
    installation.log.write_bytes(b"")
    elapsed = 0.0

    def wait(timeout: float) -> int:
        nonlocal elapsed
        assert timeout == 60
        elapsed += timeout
        if elapsed == 420:
            installation.log.write_bytes(b"Configuring disks\n")
        if elapsed == 780:
            with installation.log.open("ab") as serial:
                serial.write(b"Installation done, powering off...")
            return 0
        raise subprocess.TimeoutExpired("QEMU", timeout)

    installation.vm.wait.side_effect = wait
    with patch.object(cli, "monotonic", lambda: elapsed):
        installation.run()
    output = capsys.readouterr()
    assert not output.out
    assert "Allow at least a few minutes." in output.err
    reports = [line for line in output.err.splitlines() if "Still installing" in line]
    assert len(reports) == 12
    quiet = {300: 5, 360: 6, 720: 5}
    for minute, line in enumerate(reports, 1):
        seconds = minute * 60
        status = f"{seconds} seconds elapsed"
        if seconds in quiet:
            status += f", no serial output for {quiet[seconds]} minutes; installation may be stalled"
        assert line == f"» Still installing… ({status})"
    installation.vm.kill.assert_not_called()


# Keep a reference before the fixture substitutes the QEMU process launcher.
spawn_process = subprocess.Popen


def test_installer_timeout_kills_and_reaps_child(installation: Installation) -> None:
    proc = spawn_process([sys.executable, "-c", "import time; time.sleep(3)"])
    real_wait = proc.wait
    elapsed = 0.0

    def expire_limit(timeout: float | None = None) -> int:
        nonlocal elapsed
        if timeout is not None:
            assert timeout == 60
            elapsed += timeout
            with installation.log.open("ab") as serial:
                serial.write(b"still active\n")
            raise subprocess.TimeoutExpired("simulated QEMU", timeout)
        return real_wait()

    installation.events.launch.return_value = proc
    try:
        with (
            patch.object(cli, "monotonic", lambda: elapsed),
            patch.object(proc, "wait", side_effect=expire_limit),
            pytest.raises(ValueError, match="timed out after 2700 seconds") as exc,
        ):
            installation.run()
        assert str(installation.log) in str(exc.value)
        assert elapsed == 2700
        assert proc.returncode == -signal.SIGKILL
    finally:
        if proc.poll() is None:
            proc.kill()
            real_wait()
