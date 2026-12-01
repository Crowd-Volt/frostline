"""tenancy P2: frostline_store.py takes over a tree an account built, as root, through descriptors. Run unprivileged: the chown calls
are replaced by a recorder, everything else (the walk, the refusals, the mode changes) is real.
Run: python3 -m unittest canon/stack/tools/tests/test_store.py"""

import contextlib
import importlib.util
import io
import json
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
sys.path.insert(
    0, str(TOOLS)
)  # publish asks frostline_nsd for the account's namespace, as the installed tool does (it runs from here)
import frostline_nsd as nsd  # noqa: E402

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


class Published(unittest.TestCase):
    """ROOT-RULING-tenancy-1201 (REVIEW-tenancy-arch-1201 3, #1926 bug 2): `publish` renames an account's view into root's 0700 folder;
    a stable simulator root (or a launch) of the account's namespace that has the view mounted follows the rename and shows root's
    files, so every launch dies on EACCES. publish refuses such a key instead of a later repair of the mounts."""

    ROOTS = "30 1 8:1 / / rw,relatime shared:1 - ext4 /dev/root rw\n"

    def here(self) -> list[tuple[str, str, list[str], str]]:
        return nsd.mountinfo_rows(self.ROOTS)

    def test_a_stable_root_and_a_launch_that_show_the_key_are_named(self) -> None:
        key = "/home/u/.local/state/frostline/protected/views/" + "a" * 64
        view = key + "/runtime-resources"
        mounts = [
            ("/var/lib/frostline/sr-5386547c/p/runtime-resources", view, "8:1"),
            ("/var/lib/frostline/dn-22cde608/p/runtime-resources", view, "8:1"),
            ("/var/lib/frostline/odd", key, "8:1"),
            (
                "/var/lib/frostline/other",
                "/home/u/.local/state/frostline/protected/views/" + "b" * 64,
                "8:1",
            ),
            (
                "/var/lib/frostline/near",
                key + "x",
                "8:1",
            ),  # a folder whose name only starts like the key's
            (
                "/var/lib/frostline/dn-33333333/p/runtime-resources",
                view,
                "8:2",
            ),  # the same path on another file system
        ]
        got = S.namespace_users(key, mounts, self.here(), os.makedev(8, 1))
        self.assertEqual(
            got,
            [
                "stable simulator root sr-5386547c at /var/lib/frostline/sr-5386547c/p/runtime-resources",
                "device launch dn-22cde608 at /var/lib/frostline/dn-22cde608/p/runtime-resources",
                "mount at /var/lib/frostline/odd",
            ],
        )
        self.assertEqual(S.namespace_users(key, [], self.here(), os.makedev(8, 1)), [])

    def test_the_key_is_matched_by_its_root_in_its_file_system(self) -> None:
        rows = nsd.mountinfo_rows(
            "30 1 8:1 / / rw - ext4 /dev/root rw\n31 30 8:2 / /home rw - ext4 /dev/home rw\n"
        )
        key = "/home/u/state/protected/views/" + "c" * 64
        on_home = "/u/state/protected/views/" + "c" * 64 + "/runtime-resources"
        self.assertEqual(
            len(
                S.namespace_users(key, [("/m", on_home, "8:2")], rows, os.makedev(8, 2))
            ),
            1,
        )

    def test_an_account_without_a_namespace_has_no_users(self) -> None:
        with mock.patch.object(nsd, "holder_of", lambda uid: None):
            self.assertEqual(S.namespace_mounts(1000), [])
        with (
            mock.patch.object(
                nsd, "holder_of", lambda uid: 2**22 + 5
            ),  # a holder that ended since
        ):
            self.assertEqual(S.namespace_mounts(1000), [])

    def test_the_holders_mountinfo_is_the_source(self) -> None:
        text = "40 30 8:1 /a/b /var/lib/frostline/sr-aaaaaaaa/p/runtime-resources ro - ext4 /dev/root rw\n"
        opened: list[str] = []

        def fake_open(path: str, *args: object, **kwargs: object) -> io.StringIO:
            opened.append(path)
            return io.StringIO(text)

        with (
            mock.patch.object(nsd, "holder_of", lambda uid: 4242),
            mock.patch("builtins.open", fake_open),
        ):
            got = S.namespace_mounts(1000)
        self.assertEqual(opened, ["/proc/4242/mountinfo"])
        self.assertEqual(
            got,
            [("/var/lib/frostline/sr-aaaaaaaa/p/runtime-resources", "/a/b", "8:1")],
        )

    @unittest.skipUnless(
        os.geteuid() == 0, "needs root (publish renames into root's folders)"
    )
    def test_publish_refuses_a_key_a_stable_root_uses_and_leaves_it_where_it_is(
        self,
    ) -> None:
        with scratch() as d, mock.patch.object(S, "POINTER", d / "pointer"):
            store, state = d / "store", d / "home/state"
            key = "e" * 64
            view = state / "protected/views" / key
            (view / "runtime-resources").mkdir(parents=True)
            (view / "runtime-resources/f").write_text("x")
            (state / "protected/dyld").mkdir(parents=True)
            for path in (
                d / "home",
                d / "home/state",
                state / "protected",
                state / "protected/views",
                view,
                view / "runtime-resources",
                view / "runtime-resources/f",
                state / "protected/dyld",
            ):
                os.chown(path, 65534, 65534)
            os.chmod(d, 0o755)
            want = nsd.expected_root(str(view), nsd.mountinfo_rows())
            device = os.stat(view).st_dev
            live = [
                (
                    "/var/lib/frostline/sr-5386547c/p/runtime-resources",
                    want + "/runtime-resources",
                    f"{os.major(device)}:{os.minor(device)}",
                )
            ]
            out = io.StringIO()
            args = S.argparse.Namespace(
                account="x", state=str(state), store=str(store), dry_run=False
            )
            with (
                mock.patch.object(S, "namespace_mounts", lambda uid: live),
                mock.patch.object(S, "store_dir", lambda arg=None: store),
                contextlib.redirect_stdout(out),
            ):
                rc = S.publish(args)
            report = json.loads(out.getvalue())
            self.assertEqual(rc, 1)
            self.assertFalse(report["ok"])
            self.assertEqual(report["published"], [])
            why = report["refused"]["protected/views/" + key]
            self.assertIn("stable simulator root sr-5386547c", why)
            self.assertIn("frostline down --all", why)
            self.assertTrue((view / "runtime-resources/f").exists())  # not renamed
            self.assertFalse(
                (store.parent / "store.a/65534/protected/views" / key).exists()
            )


if __name__ == "__main__":
    unittest.main()
