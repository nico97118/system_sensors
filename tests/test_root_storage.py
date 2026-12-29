"""Exercise the Linux collector with a synthetic /sys tree, never the host card."""

import os
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from root_storage import read_root_storage


class RootStorageTest(unittest.TestCase):
    def setUp(self):
        host = patch("root_storage._unavailable_sd_host", None)
        host.start()
        self.addCleanup(host.stop)
        warning = patch("root_storage._logger.warning")
        self.warning = warning.start()
        self.addCleanup(warning.stop)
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

    def deny_stats_path(self):
        # Deny only debugfs path lookup, even for a test runner with root access.
        read = Path.read_text

        def denied(path, **kwargs):
            if path == self.stats:
                raise PermissionError
            return read(path, **kwargs)

        return patch.object(Path, "read_text", denied)

    @contextmanager
    def openfile(self, path=None, mode="rb"):
        """Use a real descriptor, with unrelated names in any preceding slots."""
        with (path or self.stats).open(mode) as stream, ExitStack() as stack:
            fd = stream.fileno()
            names = ["other"] * (fd - 3) + ["sdstats"]
            stack.enter_context(patch.dict(os.environ, {
                "LISTEN_PID": str(os.getpid()),
                "LISTEN_FDS": str(len(names)),
                "LISTEN_FDNAMES": ":".join(names),
            }))
            if not sys.platform.startswith("linux"):
                # macOS has no /proc/self/fd. Preserve normal sysfs symlinks.
                readlink = os.readlink

                def proc_link(link, *args, **kwargs):
                    if str(link) == f"/proc/self/fd/{fd}":
                        return stream.name
                    return readlink(link, *args, **kwargs)

                stack.enter_context(patch("root_storage.os.readlink", proc_link))
            yield stream

    def test_openfile_reads_the_named_root_controller_on_every_poll(self):
        self.sd_root()
        with open(os.devnull, "rb") as other, self.openfile() as stream, self.deny_stats_path():
            fd = stream.fileno()
            self.assertGreater(fd, other.fileno())
            os.set_inheritable(fd, True)
            stream.seek(10)
            self.assertEqual(self.sample()["root_sd_crc_errors"], 7)
            self.assertFalse(os.get_inheritable(fd))
            self.stats.write_text("# Command CRC Errors Occurred: 4\n# Data CRC Errors Occurred: 6\n")
            self.assertEqual(self.sample(), {"root_read_only": "OFF", "root_sd_crc_errors": 10})
            self.assertEqual(stream.tell(), 10)

    def test_direct_access_takes_priority_over_openfile(self):
        self.sd_root()
        with self.openfile(), patch("root_storage.os.pread", side_effect=AssertionError):
            self.assertEqual(self.sample()["root_sd_timeouts"], 5)

    def test_openfile_rejects_another_controller_and_writable_descriptors(self):
        self.sd_root()
        wrong = self.stats.parent.parent / "mmc0/err_stats"
        wrong.parent.mkdir()
        wrong.write_bytes(self.stats.read_bytes())
        with self.deny_stats_path(), patch("root_storage.os.pread") as read:
            for path, mode in ((wrong, "rb"), (self.stats, "r+b")):
                with self.subTest(path=path, mode=mode), self.openfile(path, mode):
                    self.assertEqual(self.sample(), {"root_read_only": "OFF"})
            read.assert_not_called()

    def test_unrelated_or_inconsistent_activation_does_not_touch_descriptors(self):
        self.sd_root()
        with self.openfile(), self.deny_stats_path(), patch("root_storage.os.set_inheritable") as setter:
            for change in (
                {"LISTEN_PID": str(os.getpid() + 1)}, {"LISTEN_PID": ""},
                {"LISTEN_FDS": "0"}, {"LISTEN_FDS": "bad"},
                {"LISTEN_FDNAMES": os.environ["LISTEN_FDNAMES"].replace("sdstats", "other")},
                {"LISTEN_FDS": "2", "LISTEN_FDNAMES": "sdstats:sdstats"},
            ):
                with self.subTest(change=change), patch.dict(os.environ, change):
                    self.assertEqual(self.sample(), {"root_read_only": "OFF"})
            setter.assert_not_called()

    def test_openfile_failure_preserves_root_and_ext4(self):
        self.sd_root()
        self.ext4.mkdir(parents=True)
        (self.ext4 / "errors_count").write_text("1")
        with self.openfile() as stream, self.deny_stats_path():
            oversized = self.stats.read_bytes().ljust(8193, b" ")
            for result in (OSError("read failed"), b"\xff", oversized):
                with self.subTest(result=type(result).__name__):
                    with patch("root_storage.os.pread", side_effect=[result]):
                        self.assertEqual(self.sample(), {"root_read_only": "OFF", "root_ext4_errors": 1})
            self.assertEqual(self.sample()["root_sd_timeouts"], 5)
            stream.close()
            self.assertEqual(self.sample(), {"root_read_only": "OFF", "root_ext4_errors": 1})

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

    def enable_recovery(self):
        directory = self.sysfs / "run"
        directory.mkdir()
        env = patch.dict(os.environ, {
            "SYSTEM_SENSORS_SD_RETRY_DIR": str(directory),
            "LISTEN_FDNAMES": "",
        })
        env.start()
        self.addCleanup(env.stop)
        return directory / "sdstats-waiting-mmc2"

    def test_recovery_is_opt_in_and_marker_errors_are_nonfatal(self):
        self.sd_root()
        self.enable_recovery()
        with self.deny_stats_path():
            with patch.dict(os.environ, {"SYSTEM_SENSORS_SD_RETRY_DIR": ""}):
                with patch.object(Path, "touch") as touch:
                    self.sample()
                    touch.assert_not_called()
            with patch.object(Path, "touch", side_effect=PermissionError):
                self.assertEqual(self.sample(), {"root_read_only": "OFF"})
        self.assertEqual(self.sample()["root_sd_crc_errors"], 7)

    def test_stats_present_at_start_do_not_arm_recovery(self):
        self.sd_root()
        marker = self.enable_recovery()
        with self.openfile(), self.deny_stats_path():
            self.assertEqual(self.sample()["root_sd_crc_errors"], 7)
            self.assertFalse(marker.exists())
        self.warning.assert_not_called()

    def test_late_readable_stats_recover_at_next_poll(self):
        self.sd_root()
        marker = self.enable_recovery()
        original = self.stats.read_bytes()
        self.stats.unlink()
        self.assertEqual(self.sample(), {"root_read_only": "OFF"})
        self.assertTrue(marker.exists())
        self.stats.write_bytes(original)
        self.assertEqual(self.sample()["root_sd_crc_errors"], 7)
        self.assertFalse(marker.exists())

    def test_late_restricted_stats_need_a_new_descriptor(self):
        self.sd_root()
        marker = self.enable_recovery()
        original = self.stats.read_bytes()
        self.stats.unlink()
        with self.deny_stats_path():
            self.sample()
            self.stats.write_bytes(original)
            self.assertEqual(self.sample(), {"root_read_only": "OFF"})
            self.assertTrue(marker.exists())
            self.warning.assert_called_once()
            # Simulate the new process: systemd cleans RuntimeDirectory and passes the file.
            marker.unlink()
            with self.openfile():
                self.assertEqual(self.sample()["root_sd_crc_errors"], 7)
                self.assertFalse(marker.exists())

    def test_permanent_absence_keeps_one_request_and_other_metrics(self):
        self.sd_root()
        marker = self.enable_recovery()
        self.stats.unlink()
        self.ext4.mkdir(parents=True)
        (self.ext4 / "errors_count").write_text("1")
        for _ in range(4):
            self.assertEqual(self.sample(), {"root_read_only": "OFF", "root_ext4_errors": 1})
        self.assertEqual(list(marker.parent.iterdir()), [marker])
        self.warning.assert_called_once()

    def test_malformed_stats_and_non_sd_roots_do_not_arm_recovery(self):
        self.sd_root()
        marker = self.enable_recovery()
        self.stats.write_text("invalid")
        self.sample()
        self.assertFalse(marker.exists())
        self.stats.unlink()
        (self.card / "type").write_text("MMC\n")
        self.sample()
        self.assertFalse(marker.exists())

    def test_missing_sd_stats_warn_once_until_recovery(self):
        self.sd_root()
        original = self.stats.read_bytes()
        self.stats.unlink()
        with patch.dict(os.environ, {"LISTEN_FDNAMES": ""}):
            for _ in range(3):
                self.assertEqual(self.sample(), {"root_read_only": "OFF"})
            self.warning.assert_called_once()
            template, path = self.warning.call_args[0]
            message = template % path
            self.assertIn(str(self.stats), message)
            self.assertIn("sdstats", message)
            self.assertIn("next poll", message)
            self.assertIn("restart", message)
            self.stats.write_bytes(original)
            self.assertEqual(self.sample()["root_sd_crc_errors"], 7)
            with self.deny_stats_path():
                self.sample()
                self.sample()
            self.assertEqual(self.warning.call_count, 2)

    def test_openfile_and_non_sd_roots_do_not_warn(self):
        self.sd_root()
        with self.openfile(), self.deny_stats_path():
            self.assertEqual(self.sample()["root_sd_timeouts"], 5)
            (self.card / "type").write_text("MMC\n")
            self.assertEqual(self.sample(), {"root_read_only": "OFF"})
            self.link.unlink()
            self.partition("block/sda/sda3")
            self.assertEqual(self.sample(), {"root_read_only": "OFF"})
            self.warning.assert_not_called()

    def test_unreadable_debugfs_preserves_ext4(self):
        self.sd_root()
        self.ext4.mkdir(parents=True)
        (self.ext4 / "errors_count").write_text("1")
        with self.deny_stats_path():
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
