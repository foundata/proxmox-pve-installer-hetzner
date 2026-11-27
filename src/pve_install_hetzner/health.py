# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Report read-only health observations for a selected installation disk."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any


def _counter(value: object) -> int | None:
    """Read a nonnegative integer from an optional drive telemetry field."""
    if isinstance(value, str):
        try:
            value = int(value, 16 if value.lower().startswith("0x") else 10)
        except ValueError:
            return None
    return value if type(value) is int and value >= 0 else None


def nvme_warnings(log: dict[str, Any]) -> list[str]:
    """Interpret the NVMe fields common to smartctl and nvme-cli."""
    warnings = []
    for field, label, threshold in (
        ("critical_warning", "critical warning", 1),
        ("media_errors", "media errors", 1),
        ("percentage_used", "estimated endurance used (%)", 100),
        ("percent_used", "estimated endurance used (%)", 100),
    ):
        value = _counter(log.get(field))
        if value is not None and value >= threshold:
            warnings.append(f"{label}: {value}")
    return warnings


def _smartctl_health(status: int, stdout: bytes) -> str | None:
    """Retain the device-wide result even if individual attributes are unreadable."""
    warnings = []
    if status > 0 and status & 0xF8:
        warnings.append(f"smartctl reported health or error-log flags (0x{status:02x})")
    try:
        data = json.loads(stdout)
    except (ValueError, UnicodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    overall = data.get("smart_status")
    passed = overall.get("passed") if isinstance(overall, dict) else None
    if passed is False:
        warnings.append("SMART health check failed")
    nvme = data.get("nvme_smart_health_information_log")
    if isinstance(nvme, dict):
        warnings.extend(nvme_warnings(nvme))
    ata = data.get("ata_smart_attributes")
    table = ata.get("table") if isinstance(ata, dict) else None
    if isinstance(table, list):
        for attr in table:
            if not isinstance(attr, dict) or attr.get("id") not in (5, 197, 198):
                continue
            raw = attr.get("raw")
            value = _counter(raw.get("value")) if isinstance(raw, dict) else None
            if value:
                label = attr.get("name") or f"ATA attribute {attr['id']}"
                warnings.append(f"{label}: {value}")
    if warnings:
        return "WARNING: " + ", ".join(warnings)
    if status == 0 and passed is True:
        return "SMART health check passed"
    return None


def disk_health(disk: Path) -> str:
    """Read a SMART or NVMe log without running tests or changing drive settings."""
    if shutil.which("smartctl"):
        try:
            report = subprocess.run(
                ["smartctl", "-j", "-a", disk],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass  # Some controllers expose only the native NVMe health page.
        else:
            if result := _smartctl_health(report.returncode, report.stdout):
                return result
    if re.fullmatch(r"nvme\d+n\d+", disk.name) and shutil.which("nvme"):
        try:
            log = json.loads(
                subprocess.check_output(
                    ["nvme", "smart-log", "-o", "json", disk],
                    timeout=15,
                    stderr=subprocess.DEVNULL,
                )
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            log = None
        if isinstance(log, dict):
            warnings = nvme_warnings(log)
            if warnings:
                return "WARNING: " + ", ".join(warnings)
            if _counter(log.get("critical_warning")) == 0:
                return "NVMe health log reports no critical warning"
    return "Drive health unavailable (the controller may hide member health)"
