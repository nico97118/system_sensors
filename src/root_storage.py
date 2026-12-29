"""Read Linux root mount, ext4 and SD host counters without probing the medium."""

import os
from datetime import datetime, timezone
from pathlib import Path


def _counter(path):
    try:
        value = int(path.read_text(encoding="ascii"))
    except (OSError, ValueError):
        return None
    return value if value >= 0 else None


def _read_ext4(directory):
    readings = {}
    for key, filename in (
        ("root_ext4_errors", "errors_count"),
        ("root_ext4_writes", "lifetime_write_kbytes"),
    ):
        count = _counter(directory / filename)
        if count is not None:
            readings[key] = count

    timestamp = _counter(directory / "last_error_time")
    if timestamp is not None:
        try:
            # Zero means no recorded error, not an error on 1970-01-01.
            readings["root_ext4_last_error"] = (
                datetime.fromtimestamp(timestamp, timezone.utc).isoformat() if timestamp else None
            )
        except (OverflowError, OSError, ValueError):
            pass
    return readings


def _read_sd(sysfs, partition):
    # /.../mmc_host/mmcN/mmcN:XXXX/block/mmcblkN[/mmcblkNpX]
    try:
        disk = partition.parent if (partition / "partition").exists() else partition
        card = disk.parent.parent
        host = card.parent
        if host.parent.name != "mmc_host":
            return {}
        if (card / "type").read_text(encoding="ascii").strip() != "SD":
            return {}
        lines = (sysfs / "kernel/debug" / host.name / "err_stats").read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return {}

    # Some kernels omit the controller and command queue timeout counters.
    # Require command and data values in each group; never assume a missing zero.
    counters = {}
    for line in lines.splitlines():
        label, _, value = line.partition(":")
        label = label.lstrip("# ").strip().lower().replace("timedout", "timeout")
        try:
            counters[label] = int(value)
        except ValueError:
            counters[label] = -1

    readings = {}
    for kind, key in (("crc", "root_sd_crc_errors"), ("timeout", "root_sd_timeouts")):
        values = {label: n for label, n in counters.items() if kind in label.split()}
        if (any(label.startswith("command ") for label in values)
                and any(label.startswith("data ") for label in values)
                and all(n >= 0 for n in values.values())):
            readings[key] = sum(values.values())
    return readings


def read_root_storage(sysfs=Path("/sys")):
    """Return one sample, omitting only metrics that could not be read."""
    # Custom Docker/Podman images may omit the project's container flag.
    if os.path.isfile("/.dockerenv") or os.path.isfile("/run/.containerenv"):
        return {}

    # A virtual root (e.g. overlayfs) can be read-only independently of its host.
    # Require the mounted device number to match a kernel block device first.
    try:
        device = os.stat("/").st_dev
        dev_id = "{}:{}".format(os.major(device), os.minor(device))
        partition = (sysfs / "dev/block" / dev_id).resolve(strict=True)
        if (partition / "dev").read_text(encoding="ascii").strip() != dev_id:
            return {}
    except (OSError, RuntimeError, UnicodeError):
        return {}

    readings = {}
    try:
        read_only = os.statvfs("/").f_flag & os.ST_RDONLY
        readings["root_read_only"] = "ON" if read_only else "OFF"
    except OSError:
        pass

    readings.update(_read_ext4(sysfs / "fs/ext4" / partition.name))
    readings.update(_read_sd(sysfs, partition))
    return readings
