"""Exercise the Linux collector with a synthetic /sys tree, never the host card."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from root_storage import read_root_storage


class RootStorageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sysfs = Path(tmp.name)
        device = os.stat("/").st_dev
        self.link = self.sysfs / "dev/block" / f"{os.major(device)}:{os.minor(device)}"
        self.link.parent.mkdir(parents=True)
        self.card = self.sysfs / "devices/mmc_host/mmc2/mmc2:1234"
        self.ext4 = self.sysfs / "fs/ext4/mmcblk1p3"
        self.stats = self.sysfs / "kernel/debug/mmc2/err_stats"
        self.mount = Mock(f_flag=0)
        # Ignore the runner's own container markers when simulating a host.
        markers = patch("root_storage.os.path.isfile", return_value=False)
        self.addCleanup(markers.stop)
        self.marker = markers.start()
        statvfs = patch("root_storage.os.statvfs", return_value=self.mount)
        self.addCleanup(statvfs.stop)
        statvfs.start()

    def sample(self):
        return read_root_storage(self.sysfs)

    def partition(self, path):
        part = self.sysfs / "devices" / path
        part.mkdir(parents=True)
        (part / "partition").write_text("3\n")
        (part / "dev").write_text(self.link.name + "\n")
        self.link.symlink_to(part)

    def sd_root(self):
        self.partition("mmc_host/mmc2/mmc2:1234/block/mmcblk1/mmcblk1p3")
        (self.card / "type").write_text("SD\n")
        self.stats.parent.mkdir(parents=True)
        self.stats.write_text(
            "# Command Timeout Occurred:\t 1\n# Command CRC Errors Occurred:\t 2\n"
            "# Data Timeout Occurred:\t 3\n# Data CRC Errors Occurred:\t 5\n"
            "# Auto-Cmd Error Occurred:\t 90\n# Request Timedout:\t 1\n"
            "# CMDQ Request Timedout:\t 0\n# Controller Timedout errors:\t 0\n"
        )

    def test_sd_controller_follows_root_and_handles_reset(self):
        self.sd_root()
        self.assertEqual(self.sample(), {
            "root_read_only": "OFF", "root_sd_crc_errors": 7, "root_sd_timeouts": 5,
        })
        self.stats.write_text(self.stats.read_text().replace(" 5\n", " 8\n"))
        self.assertEqual(self.sample()["root_sd_crc_errors"], 10)
        self.stats.write_text("# Command CRC Errors Occurred: 0\n# Data CRC Errors Occurred: 0\n")
        self.assertEqual(self.sample(), {"root_read_only": "OFF", "root_sd_crc_errors": 0})

    def test_ext4_on_ssd_without_sd(self):
        self.partition("block/sda/sda3")
        ext4 = self.sysfs / "fs/ext4/sda3"
        ext4.mkdir(parents=True)
        (ext4 / "errors_count").write_text("0\n")
        (ext4 / "last_error_time").write_text("0\n")
        (ext4 / "lifetime_write_kbytes").write_text("517471073\n")
        self.assertEqual(self.sample(), {
            "root_read_only": "OFF", "root_ext4_errors": 0,
            "root_ext4_last_error": None, "root_ext4_writes": 517471073,
        })
        (ext4 / "errors_count").write_text("2\n")
        (ext4 / "last_error_time").write_text("1704067200\n")
        self.mount.f_flag = os.ST_RDONLY
        values = self.sample()
        self.assertEqual(values["root_read_only"], "ON")
        self.assertEqual(values["root_ext4_errors"], 2)
        self.assertEqual(values["root_ext4_last_error"], "2024-01-01T00:00:00+00:00")

    def test_partial_or_malformed_counters_do_not_mask_other_readings(self):
        self.sd_root()
        self.ext4.mkdir(parents=True)
        (self.ext4 / "errors_count").write_text("3")
        (self.ext4 / "last_error_time").write_text("999999999999999999999")
        (self.ext4 / "lifetime_write_kbytes").write_text("invalid")
        self.stats.write_text("# Command CRC Errors Occurred: 1\n# Data CRC Errors Occurred: ?\n")
        self.assertEqual(self.sample(), {"root_read_only": "OFF", "root_ext4_errors": 3})

    def test_unreadable_debugfs_preserves_ext4(self):
        self.sd_root()
        self.ext4.mkdir(parents=True)
        (self.ext4 / "errors_count").write_text("1")
        read = Path.read_text

        def denied(path, **kwargs):
            if path == self.stats:
                raise PermissionError
            return read(path, **kwargs)

        with patch.object(Path, "read_text", denied):
            self.assertEqual(self.sample(), {"root_read_only": "OFF", "root_ext4_errors": 1})
        self.assertEqual(self.sample()["root_sd_timeouts"], 5)

    def test_emmc_does_not_report_sd_counters(self):
        self.sd_root()
        (self.card / "type").write_text("MMC\n")
        self.assertEqual(self.sample(), {"root_read_only": "OFF"})

    def test_sd_only_reports_supported_timeout_counters(self):
        self.sd_root()
        self.stats.write_text("# Command Timeout Occurred: 2\n# Data Timeout Occurred: 3\n")
        self.assertEqual(self.sample(), {"root_read_only": "OFF", "root_sd_timeouts": 5})
        self.stats.write_text("# Command Timeout Occurred: 2\n# Data Timeout Occurred: -1\n")
        self.assertEqual(self.sample(), {"root_read_only": "OFF"})

    def test_sd_identification_permission_denied(self):
        self.sd_root()
        with patch.object(Path, "exists", side_effect=PermissionError):
            self.assertEqual(self.sample(), {"root_read_only": "OFF"})

    def test_container_markers_override_a_visible_host_block_device(self):
        self.sd_root()
        self.mount.f_flag = os.ST_RDONLY
        for marker in ("/.dockerenv", "/run/.containerenv"):
            with self.subTest(marker=marker):
                self.marker.side_effect = lambda name: name == marker
                self.assertEqual(self.sample(), {})

    def test_unidentified_read_only_mount_is_not_a_host_disk(self):
        self.mount.f_flag = os.ST_RDONLY
        self.assertEqual(self.sample(), {})
        self.link.symlink_to(self.sysfs / "devices/missing")
        self.assertEqual(self.sample(), {})

    def test_mismatched_sysfs_device_is_not_reported(self):
        self.sd_root()
        (self.link / "dev").write_text("8:99\n")
        self.assertEqual(self.sample(), {})

    def test_unreadable_mount_flags_preserve_identified_filesystem_counters(self):
        self.partition("block/sda/sda3")
        ext4 = self.sysfs / "fs/ext4/sda3"
        ext4.mkdir(parents=True)
        (ext4 / "errors_count").write_text("1")
        with patch("root_storage.os.statvfs", side_effect=OSError):
            self.assertEqual(self.sample(), {"root_ext4_errors": 1})


if __name__ == "__main__":
    unittest.main()
