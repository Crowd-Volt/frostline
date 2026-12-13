"""SEC-H2: the CLI and the lab tools run unconfined, as the account, while the app may unlink, rename and symlink
anything below its write root (the run folder, with p/ and p/frames/ below it). No write, create or delete they make there may go
through a link or FIFO the app left, at the last name or at a folder above it. Each case plants what a confined app can and checks
that a canary file outside the root is untouched."""

import ast
import contextlib
import errno
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import tracemalloc
import types
import unittest
from pathlib import Path
from unittest import mock

from _scratch import GIVE_AWAY_SKIP, can_give_away, give_away, scratch_dir

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-guestwrites-"))
import frostline_core as F  # noqa: E402
import frostline_demand as DEMAND  # noqa: E402
import frostline_exec as E  # noqa: E402
import frostline_openat as OA  # noqa: E402
import frostline_record as REC  # noqa: E402
import frostline_test as FT  # noqa: E402

REPO = HERE.parents[3]
CANARY = b"# canary: the account file a guest link points at\n"


def _load(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SWEEP = _load(
    "secret_sweep_guest_writes", REPO / "canon/stack/scoreboard/tools/secret_sweep.py"
)


class GuestRoot(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.rundir = base / "demoapp-launch/r/20261210T000000Z-abcd"
        self.prefix = self.rundir / "p"
        self.frames = self.prefix / "frames"
        self.frames.mkdir(parents=True)
        self.home = base / "home"
        self.home.mkdir()
        self.canary = self.home / ".bashrc"
        self.canary.write_bytes(CANARY)

    def assert_canary(self, extra: tuple[str, ...] = ()) -> None:
        self.assertEqual(self.canary.read_bytes(), CANARY)
        self.assertEqual(sorted(os.listdir(self.home)), sorted([".bashrc", *extra]))

    def plant(self, path: Path, target: Path | None = None) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        os.symlink(self.canary if target is None else target, path)

    def swap(self, folder: Path) -> None:
        os.rename(folder, str(folder) + ".away")
        os.symlink(self.home, folder)


class Openat(GuestRoot):
    def test_write_replaces_a_link_at_the_name(self) -> None:
        self.plant(self.frames / "frostline-text-cmd-1.txt")
        OA.write_beneath(
            self.rundir, self.frames / "frostline-text-cmd-1.txt", b"tree\n"
        )
        self.assert_canary()
        self.assertEqual(
            (self.frames / "frostline-text-cmd-1.txt").read_bytes(), b"tree\n"
        )

    def test_write_and_unlink_refuse_a_swapped_folder(self) -> None:
        self.swap(self.frames)
        with self.assertRaises(OSError):
            OA.write_beneath(self.rundir, self.frames / "new.txt", b"x")
        with self.assertRaises(OSError):
            OA.unlink_beneath(self.rundir, self.frames / ".bashrc")
        self.assert_canary()

    def test_read_refuses_a_fifo_without_waiting(self) -> None:
        os.mkfifo(self.frames / "frostline-native-record")
        got = []

        def read() -> None:
            try:
                OA.read_beneath(
                    self.rundir, self.frames / "frostline-native-record", 64
                )
            except OSError as error:
                got.append(error)

        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(5)
        self.assertEqual(len(got), 1)

    def test_a_rewrite_can_keep_the_old_files_mode(self) -> None:
        """SEC-2525 N1: the scrub replaces a 0600 log with a 0600 log, whatever the umask"""
        log = self.rundir / "stderr.log"
        log.write_bytes(b"secret\n")
        log.chmod(0o600)
        old = os.umask(0o002)
        try:
            OA.write_beneath(self.rundir, log, b"<redacted>\n", chmod=0o600)
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)

    def test_a_path_outside_the_root_is_refused(self) -> None:
        with self.assertRaises(OSError):
            OA.write_beneath(self.rundir, self.home / "x", b"x")


class CliScrub(GuestRoot):
    """REV-2525 F4: the installed-kit `frostline _scrub` keeps each file's mode and leaves read-only files alone"""

    def scrub(self, *paths: Path) -> dict:
        import io
        from unittest import mock

        state = self.rundir.parents[2]
        req = '{"paths": %s, "values": ["sech2-secret"]}' % [str(p) for p in paths]
        with (
            mock.patch.object(F, "R", state),
            mock.patch.object(sys, "stdin", io.StringIO(req.replace("'", '"'))),
        ):
            return F.cmd_scrub(types.SimpleNamespace())

    def test_a_read_only_file_is_not_rewritten(self) -> None:
        log = self.rundir / "sealed.log"
        log.write_bytes(b"token sech2-secret\n")
        log.chmod(0o444)
        ino = log.stat().st_ino
        out = self.scrub(log)
        self.assertEqual(log.read_bytes(), b"token sech2-secret\n")
        self.assertEqual(log.stat().st_ino, ino)
        self.assertEqual(
            (out["files_redacted"], out["unreadable"], out["scrubbed"]), (0, 1, [])
        )

    def test_a_writable_file_keeps_its_mode(self) -> None:
        log = self.rundir / "stderr.log"
        log.write_bytes(b"token sech2-secret\n")
        log.chmod(0o600)
        out = self.scrub(log)
        self.assertEqual(log.read_bytes(), b"token <redacted>\n")
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
        self.assertEqual(out["files_redacted"], 1)


class CliWrites(GuestRoot):
    def test_forget_files_never_follows_a_swapped_frames(self) -> None:
        self.swap(self.frames)
        F.forget_files(self.frames, [".bashrc"])
        self.assert_canary()

    def test_the_guest_root_of_frames_is_the_run_folder(self) -> None:
        self.assertEqual(F.guest_root(self.frames), self.rundir)

    def test_xct_stop_never_creates_or_touches_through_a_link(self) -> None:
        self.plant(self.rundir / "xct-stop", self.home / "planted")
        FT._xct_stop(self.rundir)
        self.assert_canary()
        self.assertTrue(stat.S_ISREG(os.lstat(self.rundir / "xct-stop").st_mode))

    def test_the_native_record_switch_never_goes_through_a_link(self) -> None:
        rec = object.__new__(REC.NativeRecorder)
        rec.fr, rec.scale, rec.host = self.frames, 2, self.rundir
        self.plant(
            self.frames / (f".{REC.NATIVE_SWITCH}.{os.getpid()}")
        )  # the temp name it used to write first
        self.plant(self.frames / REC.NATIVE_SWITCH)
        rec._switch(True)
        self.assert_canary()
        self.assertTrue(stat.S_ISREG(os.lstat(self.frames / REC.NATIVE_SWITCH).st_mode))
        self.swap(self.frames)
        with self.assertRaises(OSError):
            rec._switch(True)
        self.assert_canary()

    def test_the_demand_page_is_never_made_in_a_swapped_frames(self) -> None:
        self.swap(self.frames)
        self.assertIsNone(DEMAND._create_page(self.frames, 1))
        self.assert_canary()

    def test_same_path_never_writes_through_a_swapped_lock_folder(self) -> None:
        host = self.rundir.parent / "src"
        host.mkdir()
        (self.prefix / ".frostline-exec").mkdir()
        self.swap(self.prefix / ".frostline-exec")
        with self.assertRaisesRegex(E.ExecError, "goes through a link"):
            E.SamePaths(self.prefix, [f"{host}=/Users/runner/src"]).__enter__()
        self.assert_canary()

    def test_same_path_never_rmdirs_outside_the_prefix(self) -> None:
        host = self.rundir.parent / "src"
        host.mkdir()
        outside = self.home / "empty"
        same = E.SamePaths(self.prefix, [f"{host}=/Users/runner/src"])
        with same:
            made = (
                self.prefix
                / ".frostline-exec"
                / (same._key("/Users/runner/src") + ".made")
            )
            OA.write_beneath(self.rundir, made, f'["{outside}"]'.encode())
            outside.mkdir()
        self.assertTrue(outside.is_dir())


class StockLinks(GuestRoot):
    """canary-r24 5h: the kit's prefix has tmp -> private/tmp, var -> private/var and etc -> private/etc. A --same-path below
    them goes through that exact link only; any other link on the way is refused as a link, never as "already has"."""

    def setUp(self) -> None:
        super().setUp()
        for x in E.STOCK_LINKS:
            (self.prefix / "private" / x).mkdir(parents=True)
            os.symlink(f"private/{x}", self.prefix / x)
        self.host = self.rundir.parent / "products"
        self.host.mkdir()

    def same(self, guest: str) -> "E.SamePaths":
        return E.SamePaths(self.prefix, [f"{self.host}={guest}"])

    def test_same_path_under_tmp_var_and_etc_works(self) -> None:
        for x in E.STOCK_LINKS:
            with self.subTest(x):
                guest = f"/{x}/canary-headless-X/products"
                with self.same(guest):
                    link = self.prefix / "private" / x / "canary-headless-X/products"
                    self.assertEqual(os.readlink(link), E.SYSTEM_ROOT + str(self.host))
                    self.assertEqual(os.readlink(self.prefix / x), f"private/{x}")
                self.assertEqual(os.listdir(self.prefix / "private" / x), [])
                self.assertEqual(os.readlink(self.prefix / x), f"private/{x}")
        self.assert_canary()

    def refused(self, message: str) -> None:
        with self.assertRaisesRegex(E.ExecError, message) as caught:
            self.same("/tmp/canary-headless-X/products").__enter__()
        self.assertNotIn("already has", str(caught.exception))
        self.assertEqual(os.listdir(self.prefix / "private/var"), [])
        self.assert_canary()

    def test_a_replaced_stock_link_is_refused_as_a_link(self) -> None:
        for target in (
            "private/var",
            "./private/tmp",
            "private/tmp/",
            "private",
            "private/tmp/../tmp",
            "private//tmp",
        ):
            with self.subTest(target):
                os.unlink(self.prefix / "tmp")
                os.symlink(target, self.prefix / "tmp")
                self.refused(r"goes through a link \(/tmp -> ")
                self.assertEqual(os.listdir(self.prefix / "private/tmp"), [])

    def test_private_tmp_as_a_link_is_refused(self) -> None:
        os.rmdir(self.prefix / "private/tmp")
        os.symlink("var", self.prefix / "private/tmp")
        self.refused("goes through a link")

    def test_a_deeper_link_is_refused(self) -> None:
        os.symlink("../var", self.prefix / "private/tmp/canary-headless-X")
        self.refused("goes through a link")

    def test_a_link_out_of_the_device_is_refused(self) -> None:
        for at in ("tmp", "private/tmp", "private/tmp/canary-headless-X"):
            with self.subTest(at):
                if os.path.islink(self.prefix / at) or not os.path.exists(
                    self.prefix / at
                ):
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(self.prefix / at)
                else:
                    os.rename(self.prefix / at, str(self.prefix / at) + ".away")
                os.symlink(self.home, self.prefix / at)
                self.refused("leads out of the device|goes through a link")
                os.unlink(self.prefix / at)
                if os.path.lexists(str(self.prefix / at) + ".away"):
                    os.rename(str(self.prefix / at) + ".away", self.prefix / at)
                elif at == "tmp":
                    os.symlink("private/tmp", self.prefix / "tmp")

    def test_the_descriptor_walk_refuses_without_the_path_check(self) -> None:
        """the realpath pre-check only words the refusal: with it out of the way, the walk itself refuses every link"""
        cases = (
            ("tmp", str(self.home)),
            ("tmp", "/private/tmp"),
            ("tmp", str(self.prefix / "private/tmp")),
            ("private/tmp", str(self.home)),
            ("private/tmp/canary-headless-X", str(self.home)),
        )
        with mock.patch.object(E.SamePaths, "_inside", return_value=True):
            for at, target in cases:
                with self.subTest(at=at, target=target):
                    moved = Path(str(self.prefix / at) + ".away")
                    if (self.prefix / at).is_dir() and not (
                        self.prefix / at
                    ).is_symlink():
                        os.rename(self.prefix / at, moved)
                    elif os.path.lexists(self.prefix / at):
                        os.unlink(self.prefix / at)
                    os.symlink(target, self.prefix / at)
                    self.refused("goes through a link")
                    os.unlink(self.prefix / at)
                    if os.path.lexists(moved):
                        os.rename(moved, self.prefix / at)
                    elif at == "tmp":
                        os.symlink("private/tmp", self.prefix / "tmp")

    def test_without_openat2_every_link_is_still_refused_as_a_link(self) -> None:
        with mock.patch.object(OA, "_OPENAT2", [False]):
            with self.same("/var/canary-headless-X/products"):
                self.assertTrue(
                    os.path.islink(
                        self.prefix / "private/var/canary-headless-X/products"
                    )
                )
            self.assertEqual(os.listdir(self.prefix / "private/var"), [])
            os.symlink("../var", self.prefix / "private/tmp/canary-headless-X")
            self.refused("goes through a link")
            os.unlink(self.prefix / "private/tmp/canary-headless-X")
            os.rmdir(self.prefix / "private/tmp")
            os.symlink("var", self.prefix / "private/tmp")
            self.refused("goes through a link")

    def test_var_db_belongs_to_the_runtime(self) -> None:
        for guest in ("/var/db", "/var/db/x", "/private/var/db/x"):
            with (
                self.subTest(guest),
                self.assertRaisesRegex(E.ExecError, "belongs to the runtime"),
            ):
                self.same(guest)

    def test_an_os_error_is_a_clean_refusal_and_gives_everything_back(self) -> None:
        (self.prefix / "private/tmp/f").write_bytes(b"")
        fds = len(os.listdir("/proc/self/fd"))
        both = E.SamePaths(
            self.prefix, [f"{self.host}=/tmp/a/products", f"{self.host}=/tmp/f/x"]
        )
        with self.assertRaisesRegex(E.ExecError, "--same-path /tmp/f/x: .*ENOTDIR"):
            both.__enter__()
        self.assertEqual(len(os.listdir("/proc/self/fd")), fds)
        self.assertEqual(os.listdir(self.prefix / "private/tmp"), ["f"])
        self.assert_canary()

    def test_a_made_record_never_leads_out_by_dot_dot(self) -> None:
        sibling = self.rundir / "sibling/empty"
        sibling.mkdir(parents=True)
        same = self.same("/tmp/canary-headless-X/products")
        with same:
            made = (
                self.prefix
                / ".frostline-exec"
                / (same._key("/tmp/canary-headless-X/products") + ".made")
            )
            OA.write_beneath(
                self.rundir,
                made,
                json.dumps([f"{self.prefix}/../sibling/empty"]).encode(),
            )
        self.assertTrue(sibling.is_dir())

    def fds(self) -> int:
        return len(os.listdir("/proc/self/fd"))

    def test_without_openat2_a_file_on_the_way_stays_enotdir(self) -> None:
        (self.prefix / "private/tmp/f").write_bytes(b"")
        root = os.open(self.prefix, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, root)
        with mock.patch.object(OA, "_OPENAT2", [False]):
            with self.assertRaises(NotADirectoryError):
                OA.open_beneath(root, "private/tmp/f/x", os.O_RDONLY | os.O_DIRECTORY)
            with self.assertRaises(NotADirectoryError):
                OA.open_beneath(root, "private/tmp/f", os.O_RDONLY | os.O_DIRECTORY)

    def test_a_nul_in_a_path_is_refused_before_any_open(self) -> None:
        (self.prefix / "private/tmp/keep/empty").mkdir(parents=True)
        root = os.open(self.prefix, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, root)
        for openat2 in ([], [False]):
            with (
                self.subTest(openat2=openat2),
                mock.patch.object(OA, "_OPENAT2", list(openat2)),
            ):
                with self.assertRaises(OSError) as caught:
                    OA.open_beneath(root, "private/tmp/keep\0zz/empty", os.O_RDONLY)
                self.assertEqual(caught.exception.errno, errno.EINVAL)

    def test_already_has_closes_its_lock(self) -> None:
        (self.prefix / "private/tmp/a/products").mkdir(parents=True)
        fds = self.fds()
        with self.assertRaisesRegex(E.ExecError, "already has"):
            self.same("/tmp/a/products").__enter__()
        self.assertEqual(self.fds(), fds)

    def test_a_map_refusal_closes_its_lock(self) -> None:
        maps = E.Maps(self.prefix, [self.host])
        (self.prefix / maps.items[0][1][1:]).mkdir()
        fds = self.fds()
        with self.assertRaisesRegex(E.ExecError, "already has"):
            E.Maps(self.prefix, [self.host]).__enter__()
        self.assertEqual(self.fds(), fds)

    def test_an_os_error_from_the_mutex_is_a_clean_refusal(self) -> None:
        (self.prefix / ".frostline-exec").write_bytes(b"")
        fds = self.fds()
        for taking in (
            E.Maps(self.prefix, [self.host]),
            self.same("/tmp/a/products"),
        ):
            with (
                self.subTest(type(taking).__name__),
                self.assertRaisesRegex(E.ExecError, "ENOTDIR"),
            ):
                taking.__enter__()
        self.assertEqual(self.fds(), fds)

    def write_made(self, same: "E.SamePaths", guest: str, data: bytes) -> None:
        made = self.prefix / ".frostline-exec" / (same._key(guest) + ".made")
        OA.write_beneath(self.rundir, made, data)

    def test_a_rewritten_made_record_is_refused_cleanly(self) -> None:
        guest = "/tmp/a/products"
        bad = (
            b"5",
            b"{",
            b'{"a": 1}',
            b"[5]",
            b'["\xff"]',
            json.dumps([f"{self.prefix}/private/tmp/keep\0zz"]).encode(),
        )
        for data in bad:
            with self.subTest(data=data):
                same = self.same(guest)
                (self.prefix / ".frostline-exec").mkdir(exist_ok=True)
                self.write_made(same, guest, data)
                fds = self.fds()
                with self.assertRaisesRegex(E.ExecError, "not a list of folder names"):
                    same.__enter__()
                self.assertEqual(self.fds(), fds)
                self.assertFalse(
                    os.path.lexists(self.prefix / "private/tmp/a/products")
                )
                os.unlink(
                    self.prefix / ".frostline-exec" / (same._key(guest) + ".made")
                )
        for data in bad:
            with self.subTest(at_exit=data):
                keep = self.prefix / "private/tmp/keep"
                keep.mkdir(exist_ok=True)
                fds = self.fds()
                same = self.same(guest)
                with same:
                    self.write_made(same, guest, data)
                self.assertEqual(self.fds(), fds)
                self.assertFalse(
                    os.path.lexists(self.prefix / "private/tmp/a/products")
                )
                self.assertTrue(keep.is_dir())
        self.assert_canary()

    @unittest.skipIf(os.geteuid() == 0, "root reads a mode-000 folder")
    def test_any_other_error_is_refused_with_its_errno(self) -> None:
        folder = self.prefix / "private/tmp/locked"
        folder.mkdir()
        os.chmod(folder, 0)
        self.addCleanup(os.chmod, folder, 0o755)
        with self.assertRaisesRegex(E.ExecError, "EACCES"):
            E._lexists(self.prefix, folder / "inner/products")
        with self.assertRaisesRegex(E.ExecError, "EACCES"):
            E._islink(self.prefix, folder / "inner/products")
        self.assertFalse(E._lexists(self.prefix, self.prefix / "missing/products"))
        (self.prefix / "file").write_bytes(b"")
        self.assertFalse(E._islink(self.prefix, self.prefix / "file/products"))


class NativeTake(GuestRoot):
    """SEC-2525 A1: the native take's folder is in the run folder (DisplayHost writes it from inside the guest's domain), so every
    file in it may be a link or FIFO the app put there."""

    def take(self) -> "REC.TakeDir":
        return REC.TakeDir(self.rundir / "native-rec-1-2", create=True)

    def test_the_raw_file_is_never_opened_read_write_through_a_link(self) -> None:
        td = self.take()
        os.symlink(self.canary, td.path / REC.NATIVE_RAW)
        with self.assertRaises(OSError):
            td.osopen(REC.NATIVE_RAW, os.O_RDWR)
        with self.assertRaises(OSError), td.open(REC.NATIVE_RAW, "r+b") as f:
            f.truncate(0)
        self.assertEqual(self.canary.read_bytes(), CANARY)
        self.assertFalse(td.exists(REC.NATIVE_RAW))
        with self.assertRaises(OSError):
            td.size(REC.NATIVE_RAW)

    def test_a_fifo_at_the_index_is_refused_without_waiting(self) -> None:
        td = self.take()
        os.mkfifo(td.path / REC.NATIVE_IDX)
        with self.assertRaises(OSError):
            td.open(REC.NATIVE_IDX)

    def test_a_swapped_take_folder_is_not_followed(self) -> None:
        td = REC.TakeDir(self.rundir / "native-rec-1-2")
        os.symlink(self.home, self.rundir / "native-rec-1-2")
        with self.assertRaises(OSError):
            _ = td.fd
        with self.assertRaises(OSError):
            REC.TakeDir(self.rundir / "native-rec-1-2", create=True)

    def test_a_swapped_take_parent_is_not_followed(self) -> None:
        native = self.rundir / "native"
        native.mkdir()
        REC.TakeDir(native / "native-rec-1-2", create=True).close()
        self.swap(native)
        with self.assertRaises(OSError):
            REC.TakeDir(native / "native-rec-1-3", create=True)
        with self.assertRaises(OSError):
            _ = REC.TakeDir(native / "native-rec-1-2").fd
        self.assert_canary()

    def test_the_stream_never_releases_through_a_link(self) -> None:
        td = self.take()
        os.symlink(self.canary, td.path / REC.NATIVE_RAW)
        fs = REC.FrameStream(td, self.home / "out", "fast", release=True)
        fs.w = fs.h = 1
        fs._release(0)
        self.assertEqual(self.canary.read_bytes(), CANARY)

    def test_the_take_cleanup_removes_links_not_their_targets(self) -> None:
        td = self.take()
        for name in (REC.NATIVE_RAW, REC.NATIVE_IDX, REC.NATIVE_DONE):
            os.symlink(self.canary, td.path / name)
        td.remove()
        self.assertFalse((self.rundir / "native-rec-1-2").exists())
        self.assertEqual(self.canary.read_bytes(), CANARY)

    def test_an_orphan_take_in_the_run_folder_is_removed_without_following_links(
        self,
    ) -> None:
        orphan = self.rundir / "native-rec-999999-1"
        orphan.mkdir()
        os.symlink(self.home, orphan / "inner")
        (orphan / REC.NATIVE_RAW).write_bytes(b"x" * 10)
        found = REC.native_orphans([self.home / "missing", self.rundir], remove=True)
        self.assertEqual([f["path"] for f in found], [str(orphan)])
        self.assertTrue(found[0]["removed"])
        self.assertEqual(self.canary.read_bytes(), CANARY)

    def test_a_linked_native_folder_is_neither_listed_nor_removed(self) -> None:
        outside = self.home / "native-rec-999999-1"
        outside.mkdir()
        (outside / REC.NATIVE_RAW).write_bytes(b"x" * 5000)
        base = self.rundir.parents[2]
        dn_native = base / "dn-1234abcd" / "native"
        dn_native.parent.mkdir()
        for native in (self.rundir / "native", dn_native):
            os.symlink(self.home, native)
            self.assertEqual(REC.native_orphans(native, remove=True), [])
        with mock.patch.object(F, "R", base):
            got = F.native_raw_orphans(remove=True)
        self.assertEqual((got["count"], got["bytes"]), (0, 0))
        self.assertEqual((outside / REC.NATIVE_RAW).read_bytes(), b"x" * 5000)
        self.assert_canary(("native-rec-999999-1",))

    def test_an_orphan_in_a_real_native_folder_is_still_removed(self) -> None:
        orphan = self.rundir / "native" / "native-rec-999999-1"
        orphan.mkdir(parents=True)
        (orphan / REC.NATIVE_RAW).write_bytes(b"x" * 5000)
        with mock.patch.object(F, "R", self.rundir.parents[2]):
            got = F.native_raw_orphans(remove=True)
        self.assertEqual((got["count"], got["bytes"]), (1, 5000))
        self.assertTrue(got["folders"][0]["removed"])
        self.assertFalse(orphan.exists())


CUT_DURING_CONVERT = r"""
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
os.environ["FROSTLINE_FFMPEG"] = "/nonexistent"  # the PNG route, which read the raw file mapped
import frostline_record as REC
take, out = Path(sys.argv[2]), Path(sys.argv[3])
rec = REC.NativeRecorder(take.parent, take, out, 0.25)
rec.started_ns, rec.ended_ns = 1_000_000_000, 1_250_000_000
rec.first_note, rec.motion_wait_ms = "fixture", None
encode = REC.png
def cut_then_encode(data, w, h):
    os.truncate(take / REC.NATIVE_RAW, 0)  # the guest cuts the raw file while the take converts
    return encode(data, w, h)
REC.png = cut_then_encode
rec.convert()
print(len(list((out / "frames").glob("*.png"))))
"""


class NativeTakeReads(GuestRoot):
    """the native take's index and raw file are read as guest files: one link, the folder's owner, bounded, never mapped"""

    W = H = 64

    def take(self, frames: int = 4) -> "REC.TakeDir":
        td = REC.TakeDir(self.rundir / "native-rec-1-2", create=True)
        frame = self.W * self.H * 4
        (td.path / REC.NATIVE_RAW).write_bytes(
            b"".join(bytes([i]) * frame for i in range(frames))
        )
        (td.path / REC.NATIVE_IDX).write_text(
            f"native-rec v1 w={self.W} h={self.H} scale=3\n"
            + "".join(
                f"{i + 8} {1_000_000_000 + i * 10_000_000} 0.0 0.4 0.3 1\n"
                for i in range(frames)
            )
        )
        return td

    def recorder(self, out: Path) -> "REC.NativeRecorder":
        rec = REC.NativeRecorder(self.frames, self.rundir / "native-rec-1-2", out, 0.25)
        rec.started_ns, rec.ended_ns = 1_000_000_000, 1_250_000_000
        rec.first_note, rec.motion_wait_ms = "fixture", None
        return rec

    def test_a_hard_linked_index_is_refused(self) -> None:
        td = self.take()
        os.unlink(td.path / REC.NATIVE_IDX)
        elsewhere = self.rundir / "index"
        elsewhere.write_bytes(b"native-rec v1 w=1 h=1 scale=1\n")
        os.link(elsewhere, td.path / REC.NATIVE_IDX)
        with self.assertRaisesRegex(OSError, "hard-linked"):
            td.open(REC.NATIVE_IDX)

    @unittest.skipUnless(can_give_away(), GIVE_AWAY_SKIP)
    def test_an_index_of_another_owner_is_refused(self) -> None:
        td = self.take()
        give_away(td.path / REC.NATIVE_IDX)
        with self.assertRaisesRegex(OSError, "owned by uid"):
            td.open(REC.NATIVE_IDX)

    def test_a_sparse_index_is_read_no_further_than_its_cap(self) -> None:
        td = self.take()
        os.truncate(td.path / REC.NATIVE_IDX, 256 << 20)
        out = self.home / "out"
        out.mkdir()
        tracemalloc.start()
        try:
            summ = self.recorder(out).convert()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(summ["changed_frames"], 4)
        self.assertLess(peak, 128 << 20)

    def test_an_index_naming_an_oversized_frame_is_refused(self) -> None:
        td = self.take()
        w, h = 4097, 4096  # just past the 64 MiB frame bound
        (td.path / REC.NATIVE_IDX).write_text(
            f"native-rec v1 w={w} h={h} scale=3\n1 1000000000 0.0 0.4 0.3 1\n"
        )
        os.truncate(td.path / REC.NATIVE_RAW, w * h * 4)
        out = self.home / "out"
        out.mkdir()
        tracemalloc.start()
        try:
            with (
                mock.patch.dict(os.environ, {"FROSTLINE_FFMPEG": "/nonexistent"}),
                self.assertRaises(REC.NativeUnsupported),
            ):
                self.recorder(out).convert()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 16 << 20)

    def test_a_raw_file_cut_during_the_convert_does_not_kill_it(self) -> None:
        td = self.take()
        out = self.home / "out"
        out.mkdir()
        child = subprocess.run(
            [
                sys.executable,
                "-c",
                CUT_DURING_CONVERT,
                str(HERE.parent),
                str(td.path),
                str(out),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(child.returncode, 0, child.stderr[-400:])
        self.assertEqual(child.stdout.strip(), "1")  # the frame read before the cut


class DemandPage(GuestRoot):
    """SEC-2525 follow-up: the demand page is in p/frames, which the guest can rename and replace with a link."""

    def test_the_page_is_never_written_through_a_swapped_frames_folder(self) -> None:
        self.canary.unlink()
        self.canary = self.home / DEMAND.PAGE
        self.canary.write_bytes(CANARY)
        page = self.frames / DEMAND.PAGE
        page.write_bytes(DEMAND.page_bytes(1, 0).ljust(DEMAND.PAGE_SIZE, b"\0"))
        self.swap(self.frames)
        with self.assertRaises(OSError):
            DEMAND._open_page(self.frames)
        self.assertIsNone(DEMAND._bump(self.frames, 1))
        with contextlib.suppress(OSError):
            DEMAND._release_beat(self.frames)
        self.assertEqual(self.canary.read_bytes(), CANARY)
        self.assertEqual(sorted(os.listdir(self.home)), [DEMAND.PAGE])

    def test_the_page_still_opens_in_place(self) -> None:
        page = self.frames / DEMAND.PAGE
        page.write_bytes(DEMAND.page_bytes(1, 0).ljust(DEMAND.PAGE_SIZE, b"\0"))
        os.close(DEMAND._open_page(self.frames))

    def test_a_link_at_the_page_name_is_never_written_through(self) -> None:
        # SEC-2525-delta T1: only O_NOFOLLOW refuses this one (the canary is a regular file of the account, one link)
        self.plant(self.frames / DEMAND.PAGE)
        with self.assertRaises(OSError):
            DEMAND._open_page(self.frames)
        self.assertIsNone(DEMAND._bump(self.frames, 1, served=3, recreate=True))
        self.assert_canary()

    def test_a_hard_link_at_the_page_name_is_not_the_page(self) -> None:
        # SEC-2525-delta L1: the header would be pwritten into the linked file
        os.link(self.canary, self.frames / DEMAND.PAGE)
        with self.assertRaises(OSError):
            DEMAND._open_page(self.frames)
        self.assertIsNone(DEMAND._bump(self.frames, 1, served=3, recreate=True))
        self.assert_canary()
        os.close(
            DEMAND._open_in_frames(self.frames, DEMAND.PAGE, os.O_RDONLY)
        )  # reads keep sec-h1's rules

    def test_a_shallow_frames_path_is_unwritable_not_a_crash(self) -> None:
        # SEC-2525-delta N1: was IndexError from _create_page
        for frames in ("", "frames", "/frames"):
            self.assertIsNone(DEMAND._create_page(frames, 1))
            self.assertIsNone(DEMAND._bump(frames, 1, recreate=True))
        with mock.patch.dict(os.environ):
            os.environ.pop("FROSTLINE_DEMAND", None)
            got = DEMAND.fresh_frame(
                "frames", timeout=0, sleep=lambda _s: None, ignore_lease=True
            )
        self.assertEqual(got.get("error"), "demand-page-unwritable")


class LabTools(GuestRoot):
    def test_secret_sweep_never_writes_through_its_old_temp_name(self) -> None:
        log = self.rundir / "stderr.log"
        log.write_bytes(b"password Fl-abcdefghijklmnop\n")
        self.plant(Path(f"{log}.sweep-{os.getpid()}"))
        SWEEP.sweep([str(self.rundir)], [])
        self.assert_canary()
        self.assertEqual(log.read_bytes(), b"password <redacted>\n")

    def test_secret_sweep_never_reads_or_writes_through_a_swapped_folder(self) -> None:
        (self.prefix / "logs").mkdir()
        self.swap(self.prefix / "logs")
        with self.assertRaises(OSError):
            SWEEP.read_regular(self.rundir, self.prefix / "logs" / ".bashrc", 1 << 20)
        with self.assertRaises(OSError):
            SWEEP.replace_regular(
                self.rundir,
                self.prefix / "logs" / ".bashrc",
                b"x",
                os.stat(self.canary),
            )
        self.assert_canary()

    def test_the_mdns_host_never_writes_through_a_link_in_its_output(self) -> None:
        src = (REPO / "runtime/arm-dnssd/serve.py").read_text()
        fn = next(
            n
            for n in ast.parse(src).body
            if isinstance(n, ast.FunctionDef) and n.name == "write_new"
        )
        ns: dict = {"os": os}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "serve.py", "exec"), ns)
        self.plant(
            self.rundir / ".ready.json.tmp"
        )  # the name serve.py used to write first
        self.plant(self.rundir / "result.json")
        ns["write_new"](self.rundir, "result.json", "{}\n")
        self.assert_canary()
        self.assertEqual((self.rundir / "result.json").read_text(), "{}\n")
        self.assertNotIn("'.ready.json.tmp').write_text", src)


