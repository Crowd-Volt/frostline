#!/usr/bin/env python3
"""ZFS keeps the identity a verdict and a view tree rest on (public issue #3, wall 4).

A verdict (and a view cache generation) is trusted only on a file system in LOCAL_FS: one whose kernel keeps st_ino stable and
moves st_ctime on every data write (write, truncate, a write through a shared mapping), chmod, xattr change, link and rename,
and whose st_dev is the device /proc/self/mountinfo names. These tests check each of those on a real ZFS directory, and that
Store.tree_identity then names the tree there. The module under test is runtime/ui-runtime-inputs/verdicts.py. They skip where no writable ZFS directory is at hand (GitHub's runners have
none): FROSTLINE_TEST_ZFS_DIR names one, else the temporary directory or the home directory is used when it is on ZFS.
MEASURED 2026-12-21: OpenZFS 2.4.1, an unprivileged incus container whose root is an idmapped ZFS dataset: all pass.
"""

from __future__ import annotations

import importlib.util
import mmap
import os
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path

VERDICTS = Path(__file__).resolve().parents[4] / "runtime/ui-runtime-inputs/verdicts.py"
SPEC = importlib.util.spec_from_file_location("verdicts_zfs", VERDICTS)
assert SPEC is not None and SPEC.loader is not None
V = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(V)


def _fs_type(path: str | Path) -> str | None:
    s = os.stat(path)
    return V._mount_types().get((os.major(s.st_dev), os.minor(s.st_dev)))


def _zfs_dir() -> str | None:
    for candidate in (
        os.environ.get("FROSTLINE_TEST_ZFS_DIR"),
        tempfile.gettempdir(),
        os.path.expanduser("~"),
    ):
        if (
            candidate
            and os.path.isdir(candidate)
            and os.access(candidate, os.W_OK)
            and _fs_type(candidate) == "zfs"
        ):
            return candidate
    return None


ZFS_DIR = _zfs_dir()


class ZfsIsLocal(unittest.TestCase):
    def test_zfs_is_a_local_file_system(self) -> None:
        self.assertIn("zfs", V.LOCAL_FS)


@unittest.skipUnless(ZFS_DIR, "no writable ZFS directory (set FROSTLINE_TEST_ZFS_DIR)")
class ZfsIdentity(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(dir=ZFS_DIR, prefix="frostline-zfs-identity-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "f"
        self.file.write_bytes(b"x" * 8192)

    def changed_by(
        self, change: Callable[[], object]
    ) -> tuple[os.stat_result, os.stat_result]:
        """the identity before and after CHANGE, past the timestamp granularity, so only a kept ctime can make them equal"""
        before = os.stat(self.file)
        time.sleep(0.02)
        change()
        return before, os.stat(self.file)

    def test_the_device_is_the_one_mountinfo_names_as_zfs(self) -> None:
        self.assertEqual(_fs_type(self.file), "zfs")
        self.assertTrue(V.Store(None, [])._local(os.stat(self.file).st_dev))

    def test_the_inode_is_stable_across_reads_and_reopens(self) -> None:
        first = os.stat(self.file)
        self.file.read_bytes()
        with open(self.file, "rb") as f:
            again = os.fstat(f.fileno())
        self.assertEqual(
            (first.st_dev, first.st_ino, first.st_size, first.st_ctime_ns),
            (again.st_dev, again.st_ino, again.st_size, again.st_ctime_ns),
        )

    def test_a_write_of_the_same_size_moves_ctime(self) -> None:
        def overwrite() -> None:
            with open(self.file, "r+b") as f:
                f.write(b"y")

        before, after = self.changed_by(overwrite)
        self.assertEqual(before.st_size, after.st_size)
        self.assertGreater(after.st_ctime_ns, before.st_ctime_ns)

    def test_a_write_through_a_shared_mapping_moves_ctime(self) -> None:
        def through_mapping() -> None:
            with open(self.file, "r+b") as f, mmap.mmap(f.fileno(), 0) as m:
                m[0:1] = b"z"
                m.flush()

        before, after = self.changed_by(through_mapping)
        self.assertGreater(after.st_ctime_ns, before.st_ctime_ns)

    def test_truncate_chmod_link_rename_and_xattr_each_move_ctime(self) -> None:
        changes = [
            lambda: os.truncate(self.file, 4096),
            lambda: os.chmod(self.file, 0o600),
            lambda: os.link(self.file, self.root / "hard"),
            lambda: (
                os.rename(self.file, self.root / "g")
                or os.rename(self.root / "g", self.file)
            ),
        ]
        if hasattr(os, "setxattr"):
            changes.append(lambda: os.setxattr(self.file, "user.frostline-test", b"1"))
        for change in changes:
            before, after = self.changed_by(change)
            self.assertEqual(before.st_ino, after.st_ino)
            self.assertGreater(after.st_ctime_ns, before.st_ctime_ns)

    def test_a_replaced_file_has_a_new_identity(self) -> None:
        before = os.stat(self.file)
        (self.root / "new").write_bytes(b"x" * 8192)
        os.replace(self.root / "new", self.file)
        after = os.stat(self.file)
        self.assertNotEqual(
            (before.st_ino, before.st_ctime_ns), (after.st_ino, after.st_ctime_ns)
        )

    def test_tree_identity_names_a_zfs_tree_and_sees_a_change_below_it(self) -> None:
        (self.root / "d").mkdir()
        (self.root / "d" / "leaf").write_bytes(b"leaf")
        store = V.Store(None, [])
        identity, count = store.tree_identity(self.root)
        self.assertIsNotNone(identity)
        self.assertEqual(count, 3)
        self.assertEqual(store.tree_identity(self.root)[0], identity)
        time.sleep(0.02)
        with open(self.root / "d" / "leaf", "r+b") as f:
            f.write(b"L")
        self.assertNotEqual(store.tree_identity(self.root)[0], identity)


if __name__ == "__main__":
    unittest.main()
