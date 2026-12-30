#!/usr/bin/env python3
"""ZFS keeps the identity a verdict and a view tree rest on (public issue #3, wall 4).

A verdict (and a view cache generation) is trusted only on a file system in LOCAL_FS: one whose kernel keeps st_ino stable and
moves st_ctime on every data write (write, truncate, a write through a shared mapping), chmod, xattr change, link and rename,
and whose st_dev is the device /proc/self/mountinfo names. These tests check each of those on a real ZFS directory, and that
Store.tree_identity then names the tree there. The module under test is runtime/ui-runtime-inputs/verdicts.py. They skip where no writable ZFS directory is at hand (GitHub's runners have
none): FROSTLINE_TEST_ZFS_DIR names one, else the temporary directory or the home directory is used when it is on ZFS.
The name of a dataset (device_token) has cases of their own at the end. They make a pool on a file, so they need root, the ZFS tools and
FROSTLINE_TEST_ZPOOL_DIR, a folder with 300 MB free.
MEASURED 2026-12-21: OpenZFS 2.4.1, an unprivileged incus container whose root is an idmapped ZFS dataset: all pass.
"""

from __future__ import annotations

import importlib.util
import mmap
import os
import secrets
import shutil
import subprocess
import sys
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


KIT_VERIFY = VERDICTS.parents[2] / "canon/stack/tools/kit_verify.py"


def _name(path: str | Path) -> str:
    """what a new process, as after a restart, calls the file system of PATH: the same word from both copies of device_token"""
    code = (
        "import importlib.util, os, sys\n"
        "for f in sys.argv[2:]:\n"
        "    s = importlib.util.spec_from_file_location('m', f)\n"
        "    m = importlib.util.module_from_spec(s)\n"
        "    s.loader.exec_module(m)\n"
        "    print(repr(m.device_token(os.stat(sys.argv[1]).st_dev)))\n"
    )
    done = subprocess.run(
        [sys.executable, "-B", "-c", code, str(path), str(VERDICTS), str(KIT_VERIFY)],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "FROSTLINE_STATE": tempfile.gettempdir()},
    )
    one, other = done.stdout.split()
    assert one == other, done.stdout
    return one.strip("'")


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

    def test_the_dataset_is_named_by_its_own_id(self) -> None:
        fsid = os.statvfs(self.file).f_fsid
        self.assertNotEqual(fsid, 0)
        self.assertEqual(_name(self.file), f"zfs:{fsid:x}")


POOL_DIR = os.environ.get("FROSTLINE_TEST_ZPOOL_DIR", "")


@unittest.skipUnless(
    POOL_DIR and os.geteuid() == 0 and shutil.which("zpool"),
    "needs root, the ZFS tools and a folder for a pool of its own (set FROSTLINE_TEST_ZPOOL_DIR)",
)
class NameOfADataset(unittest.TestCase):
    """A dataset keeps its name (device_token) for as long as it is that dataset, whatever its device number, and no other has it."""

    def setUp(self) -> None:
        self.top = Path(
            self.enterContext(
                tempfile.TemporaryDirectory(dir=POOL_DIR, prefix="zpool-")
            )
        )
        (self.top / "mnt").mkdir()
        self.pool = "fltest" + secrets.token_hex(4)
        with open(self.top / "disk", "wb") as disk:
            disk.truncate(256 << 20)
        self.run_(
            "zpool",
            "create",
            "-O",
            "mountpoint=none",
            self.pool,
            str(self.top / "disk"),
        )
        self.addCleanup(lambda: self.run_("zpool", "destroy", "-f", self.pool))
        self.a = self.dataset("a")
        (self.a / "d").mkdir()
        (self.a / "d/f").write_bytes(b"x" * 8192)

    def run_(self, *argv: str, stdin: bytes | None = None) -> bytes:
        return subprocess.run(
            argv, input=stdin, check=True, stdout=subprocess.PIPE
        ).stdout

    def dataset(self, name: str) -> Path:
        self.run_(
            "zfs",
            "create",
            "-o",
            f"mountpoint={self.top}/mnt/{name}",
            f"{self.pool}/{name}",
        )
        return self.top / "mnt" / name

    def test_the_device_number_moves_at_a_mount_and_the_name_and_the_tree_s_identity_stay(
        self,
    ) -> None:
        self.dataset("b")
        name, number = _name(self.a), os.stat(self.a).st_dev
        tree = V.Store(None, []).tree_identity(self.a)
        self.assertIsNotNone(tree[0])
        for each in ("a", "b"):
            self.run_("zfs", "unmount", f"{self.pool}/{each}")
        for each in ("b", "a"):  # the other one takes the number first
            self.run_("zfs", "mount", f"{self.pool}/{each}")
        self.assertNotEqual(os.stat(self.a).st_dev, number)
        self.assertEqual(_name(self.a), name)
        V._TOKENS.clear()
        self.assertEqual(V.Store(None, []).tree_identity(self.a), tree)

    def test_it_stays_over_export_and_import_a_new_name_and_a_rollback(self) -> None:
        name = _name(self.a)
        self.run_("zpool", "export", self.pool)
        new = self.pool + "x"
        self.run_("zpool", "import", "-d", str(self.top), self.pool, new)
        self.pool = new
        self.assertEqual(_name(self.a), name)
        self.run_("zfs", "rename", f"{new}/a", f"{new}/c")
        self.assertEqual(_name(self.a), name)
        self.run_("zfs", "snapshot", f"{new}/c@s")
        (self.a / "d/f").write_bytes(b"y")
        self.run_("zfs", "rollback", f"{new}/c@s")
        self.assertEqual((_name(self.a), (self.a / "d/f").stat().st_size), (name, 8192))

    def test_another_dataset_a_clone_a_snapshot_and_a_received_copy_have_names_of_their_own(
        self,
    ) -> None:
        a, mnt = f"{self.pool}/a", self.top / "mnt"
        self.dataset("b")
        self.run_("zfs", "snapshot", f"{a}@s")
        self.run_(
            "zfs",
            "clone",
            "-o",
            f"mountpoint={mnt}/clone",
            f"{a}@s",
            f"{self.pool}/clone",
        )
        stream = self.run_("zfs", "send", f"{a}@s")
        self.run_(
            "zfs",
            "receive",
            "-o",
            f"mountpoint={mnt}/copy",
            f"{self.pool}/copy",
            stdin=stream,
        )
        (mnt / "snap").mkdir()
        self.run_("mount", "-t", "zfs", f"{a}@s", str(mnt / "snap"))
        self.addCleanup(lambda: self.run_("umount", str(mnt / "snap")))
        names = {p: _name(mnt / p) for p in ("a", "b", "clone", "copy", "snap")}
        self.assertEqual(len(set(names.values())), 5, names)
        for name in names.values():
            self.assertRegex(name, r"^zfs:[1-9a-f][0-9a-f]*$")


if __name__ == "__main__":
    unittest.main()
