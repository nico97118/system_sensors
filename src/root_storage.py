"""Read Linux root mount, ext4 and SD host counters without probing the medium."""

import fcntl
import logging
import os
from datetime import datetime, timezone
from pathlib import Path


_MAX_SD_STATS_BYTES = 8192
_logger = logging.getLogger(__name__)
_unavailable_sd_host = None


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


def _read_sd_stats(path):
    try:
        lines = path.read_text(encoding="ascii")
    except OSError as exc:
        # LISTEN_FDNAMES follows descriptor order, starting at SD_LISTEN_FDS_START.
        names = os.environ.get("LISTEN_FDNAMES", "").split(":")
        if "sdstats" not in names:
            if isinstance(exc, (FileNotFoundError, PermissionError)):
                _mark_sd_wait(path.parent.name, True)
            raise
        if (os.environ.get("LISTEN_PID") != str(os.getpid())
                or os.environ.get("LISTEN_FDS") != str(len(names))
                or names.count("sdstats") != 1):
            raise
    else:
        _mark_sd_wait(path.parent.name, False)
        return lines

    fd = 3 + names.index("sdstats")
    # Check the kernel's link without reopening or traversing restricted debugfs.
    if os.readlink(f"/proc/self/fd/{fd}") != str(path):
        return ""
    if (fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE) != os.O_RDONLY:
        return ""
    os.set_inheritable(fd, False)

    # err_stats is a small sequence file. Always read a fresh sample at offset
    # zero and leave the inherited file offset alone.
    data = os.pread(fd, _MAX_SD_STATS_BYTES + 1, 0)
    if len(data) > _MAX_SD_STATS_BYTES:
        return ""  # A truncated set of counters could look like a lower total.
    return data.decode("ascii")


def _mark_sd_wait(host, waiting):
    """Signal an optional systemd path unit without accessing the system bus."""
    directory = os.environ.get("SYSTEM_SENSORS_SD_RETRY_DIR")
    if not directory:
        return
    marker = Path(directory) / f"sdstats-waiting-{host}"
    try:
        if waiting:
            marker.touch(exist_ok=False)
        else:
            marker.unlink()
    except (FileExistsError, FileNotFoundError):
        pass  # Keep a pending request stable across polls.
    except OSError as exc:
        _logger.warning("Cannot update the SD recovery marker %s: %s", marker, exc)


def _read_sd(sysfs, partition):
    global _unavailable_sd_host
    # /.../mmc_host/mmcN/mmcN:XXXX/block/mmcblkN[/mmcblkNpX]
    try:
        disk = partition.parent if (partition / "partition").exists() else partition
        card = disk.parent.parent
        host = card.parent
        if host.parent.name != "mmc_host":
            return {}
        if (card / "type").read_text(encoding="ascii").strip() != "SD":
            return {}
    except (OSError, UnicodeError):
        return {}

    stats = sysfs / "kernel/debug" / host.name / "err_stats"
    try:
        lines = _read_sd_stats(stats)
    except (OSError, UnicodeError):
        lines = ""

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

    if readings:
        _unavailable_sd_host = None
    elif _unavailable_sd_host != host.name:
        _unavailable_sd_host = host.name
        _logger.warning(
            "SD counters unavailable for %s. Check kernel support and the read-only "
            "OpenFile= descriptor named sdstats. Direct access is retried at the next poll. "
            "A missing descriptor requires a service restart.",
            stats,
        )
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
