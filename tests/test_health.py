# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from pathlib import Path
from unittest.mock import patch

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
        assert "no critical warning" in disk_health(Path("/dev/nvme0n1"))
