"""check_cgroup (frostline_forward_lease): the supervisor attaches a forward's localhost rule only to a cgroup folder the caller
owns, walked from the cgroup root without following links. A fake cgroup root stands in for /sys/fs/cgroup."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_forward_lease as L  # noqa: E402


class CheckCgroup(unittest.TestCase):
    def setUp(self) -> None:
        self.root = scratch_dir(cleanup=self.addCleanup, prefix="fl-cgroup-")
        self.cg = "/user.slice/user-999.slice/app.slice/ios-linux-app-h85-I-x.service"
        os.makedirs(self.root + self.cg)

    def test_own_cgroup_gives_relative_path_and_level(self) -> None:
        rel, level = L.check_cgroup(self.cg, os.getuid(), self.root)
        self.assertEqual(rel, self.cg.strip("/"))
        self.assertEqual(level, 4)

    def test_another_users_cgroup_is_refused_with_the_firewall_kind(self) -> None:
        with self.assertRaises(L.Refused) as cm:
            L.check_cgroup(self.cg, os.getuid() + 1, self.root)
        self.assertEqual(cm.exception.kind, "forward-firewall")
        self.assertIn("is not yours", str(cm.exception))

    def test_links_dots_bad_spellings_and_missing_folders_are_refused(self) -> None:
        os.symlink(self.root + "/user.slice", self.root + "/link.slice")
        for bad in (
            "/link.slice/user-999.slice",
            "/user.slice/../etc",
            "relative",
            '/a"b',
            "/nope.slice",
            "/" + "a" * 256,
            "",
        ):
            with self.assertRaises(L.Refused, msg=bad):
                L.check_cgroup(bad, os.getuid(), self.root)


if __name__ == "__main__":
    unittest.main()
