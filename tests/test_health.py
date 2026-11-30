# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from pve_install_hetzner.health import disk_health


def test_smart_warnings_survive_nonzero_exit() -> None:
    with patch("shutil.which", return_value="smartctl"), patch("subprocess.run") as run:
        run.return_value.stdout = json.dumps(
            {
                "smart_status": {"passed": False},
                "ata_smart_attributes": {
                    "table": [
                        {
                            "id": 197,
                            "name": "Current_Pending_Sector",
                            "raw": {"value": 4},
                        }
                    ]
                },
            }
        )
        run.return_value.returncode = 8
        status = disk_health(Path("/dev/sda"))
        assert (
            "SMART health check failed" in status
            and "Current_Pending_Sector: 4" in status
        )


def test_nvme_health_and_missing_tools() -> None:
    with (
        patch("shutil.which", side_effect=[None, "nvme"]),
        patch(
            "subprocess.check_output",
            return_value=b'{"critical_warning": 0, "media_errors": 2}',
        ),
    ):
        assert "media errors: 2" in disk_health(Path("/dev/nvme0n1"))
    with patch("shutil.which", return_value=None):
        assert "unavailable" in disk_health(Path("/dev/sda"))


def test_nvme_fallback_after_invalid_smart_report() -> None:
    with (
        patch("shutil.which", return_value="/tool"),
        patch("subprocess.run") as run,
        patch("subprocess.check_output", return_value=b'{"critical_warning": 0}'),
    ):
        run.return_value.stdout = b"unsupported report"
        run.return_value.returncode = 2
        assert "no critical warning" in disk_health(Path("/dev/nvme0n1"))


def test_partial_smart_data_keeps_global_and_individual_warnings() -> None:
    data = {
        "smart_status": {"passed": False},
        "ata_smart_attributes": {
            "table": [
                {"id": 5},
                None,
                {"id": 197, "name": "Current_Pending_Sector", "raw": {"value": 2}},
            ]
        },
        "nvme_smart_health_information_log": {
            "critical_warning": "invalid",
            "media_errors": 3,
        },
    }
    with patch("shutil.which", return_value="smartctl"), patch("subprocess.run") as run:
        run.return_value.stdout = json.dumps(data)
        run.return_value.returncode = 8
        status = disk_health(Path("/dev/sda"))
    for finding in (
        "SMART health check failed",
        "0x08",
        "Current_Pending_Sector: 2",
        "media errors: 3",
    ):
        assert finding in status


def test_smart_exit_flags_survive_unreadable_json() -> None:
    with patch("shutil.which", return_value="smartctl"), patch("subprocess.run") as run:
        run.return_value.stdout = b"{"
        run.return_value.returncode = 72
        assert "0x48" in disk_health(Path("/dev/sda"))


def test_invalid_nvme_critical_warning_is_not_a_clean_result() -> None:
    with (
        patch("shutil.which", side_effect=[None, "nvme"]),
        patch(
            "subprocess.check_output", return_value=b'{"critical_warning": "invalid"}'
        ),
    ):
        assert "unavailable" in disk_health(Path("/dev/nvme0n1"))


@pytest.mark.parametrize("tool", ["smartctl", "nvme"])
@pytest.mark.parametrize(
    ("used", "expected"),
    [(0, 0), (98, 98), (100, 100), (125, 125), ("98", 98), ("0x62", 98)],
    ids=["unused", "worn", "exhausted", "overrun", "decimal-string", "hex-string"],
)
def test_endurance_is_visible_below_and_above_warning_threshold(
    tool: str, used: int | str, expected: int
) -> None:
    field = "percentage_used" if tool == "smartctl" else "percent_used"
    log = {"critical_warning": 0, field: used}
    with (
        patch("shutil.which", side_effect=[tool if tool == "smartctl" else None, tool]),
        patch("subprocess.run") as run,
        patch("subprocess.check_output", return_value=json.dumps(log).encode()),
    ):
        run.return_value.stdout = json.dumps(
            {"smart_status": {"passed": True}, "nvme_smart_health_information_log": log}
        ).encode()
        run.return_value.returncode = 0
        result = disk_health(Path("/dev/nvme0n1"))
    assert result.count(f"estimated endurance used: {expected}%") == 1
    assert result.startswith("WARNING:") == (expected >= 100)
    if expected < 100:
        assert "health check passed" in result or "no critical warning" in result


@pytest.mark.parametrize("used", [None, "invalid", -1, True, 98.5])
def test_invalid_endurance_is_omitted(used: object) -> None:
    with patch("shutil.which", return_value="smartctl"), patch("subprocess.run") as run:
        run.return_value.stdout = json.dumps(
            {
                "smart_status": {"passed": True},
                "nvme_smart_health_information_log": {"percentage_used": used},
            }
        ).encode()
        run.return_value.returncode = 0
        assert disk_health(Path("/dev/nvme0n1")) == "SMART health check passed"


def test_endurance_observation_preserves_health_warnings() -> None:
    with (
        patch("shutil.which", side_effect=[None, "nvme"]),
        patch(
            "subprocess.check_output",
            return_value=b'{"critical_warning": 1, "media_errors": 4, "percent_used": 98}',
        ),
    ):
        status = disk_health(Path("/dev/nvme0n1"))
    assert status.startswith("WARNING:")
    assert "critical warning: 1" in status and "media errors: 4" in status
    assert "estimated endurance used: 98%" in status