class ExecScratch(unittest.TestCase):
    """each device keeps its own scratch: an exec's scratch is made in the device's own launch namespace (STATE/dn-*/exec/),
    never in the state's shared tmp/"""

    def test_the_scratch_is_in_the_devices_own_namespace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            prefix = state / "dn-0123abcd/p"
            prefix.mkdir(parents=True)
            first = E.exec_scratch(state, prefix, "1-2")
            second = E.exec_scratch(state, prefix, "1-2")
            for scratch in (first, second):
                self.assertEqual(scratch.parent, state / "dn-0123abcd/exec")
                self.assertEqual(stat.S_IMODE(os.lstat(scratch).st_mode), 0o700)
            self.assertNotEqual(first, second)
            self.assertEqual(
                stat.S_IMODE(os.lstat(state / "dn-0123abcd/exec").st_mode), 0o700
            )
            self.assertFalse((state / "tmp").exists())
            for bad in (
                state / "tmp/p",
                state / "dn-0123abcd/q",
                state / "x/dn-0123abcd/p",
            ):
                with self.assertRaises(E.ExecError):
                    E.exec_scratch(state, bad, "1-2")
            other = state / "dn-89abcdef"
            other.mkdir()
            (other / "exec").symlink_to(state / "dn-0123abcd/exec")
            with self.assertRaises(E.ExecError):
                E.exec_scratch(state, other / "p", "1-2")


if __name__ == "__main__":
    unittest.main()
