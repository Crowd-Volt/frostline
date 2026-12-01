"""tenancy P2: frostline_store.py takes over a tree an account built, as root, through descriptors. Run unprivileged: the chown calls
are replaced by a recorder, everything else (the walk, the refusals, the mode changes) is real.
Run: python3 -m unittest canon/stack/tools/tests/test_store.py"""

import contextlib
import importlib.util
import os
import stat
import sys
import tempfile
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    "frostline_store_t", TOOLS / "frostline_store.py"
)
assert spec is not None and spec.loader is not None
S: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)


@contextlib.contextmanager
def scratch() -> Generator[Path]:
    with tempfile.TemporaryDirectory() as d:
        yield Path(os.path.realpath(d))


class Recorder:
    """stands in for chown: records (what, follow_symlinks) and changes nothing"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []

    def fchown(self, fd: int, uid: int, gid: int) -> None:
        self.calls.append((os.readlink(f"/proc/self/fd/{fd}"), True))

    def chown(
        self,
        path: str,
        uid: int,
        gid: int,
        *,
        dir_fd: int | None = None,
        follow_symlinks: bool = True,
    ) -> None:
        self.calls.append((path, follow_symlinks))


def lock(root: Path) -> tuple[int, Recorder]:
    rec = Recorder()
    fd = os.open(root, S.DIRFLAGS)
    try:
        with (
            mock.patch.object(S.os, "fchown", rec.fchown),
            mock.patch.object(S.os, "chown", rec.chown),
            mock.patch.object(S, "OWNER", (os.getuid(), os.getgid())),
        ):
            return S.lock_tree(fd, os.fstat(fd).st_dev), rec
    finally:
        os.close(fd)


class LockTree(unittest.TestCase):
    def test_plain_tree_is_taken_and_modes_are_cleaned(self) -> None:
        with scratch() as d:
            (d / "a").mkdir(mode=0o777)
            os.chmod(d / "a", 0o777)
            (d / "a/file").write_text("x")
            os.chmod(d / "a/file", 0o6777)
            os.symlink("/etc/passwd", d / "a/link")
            count, rec = lock(d)
            self.assertEqual(count, 4)
            self.assertEqual(stat.S_IMODE(os.lstat(d / "a").st_mode), 0o755)
            self.assertEqual(
                stat.S_IMODE(os.lstat(d / "a/file").st_mode), 0o755
            )  # no setuid, setgid, group or other write
            self.assertIn(
                ("link", False), rec.calls
            )  # the link itself, never its target
            self.assertNotIn(("/etc/passwd", True), rec.calls)

    def test_a_file_with_another_name_is_refused(self) -> None:
        with scratch() as d:
            (d / "one").write_text("x")
            os.link(d / "one", d / "two")
            with self.assertRaises(S.Unsafe):
                lock(d)

    def test_devices_sockets_and_pipes_are_refused(self) -> None:
        with scratch() as d:
            os.mkfifo(d / "pipe")
            with self.assertRaises(S.Unsafe):
                lock(d)

    def test_a_deep_tree_is_refused_not_a_crash(self) -> None:
        with scratch() as d:
            fd = os.open(d, S.DIRFLAGS)
            try:
                for _ in range(S.MAX_DEPTH + 20):
                    os.mkdir("n", dir_fd=fd)
                    nfd = os.open("n", S.DIRFLAGS, dir_fd=fd)
                    os.close(fd)
                    fd = nfd
            finally:
                os.close(fd)
            with self.assertRaises(S.Unsafe):
                lock(d)
            self.assertTrue(
                S.remove_tree(os.open(d.parent, S.DIRFLAGS), d.name) in (True, False)
            )

    def test_the_owner_changes_before_the_mode(self) -> None:
        with scratch() as d:
            (d / "f").write_text("x")
            order: list[str] = []
            real_fchmod = os.fchmod
            rec = Recorder()

            def fchown(fd: int, uid: int, gid: int) -> None:
                order.append("chown")

            def fchmod(fd: int, mode: int) -> None:
                order.append("chmod")
                real_fchmod(fd, mode)

            fd = os.open(d / "f", S.FILEFLAGS)
            try:
                with (
                    mock.patch.object(S.os, "fchown", fchown),
                    mock.patch.object(S.os, "fchmod", fchmod),
                    mock.patch.object(S, "OWNER", (os.getuid(), os.getgid())),
                ):
                    S.lock_entry(fd, os.fstat(fd).st_dev, False)
            finally:
                os.close(fd)
            self.assertEqual(order, ["chown", "chmod"])
            del rec

    def test_a_mount_inside_the_tree_is_refused(self) -> None:
        with scratch() as d:
            fd = os.open(d, S.DIRFLAGS)
            try:
                with (
                    self.assertRaises(S.Unsafe),
                    mock.patch.object(S.os, "fchown"),
                    mock.patch.object(S.os, "chown"),
                    mock.patch.object(S, "OWNER", (os.getuid(), os.getgid())),
                ):
                    S.lock_tree(fd, os.fstat(fd).st_dev + 1)
            finally:
                os.close(fd)


class OpenChain(unittest.TestCase):
    def test_a_link_in_the_path_is_refused(self) -> None:
        with scratch() as d:
            (d / "real").mkdir()
            os.symlink(d / "real", d / "link")
            self.assertEqual(
                os.fstat(S.open_chain(d / "real", os.getuid())).st_uid, os.getuid()
            )
            with self.assertRaises(S.Unsafe):
                S.open_chain(d / "link", os.getuid())

    def test_another_owner_is_refused(self) -> None:
        with scratch() as d:
            with self.assertRaises(S.Unsafe):
                S.open_chain(d, os.getuid() + 1)


class Remove(unittest.TestCase):
    def test_remove_tree_does_not_follow_links(self) -> None:
        with scratch() as d:
            (d / "keep").mkdir()
            (d / "keep/f").write_text("x")
            (d / "gone/inner").mkdir(parents=True)
            os.symlink(d / "keep", d / "gone/inner/link")
            fd = os.open(d, S.DIRFLAGS)
            try:
                S.remove_tree(fd, "gone")
            finally:
                os.close(fd)
            self.assertFalse((d / "gone").exists())
            self.assertTrue((d / "keep/f").exists())


if __name__ == "__main__":
    unittest.main()
