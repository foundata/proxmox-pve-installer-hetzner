# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Report read-only health observations for a selected installation disk."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any


def nvme_warnings(log: dict[str, Any]) -> list[str]:
    """Interpret the NVMe fields common to smartctl and nvme-cli."""
    warnings = []
    for field, label, threshold in (
        ("critical_warning", "critical warning", 1),
        ("media_errors", "media errors", 1),
        ("percentage_used", "estimated endurance used (%)", 100),
        ("percent_used", "estimated endurance used (%)", 100),
    ):
        if field in log:
            value = int(str(log[field]), 0)
            if value >= threshold:
                warnings.append(f"{label}: {value}")
    return warnings


def disk_health(disk: Path) -> str:
    """Read a SMART or NVMe log without running tests or changing drive settings."""
    unknown = "Drive health unavailable (the controller may hide member health)"
    try:
        if shutil.which("smartctl"):
            report = subprocess.run(
                ["smartctl", "-j", "-a", disk],
                capture_output=True,
                timeout=15,
                check=False,
            )
            data = json.loads(report.stdout or b"{}")
            warnings = nvme_warnings(data.get("nvme_smart_health_information_log", {}))
            if data.get("smart_status", {}).get("passed") is False:
                warnings.append("SMART health check failed")
            for attr in data.get("ata_smart_attributes", {}).get("table", []):
                if attr["id"] in (5, 197, 198) and attr["raw"]["value"]:
                    warnings.append(f"{attr['name']}: {attr['raw']['value']}")
            if report.returncode & 0xF8:
                warnings.append(
                    f"smartctl reported health or error-log flags (0x{report.returncode:02x})"
                )
            if warnings:
                return "WARNING: " + ", ".join(warnings)
            if (
                not report.returncode
                and data.get("smart_status", {}).get("passed") is True
            ):
                return "SMART health check passed"
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        # Some controllers expose only the native NVMe health page.
        pass
    try:
        if re.fullmatch(r"nvme\d+n\d+", disk.name) and shutil.which("nvme"):
            log = json.loads(
                subprocess.check_output(
                    ["nvme", "smart-log", "-o", "json", disk],
                    timeout=15,
                    stderr=subprocess.DEVNULL,
                )
            )
            if "critical_warning" in log:
                warnings = nvme_warnings(log)
                return (
                    "WARNING: " + ", ".join(warnings)
                    if warnings
                    else "NVMe health log reports no critical warning"
                )
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        return unknown
    return unknown
