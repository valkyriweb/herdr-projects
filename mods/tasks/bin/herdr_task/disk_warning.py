"""Warn about local disk pressure. This module has no path into start admission."""
import json
import os
import subprocess
import tempfile

from . import machine
from .base import STORE, now

WARNING_FILE = os.path.join(STORE, ".disk-warning.json")
WARN_EVERY_MS = 60 * 60000


def warning():
    try:
        limit = int(os.environ.get("SHEPHERDR_DISK_WARNING_PERCENT", "85"))
        if not 1 <= limit <= 100:
            limit = 85
    except ValueError:
        limit = 85
    paths = (machine.HOME, "/", "/System/Volumes/Data") if machine.MAC else (machine.HOME, "/")
    disks = machine._disks(paths, percent=int)
    high = [disk for disk in disks if disk["pct"] >= limit]
    if not high:
        return None
    disk = max(high, key=lambda d: d["pct"])
    return f"Disk warning: {disk['path']} is {disk['pct']}% full. This warning does not stop new tasks."


def warning_pass(report, preview):
    message = warning()
    if not message:
        return
    report["disk_warning"] = message
    try:
        with open(WARNING_FILE) as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = 0
    at = now()
    if type(last) is int and 0 <= at - last < WARN_EVERY_MS:
        return
    # Record the attempt before delivery. A failing notifier must not retry every tick.
    with tempfile.NamedTemporaryFile(dir=os.path.dirname(WARNING_FILE), mode="w", delete=False) as f:
        marker = f.name
        json.dump(at, f)
    try:
        os.replace(marker, WARNING_FILE)
    finally:
        if os.path.lexists(marker):
            os.unlink(marker)
    notify = machine.which("herdr-notify")
    if notify:
        try:
            result = subprocess.run([notify, "--owner", "Shepherd - Herdr", "--status", "warning", "--summary", message],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
            if result.returncode:
                report["disk_warning_error"] = "Disk warning delivery failed."
        except (OSError, subprocess.SubprocessError):
            report["disk_warning_error"] = "Disk warning delivery failed."
    else:
        report["disk_warning_error"] = "herdr-notify is not installed."
    report["disk_cleanup_preview"] = preview()
