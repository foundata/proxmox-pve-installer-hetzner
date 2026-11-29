# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import override
from unittest.mock import Mock, patch

from pve_install_hetzner import cli as installer
from pve_install_hetzner import media
from pve_install_hetzner.pve_boot import (
    BIOS_PARTITION,
    ESP_PARTITION,
    ZFS_PARTITION,
    detect_rescue_firmware,
    pin_root_pool,
    verify_bios_boot,
    verify_disk_boot,
    verify_uefi_fallback,
)


class RescueFirmwareTest(unittest.TestCase):
    def test_sysfs_states(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            efi = Path(directory) / "efi"
            self.assertEqual(
                detect_rescue_firmware(efi), ("bios", "Not observable from legacy BIOS")
            )
            variables = efi / "efivars"
            variables.mkdir(parents=True)
            self.assertEqual(detect_rescue_firmware(efi), ("uefi", "unknown"))
            variable = variables / "SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
            for value, expected in [
                (b"\0", "disabled"),
                (b"\1", "enabled"),
                (b"", "unknown"),
                (b"\2", "unknown"),
                (b"\0\0", "unknown"),
            ]:
                with self.subTest(value=value):
                    variable.write_bytes(b"\x07\0\0\0" + value)
                    self.assertEqual(detect_rescue_firmware(efi), ("uefi", expected))
            with patch.object(Path, "read_bytes", side_effect=PermissionError):
                self.assertEqual(detect_rescue_firmware(efi), ("uefi", "unknown"))


class FirmwareCliTest(unittest.TestCase):
    """Exercise argument parsing, plan output and dispatch without accessing disks."""

    @override
    def setUp(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.answer_path = directory / "answers.toml"
        self.install = Mock()
        self.pin = Mock()
        self.detect = Mock()
        network = Mock(
            address="192.0.2.1",
            interfaces="interfaces",
            sysctl="",
            ipv6_mode=None,
            files={},
        )
        network.preview.return_value = "nic0 on vmbr0"
        network.routing = ("Guest IPv4 via vmbr1",)
        self.build_network = Mock(return_value=network)
        self.enterContext(
            patch.dict(
                vars(installer),
                {
                    "target_disks": lambda _: [
                        (
                            Path("/dev/a"),
                            {
                                "model": "test",
                                "serial": "A",
                                "size": 1,
                                "phy-sec": 512,
                                "log-sec": 512,
                            },
                        ),
                        (
                            Path("/dev/b"),
                            {
                                "model": "test",
                                "serial": "B",
                                "size": 1,
                                "phy-sec": 512,
                                "log-sec": 512,
                            },
                        ),
                    ],
                    "read_public_key": Mock(return_value="ssh-ed25519 KEY"),
                    "network_config": self.build_network,
                    "password_hash": Mock(return_value="hash"),
                    "disk_health": Mock(return_value="unknown"),
                    "check_memory": Mock(),
                    "missing_dependencies": Mock(return_value=[]),
                    "resolvers": Mock(return_value="nameserver 192.0.2.53\n"),
                    "detect_rescue_firmware": self.detect,
                    "_run_installer": self.install,
                    "verify_installation": self.pin,
                    "open": lambda path, *_, **_kwargs: (
                        directory / Path(path).name
                    ).open("a"),
                },
            )
        )
        self.enterContext(patch("os.geteuid", return_value=0))
        self.enterContext(patch("platform.machine", return_value="x86_64"))
        self.enterContext(
            patch(
                "platform.freedesktop_os_release",
                return_value={"VERSION_CODENAME": "trixie"},
            )
        )
        self.enterContext(patch.object(Path, "is_char_device", return_value=True))
        self.enterContext(patch.object(Path, "is_dir", return_value=True))
        self.addCleanup(os.umask, os.umask(0o077))

    def cli(
        self,
        action: str,
        *answers: str,
        save_to: Path | None = None,
        unattended: bool = True,
        schema_version: int = 1,
    ) -> str:
        lines = [
            f"schema-version = {schema_version}",
            'host.fqdn = "pve.example.net"',
            'host.email = "ops@example.net"',
            'storage.disks = ["/dev/a", "/dev/b"]',
            'access.ssh-public-key = "key"',
            *answers,
        ]
        argv = ["pve-install-hetzner", action, "--answer-file", str(self.answer_path)]
        if action == "install" and unattended:
            argv.append("--unattended")
            if not any(line.startswith("access.root-password-") for line in answers):
                lines.append('access.root-password-file = "-"')
        if save_to:
            argv.extend(["--save-answer-file", str(save_to)])
        self.answer_path.write_text("\n".join(lines), encoding="utf-8")
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()) as out:
            installer.main()
        return out.getvalue()

    def test_review_and_save_complete_answer_file(self) -> None:
        self.detect.return_value = ("bios", "unknown")
        output = self.answer_path.with_name("reviewed.toml")
        answers = ["settings", "timezone", "Europe/Berlin", "", "finish"]
        with (
            chdir(output.parent),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch("builtins.input", side_effect=answers),
            patch.object(installer, "password_hash", side_effect=AssertionError),
        ):
            result = self.cli(
                "plan",
                'host.timezone = "UTC"',
                'access.root-password-hash-file = "missing.hash"',
                save_to=Path(output.name),
            )
        self.assertIn(f"Saved the reviewed answers to {output}", result.splitlines())
        with output.open("rb") as saved:
            data = tomllib.load(saved)
        self.assertEqual(data["schema-version"], 2)
        self.assertEqual(data["network"]["uplink-bridge"], "vmbr0")
        self.assertEqual(data["network"]["guest-bridge"], "vmbr1")
        self.assertEqual(data["host"]["timezone"], "Europe/Berlin")
        self.assertEqual(data["storage"]["disks"], ["/dev/a", "/dev/b"])
        self.assertEqual(
            data["access"]["root-password-hash-file"],
            str(self.answer_path.parent / "missing.hash"),
        )
        self.assertIn('host.timezone = "UTC"', self.answer_path.read_text())
        self.install.assert_not_called()

    def test_schema_two_partial_network_reaches_preview_and_saved_answers(self) -> None:
        self.detect.return_value = ("bios", "unknown")
        output = self.answer_path.with_name("reviewed.toml")
        self.cli(
            "plan",
            'network.guest-bridge = "lan_42"',
            schema_version=2,
            save_to=output,
        )
        self.build_network.assert_called_once_with(
            "192.168.20.0/24",
            None,
            "nic0",
            [],
            uplink_bridge="wanbr01",
            guest_bridge="lan_42",
            topology=None,
        )
        with output.open("rb") as saved:
            network = tomllib.load(saved)["network"]
        self.assertEqual(
            (network["uplink-bridge"], network["guest-bridge"]), ("wanbr01", "lan_42")
        )

    def test_rescue_and_target_matrix(self) -> None:
        labels = {"bios": "Legacy BIOS", "uefi": "UEFI"}
        for rescue, rescue_label in labels.items():
            self.detect.return_value = (
                rescue,
                "disabled" if rescue == "uefi" else "Not observable from legacy BIOS",
            )
            for requested in (None, "auto", "bios", "uefi"):
                with self.subTest(rescue=rescue, requested=requested):
                    automatic = requested in (None, "auto")
                    expected = rescue if requested in (None, "auto") else requested
                    reason = "automatic" if automatic else "explicit override"
                    options = (
                        [f'installation.target-firmware = "{requested}"']
                        if requested
                        else []
                    )
                    plan = self.cli("plan", *options)
                    self.assertIn(f"Rescue boot mode       {rescue_label}", plan)
                    self.assertIn(
                        f"Disk boot mode         {labels[expected]} ({reason})", plan
                    )
                    self.install.assert_not_called()
                    result = self.cli("install", *options)
                    self.assertTrue(
                        result.startswith(plan.split("Install verifies")[0])
                    )
                    self.assertEqual(self.install.call_args.args[-1], expected)
                    self.pin.assert_called_once_with(
                        "zfs-mirror", [Path("/dev/a"), Path("/dev/b")], expected
                    )
                    self.install.reset_mock()
                    self.pin.reset_mock()

    def test_web_access_matches_first_boot_and_login_instructions(self) -> None:
        self.detect.return_value = ("bios", "Not observable from legacy BIOS")
        for options, mode in [
            ([], "public"),
            (['access.web = "public"'], "public"),
            (
                ['access.web = "allowlist"', 'access.web-allow-from = ["192.0.2.10"]'],
                "allowlist",
            ),
            (['access.web = "ssh-tunnel"'], "ssh-tunnel"),
        ]:
            with self.subTest(options=options):
                plan = self.cli("plan", *options)
                self.assertIn("Web interface access", plan)
                result = self.cli("install", *options)
                self.assertIn("\n\nInstaller finished. Reboot the server.\n", result)
                self.assertNotIn("Select an installation disk", result)
                self.assertIn("\n\nSign in as root@pam", result)
                files = self.install.call_args.args[3]
                config = files["/etc/default/pveproxy"]
                self.assertIn("LISTEN_IP=127.0.0.1", config)
                override = "/etc/systemd/system/pveproxy.service.d/web-access.conf"
                if mode == "public":
                    self.assertIn("Direct HTTPS on all host addresses", plan)
                    self.assertIn("Environment=PVE_WEB_ACCESS=public", files[override])
                    self.assertIn("https://192.0.2.1:8006/", result)
                    self.assertNotIn(" -L ", result)
                elif mode == "allowlist":
                    self.assertIn("from an allowed source (192.0.2.10).", result)
                    self.assertIn("https://192.0.2.1:8006/", result)
                else:
                    self.assertIn("SSH tunnel only (loopback)", plan)
                    self.assertNotIn(override, files)
                    self.assertNotIn("https://192.0.2.1:8006/", result)
                if mode != "public":
                    self.assertIn("\n\nTo connect through SSH", result)
                    self.assertIn(
                        "ssh -i ~/.ssh/your-private-key -N -L "
                        "127.0.0.1:8006:127.0.0.1:8006 root@192.0.2.1",
                        result,
                    )
                    self.assertIn("https://localhost:8006/", result)

    def test_secure_boot_enabled_blocks_install_even_with_bios_override(self) -> None:
        self.detect.return_value = ("uefi", "enabled")
        for target in ("bios", "uefi"):
            with self.subTest(target=target):
                for action in ("plan", "install"):
                    with (
                        redirect_stderr(io.StringIO()) as err,
                        self.assertRaises(SystemExit) as raised,
                    ):
                        self.cli(action, f'installation.target-firmware = "{target}"')
                    self.assertNotEqual(raised.exception.code, 0)
                    self.assertIn("Installation blocked", err.getvalue())
                self.install.assert_not_called()
                self.pin.assert_not_called()

    def test_bare_terminal_declines_before_password_or_prepare(self) -> None:
        self.detect.return_value = ("bios", "Not observable from legacy BIOS")
        inputs = [
            "pve.example.net",
            "ops@example.net",
            "",
            "ssh-ed25519 test",
            "pve",
            "",
            "2 1",
            "details",
            "settings",
            "timezone",
            "Europe/Berlin",
            "",
            "disks",
            "1,2",
            "cancel",
        ]
        with (
            patch.object(sys, "argv", ["pve-install-hetzner"]),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch(
                "pve_install_hetzner.guidance.read_public_key",
                return_value="ssh-ed25519 test",
            ),
            patch.object(
                installer,
                "disk_inventory",
                return_value=[("/dev/a", "A"), ("/dev/b", "B")],
            ),
            patch("builtins.input", side_effect=inputs),
            patch(
                "getpass.getpass",
                side_effect=AssertionError("unexpected password prompt"),
            ),
            patch.object(installer, "prepare_rescue") as prepare,
            patch.object(installer, "password_hash") as secret,
            redirect_stderr(io.StringIO()) as out,
        ):
            installer.main()
        transcript = out.getvalue()
        self.assertIn("Installation cancelled", transcript)
        self.assertIn("? Fully qualified hostname (e.g. pve.example.com)", transcript)
        self.assertIn("/etc/network/interfaces\ninterfaces", transcript)
        self.assertIn("Timezone               Europe/Berlin", transcript)
        self.assertEqual(transcript.count("Installation plan"), 3)
        prepare.assert_not_called()
        secret.assert_not_called()
        self.install.assert_not_called()

    def test_credential_validation_precedes_native_preparation(self) -> None:
        self.detect.return_value = ("bios", "Not observable from legacy BIOS")
        with (
            patch.object(
                installer, "password_hash", side_effect=ValueError("missing password")
            ),
            patch.object(installer, "prepare_rescue") as prepare,
            self.assertRaisesRegex(ValueError, "missing password"),
        ):
            self.cli("install")
        prepare.assert_not_called()
        self.install.assert_not_called()

    def test_install_adds_only_missing_packages_for_each_stage(self) -> None:
        self.detect.return_value = ("bios", "Not observable from legacy BIOS")
        absent: set[str] = set()

        def missing(tools: dict[str, str]) -> list[str]:
            return [tool for tool, package in tools.items() if package in absent]

        def installed(*packages: str) -> None:
            absent.difference_update(packages)

        for guided in (False, True):
            with self.subTest(guided=guided):
                absent.update(("openssh-client", "mtools", "openssl"))
                with (
                    patch.object(
                        installer, "missing_dependencies", side_effect=missing
                    ),
                    patch.object(
                        installer, "prepare_rescue", side_effect=installed
                    ) as prepare,
                    patch.object(sys.stdin, "isatty", return_value=guided),
                    patch("builtins.input", side_effect=["", "ERASE /dev/a /dev/b"]),
                ):
                    answers = (
                        ['access.root-password-hash-file = "root.hash"']
                        if guided
                        else []
                    )
                    self.cli("install", *answers, unattended=not guided)
                expected = (
                    [("openssh-client",), ("mtools",)]
                    if guided
                    else [("openssh-client",), ("openssl",), ("mtools",)]
                )
                self.assertEqual([c.args for c in prepare.call_args_list], expected)
                self.install.assert_called_once()
                self.install.reset_mock()

    def test_plan_adds_missing_preview_tools_only(self) -> None:
        self.detect.return_value = ("bios", "unknown")
        output = self.answer_path.with_name("saved.toml")
        with (
            patch.object(
                installer,
                "missing_dependencies",
                side_effect=[["ip", "lsblk"], ["ip", "lsblk"], [], ["xorriso"]],
            ),
            patch.object(installer, "prepare_rescue") as prepare,
            patch.object(installer, "password_hash", side_effect=AssertionError),
        ):
            result = self.cli("plan", save_to=output)
        prepare.assert_called_once_with("iproute2", "util-linux")
        self.assertIn("Install will add missing tools to rescue: xorriso", result)
        self.assertTrue(output.is_file())
        self.install.assert_not_called()

    def test_plan_displays_mirror_in_guided_and_plain_output_without_downloading(
        self,
    ) -> None:
        self.detect.return_value = ("bios", "unknown")
        base = "https://mirror.example.org/cache"
        for guided in (True, False):
            with (
                self.subTest(guided=guided),
                patch.dict(os.environ, {media.ISO_BASE_URL_ENV: base}),
                patch.object(sys.stdin, "isatty", return_value=guided),
                patch("builtins.input", side_effect=["finish"]),
                patch.object(
                    subprocess, "run", side_effect=AssertionError("unexpected download")
                ),
                redirect_stderr(io.StringIO()) as terminal,
            ):
                output = self.cli("plan")
                self.assertIn(
                    f"{base}/{media.CATALOG[media.LATEST].filename}",
                    terminal.getvalue() if guided else output,
                )
        self.install.assert_not_called()

    def test_plan_selects_exact_build_from_answer_file(self) -> None:
        self.detect.return_value = ("bios", "unknown")
        with patch.object(media, "fetch_metadata", side_effect=AssertionError):
            output = self.cli(
                "plan", 'installation.pve-version = "9.2-1"', schema_version=3
            )
        self.assertIn(media.download_url("proxmox-ve_9.2-1.iso"), output)
        self.install.assert_not_called()

    def test_unlisted_build_plan_fetches_only_metadata_and_size(self) -> None:
        self.detect.return_value = ("bios", "unknown")
        major, minor, revision = media.build_number(media.LATEST)
        release = media.Release(f"{major}.{minor}-{revision + 1}", "a" * 64, None)
        with (
            patch.object(media, "published_release", return_value=release) as lookup,
            patch.object(media, "remote_size", return_value=123456) as size,
            patch.object(
                subprocess, "run", side_effect=AssertionError("unexpected ISO download")
            ),
        ):
            output = self.cli(
                "plan",
                f'installation.pve-version = "{release.version}"',
                schema_version=3,
            )
        lookup.assert_called_once_with(release.version)
        size.assert_called_once_with(media.download_url(release.filename))
        self.assertIn("untested with this installer", output)
        self.install.assert_not_called()

    def test_plan_prefers_local_media_over_invalid_mirror(self) -> None:
        self.detect.return_value = ("bios", "unknown")
        iso = self.answer_path.with_name("local.iso")
        iso.touch()
        with (
            patch.dict(os.environ, {media.ISO_BASE_URL_ENV: "invalid"}),
            patch.object(
                media,
                "resolve",
                return_value=media.CATALOG[media.LATEST],
            ) as verify,
        ):
            output = self.cli("plan", 'installation.iso = "local.iso"')
        verify.assert_called_once_with(None, iso)
        self.assertIn("Local installation media", output)
        self.assertNotIn("ISO download URL", output)

    def test_unavailable_preview_tool_stops_before_review_or_save(self) -> None:
        output = self.answer_path.with_name("saved.toml")
        with (
            patch.object(
                installer, "missing_dependencies", return_value=["ssh-keygen"]
            ),
            patch.object(installer, "prepare_rescue") as prepare,
            patch.object(installer, "complete_options", side_effect=AssertionError),
            self.assertRaisesRegex(
                ValueError, "rescue tools still missing: ssh-keygen"
            ),
        ):
            self.cli("plan", save_to=output)
        prepare.assert_called_once_with("openssh-client")
        self.assertFalse(output.exists())
        self.install.assert_not_called()

    def test_unknown_state_is_reported(self) -> None:
        self.detect.return_value = ("uefi", "unknown")
        self.assertIn("Rescue Secure Boot     unknown", self.cli("plan"))


class FirmwarePreflightTest(unittest.TestCase):
    def test_uefi_requires_code_and_variable_template_before_iso_preparation(
        self,
    ) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        code, variables = directory / "code", directory / "vars"
        self.enterContext(patch("shutil.which", return_value="/usr/bin/tool"))
        self.enterContext(
            patch.dict(vars(installer), {"OVMF_CODE": code, "OVMF_VARS": variables})
        )
        for missing in (code, variables):
            with self.subTest(missing=missing):
                self.assertIn(
                    str(missing),
                    installer.missing_dependencies(
                        installer.installation_tools(
                            "zfs-mirror", "uefi", download=False
                        )
                    ),
                )
                missing.write_bytes(b"firmware")


class BiosBootTest(unittest.TestCase):
    def test_missing_bootstrap_or_grub_image(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        disk = directory / "disk"
        mbr = bytearray(512)
        mbr[510:] = b"\x55\xaa"
        disk.write_bytes(mbr)
        with self.assertRaisesRegex(ValueError, "MBR"):
            verify_bios_boot(disk, 512)
        mbr[0] = 0xEB
        disk.write_bytes(mbr + bytes(512))
        with self.assertRaisesRegex(ValueError, "empty BIOS"):
            verify_bios_boot(disk, 512)
        disk.write_bytes(mbr + b"\x01" + bytes(511))
        parts = {ESP_PARTITION: (1024, 512)}
        verify_disk_boot(disk, {**parts, BIOS_PARTITION: (512, 512)}, "bios")
        with self.assertRaisesRegex(ValueError, "GPT BIOS"):
            verify_disk_boot(disk, parts, "bios")


class FallbackLoaderTest(unittest.TestCase):
    @staticmethod
    def amd64_loader() -> bytearray:
        image = bytearray(512)
        image[:2] = b"MZ"
        image[0x3C] = 128
        image[128:134] = b"PE\0\0\x64\x86"
        image[152:154] = b"\x0b\x02"
        image[220] = 10
        return image

    def test_missing_loader_on_second_member_stops_verification(self) -> None:
        def inventory(*args: str) -> str:
            command = args[0]
            if command == "sfdisk":
                return json.dumps(
                    {
                        "partitiontable": {
                            "label": "gpt",
                            "unit": "sectors",
                            "sectorsize": 4096,
                            "partitions": [
                                {"type": ESP_PARTITION, "start": 256, "size": 256},
                                {"type": ZFS_PARTITION, "start": 512, "size": 1024},
                            ],
                        }
                    }
                )
            if command == "blkid":
                return "LABEL=rpool\nUUID=123\nTYPE=zfs_member"
            self.assertEqual(command, "mdir")
            return "::/loader/entries/proxmox-test.conf"

        def read_file(command: list[str], *, timeout: int) -> bytes:
            if command[-1] == "::/EFI/BOOT/BOOTX64.EFI":
                if command[2] == "/dev/a@@1048576":
                    return bytes(self.amd64_loader())
                raise subprocess.CalledProcessError(1, command)
            return b"options root=ZFS=123/ROOT/pve-1"

        self.enterContext(
            patch("pve_install_hetzner.pve_boot.output", side_effect=inventory)
        )
        self.enterContext(patch("pve_install_hetzner.pve_boot.subprocess.run"))
        self.enterContext(
            patch(
                "pve_install_hetzner.pve_boot.subprocess.check_output",
                side_effect=read_file,
            )
        )
        with self.assertRaises(subprocess.CalledProcessError) as error:
            pin_root_pool([Path("/dev/a"), Path("/dev/b")], "uefi")
        self.assertEqual(error.exception.cmd[2], "/dev/b@@1048576")

    @patch("pve_install_hetzner.pve_boot.subprocess.check_output")
    def test_amd64_efi_application(self, read: Mock) -> None:
        image = self.amd64_loader()
        read.return_value = bytes(image)
        verify_uefi_fallback("esp2")
        read.assert_called_once_with(
            ["mtype", "-i", "esp2", "::/EFI/BOOT/BOOTX64.EFI"], timeout=30
        )
        for offset in (0, 0x3C, 128, 132, 152, 220):
            with self.subTest(offset=offset):
                corrupted = image.copy()
                corrupted[offset] = 0
                read.return_value = bytes(corrupted)
                with self.assertRaisesRegex(ValueError, "esp2"):
                    verify_uefi_fallback("esp2")
        read.side_effect = subprocess.CalledProcessError(1, "mtype")
        with self.assertRaises(subprocess.CalledProcessError):
            verify_uefi_fallback("esp2")
