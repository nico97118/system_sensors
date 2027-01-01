"""Verify update counts without refreshing APT or choosing an upgrade plan."""

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _open_for_import(file, *args, **kwargs):
    if file in ("/etc/os-release", "/app/host/os-release"):
        return io.StringIO("ID=debian\nNAME=Linux\n")
    return io.open(file, *args, **kwargs)


with patch("builtins.open", _open_for_import):
    import sensors


class UpdateTest(unittest.TestCase):
    def test_counts_newer_candidates_including_kept_back_packages(self):
        apt = MagicMock()
        cache = apt.Cache.return_value.__enter__.return_value
        cache.__iter__.return_value = [
            SimpleNamespace(is_upgradable=True, marked_upgrade=False),
            SimpleNamespace(is_upgradable=False, marked_upgrade=False),
            SimpleNamespace(is_upgradable=True, marked_upgrade=True),
        ]
        with patch.object(sensors, "apt", apt, create=True):
            self.assertEqual(sensors.get_updates(), "2")
            cache.__iter__.return_value = []
            self.assertEqual(sensors.get_updates(), "0")
        cache.upgrade.assert_not_called()
        cache.update.assert_not_called()
