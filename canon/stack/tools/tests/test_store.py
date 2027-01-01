"""tenancy P2: frostline_store.py takes over a tree an account built, as root, through descriptors. Run unprivileged: the chown calls
are replaced by a recorder, everything else (the walk, the refusals, the mode changes) is real.
Run: python3 -m unittest canon/stack/tools/tests/test_store.py"""

import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import mmap
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import tracemalloc
import types
import unittest
from collections.abc import Callable, Generator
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


class AttachAtBoot(unittest.TestCase):
    """at boot one attach unit per account runs at once, and each writes /etc/frostline/store"""

    def test_a_second_accounts_attach_in_the_middle_of_the_first_fails_neither(
        self,
    ) -> None:
        with scratch() as root:
            pointer, store = root / "etc/store", root / "store"
            real_replace = os.replace
            other: list[bool] = []

            def replace(source: str, target: str) -> None:
                if (
                    not other
                ):  # the other account's unit runs between the write and the rename
                    other.append(True)
                    S.ensure_store(store)
                real_replace(source, target)

            with (
                mock.patch.object(S, "POINTER", pointer),
                mock.patch.object(S.os, "chown"),
                mock.patch.object(S.os, "replace", replace),
            ):
                S.ensure_store(store)
            self.assertEqual(other, [True])
            self.assertEqual(pointer.read_text(), f"{store}\n")
            self.assertEqual(stat.S_IMODE(pointer.stat().st_mode), 0o644)
            self.assertEqual([p.name for p in pointer.parent.iterdir()], ["store"])


class BootUnit(unittest.TestCase):
    """the boot unit runs the tool through the installed kit prefix, wherever the kit was installed"""

    def unit(self, home: str | None) -> str:
        with scratch() as root:
            pointer = root / "home"
            if home is not None:
                pointer.write_text(home)
            with mock.patch.object(S, "KIT_HOME", pointer):
                return S.unit_text(1000)

    def test_the_prefix_names_the_tool(self) -> None:
        text = self.unit("/srv/kits/frostline\n")
        self.assertIn(
            "ExecStart=/usr/bin/python3 -B /srv/kits/frostline/stack/tools/frostline_store.py attach --uid 1000 --no-unit",
            text,
        )
        self.assertNotIn("/opt/frostline", text)

    def test_attach_writes_the_unit_of_the_recorded_prefix(self) -> None:
        import inspect

        with scratch() as root:
            home = root / "home"
            home.write_text("/srv/kits/frostline\n")
            units = root / "units"
            units.mkdir()
            with (
                mock.patch.object(S, "KIT_HOME", home),
                mock.patch.object(S.subprocess, "run") as run,
            ):
                S.write_unit(1000, units)
            text = (units / (S.UNIT % 1000)).read_text()
            self.assertIn(
                "/srv/kits/frostline/stack/tools/frostline_store.py attach", text
            )
            self.assertIn(
                ["/usr/bin/systemctl", "enable", S.UNIT % 1000],
                [c.args[0] for c in run.call_args_list],
            )
        source = inspect.getsource(S.attach)
        self.assertIn(
            "write_unit(uid)", source
        )  # attach writes the unit through the one writer
        self.assertNotIn("/opt/frostline", source)

    def test_a_setup_stopped_by_hand_has_the_last_word(self) -> None:
        """Ctrl-C reaches everybody on the terminal: the store tool's own traceback stood where the setup says what to type next"""
        setup = "import time\ntry:\n    print('up', flush=True)\n    time.sleep(60)\nexcept KeyboardInterrupt:\n    time.sleep(0.3)\n    print('kept')\n    raise SystemExit(130)"
        tool = f"import sys\nsys.path.insert(0, {str(TOOLS)!r})\nimport frostline_store as S\nsys.exit(S.run_setup([sys.executable, '-c', {setup!r}], {{}}))"
        with subprocess.Popen(
            [sys.executable, "-c", tool],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as run:
            assert run.stdout is not None
            self.assertEqual(run.stdout.readline(), "up\n")
            os.killpg(run.pid, signal.SIGINT)
            out, err = run.communicate(timeout=30)
        self.assertEqual((run.returncode, out, err), (130, "kept\n", ""))

    def test_an_unversioned_kits_prefix_is_the_recorded_one(self) -> None:
        with scratch() as root:
            home = root / "home"
            home.write_text("/srv/kits/frostline\n")
            with (
                mock.patch.object(S, "KIT_HOME", home),
                mock.patch.object(S, "kit_dir", return_value=root / "plain" / "kit"),
            ):
                self.assertEqual(
                    S.kit_layout(None, None)[0], Path("/srv/kits/frostline")
                )

    def test_no_or_odd_prefix_is_refused(self) -> None:
        for home in (
            None,
            "relative/kit",
            "/opt/frostline/../x",
            "/opt//frostline",
            "/opt/frost line",
        ):
            with self.subTest(home=home), self.assertRaises(SystemExit):
                self.unit(home)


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


def inode(path: Path) -> tuple[int, int]:
    st = os.lstat(path)
    return st.st_dev, st.st_ino


ADMITTED, OLD, SPARE = "a" * 64, "b" * 64, "c" * 64
VIEW, VIEW2 = "d" * 64, "e" * 64

# a whole prune in a child with 1 GiB of address space: a read that blocks ends at the timeout, one that eats memory in MemoryError
BOUNDED_PRUNE = """
import json, os, resource, sys
from pathlib import Path
resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
sys.path.insert(0, sys.argv[1])
import frostline_store as S
S.OWNER = (os.getuid(), os.getgid())
S.mapped = lambda: (set(), set())  # the machine's other processes (a shared check box's other tests) map keys of their own
d = Path(sys.argv[2])
print(json.dumps(S.prune_published(d / "store", only=os.getuid(), states={os.getuid(): d / "state"},
                                   prefix=str(d / "frostline"), kits=str(d / "frostline-kits"), dry_run=True)))
"""


class Prune(unittest.TestCase):
    """the published caches of kits that are gone (a kit change left ~3 GB each for good)"""

    def setUp(self) -> None:
        self.d = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.uid = os.getuid()
        self.store = self.d / "store"
        self.own = self.d / f"store.a/{self.uid}/protected/dyld"
        self.stage = self.d / "store.a/.stage"
        self.state = self.d / "state"
        self.mounts = self.state / "protected/dyld"
        for folder in (self.own, self.stage, self.mounts):
            folder.mkdir(parents=True)
        for number, key in enumerate((ADMITTED, OLD, SPARE)):
            (self.own / key).mkdir()
            (self.own / key / "dyld_sim_shared_cache_arm64").write_bytes(b"x" * 8192)
            os.utime(self.own / key, ns=(number, number))
            (self.mounts / key).mkdir()
        self.kit = self.d / "frostline-kits/new"
        self.kit.mkdir(parents=True)
        (self.kit / "KIT-MANIFEST.sha256").write_text("new kit\n")
        self.kid = "manifest:" + hashlib.sha256(b"new kit\n").hexdigest()
        owner = mock.patch.object(S, "OWNER", (self.uid, os.getgid()))
        owner.start()
        self.addCleanup(owner.stop)
        real_mapped, real_listdir = S.mapped, os.listdir

        def own_mapped() -> tuple[set[str], set[tuple[int, int, int]]]:
            """what this test process maps: a shared check box's other tests map keys of their own"""
            with mock.patch.object(
                S.os,
                "listdir",
                lambda p=".": [str(os.getpid())] if p == "/proc" else real_listdir(p),
            ):
                return real_mapped()

        only_own = mock.patch.object(S, "mapped", own_mapped)
        only_own.start()
        self.addCleanup(only_own.stop)

    def record(self, doc: object) -> None:
        (self.mounts / S.KITS_FILE).write_text(json.dumps(doc))

    def prune(self, dry_run: bool = False) -> dict[str, Any]:
        kits = S.installed_kits(self.d / "frostline", self.kit.parent)
        fd = os.open(self.stage, S.DIRFLAGS)
        try:
            out = S.prune_account(self.store, self.uid, self.state, kits, fd, dry_run)
            assert out is not None
            return out
        finally:
            os.close(fd)

    def left(self) -> list[str]:
        return sorted(p.name for p in self.own.iterdir())

    def test_what_no_installed_kit_admitted_goes_with_its_mount_point(self) -> None:
        self.record(
            {self.kid: {"key": ADMITTED}, "manifest:gone": {"key": OLD, "keys": [OLD]}}
        )
        out = self.prune()
        self.assertEqual(out["removed"], [OLD, SPARE])
        self.assertEqual(self.left(), [ADMITTED])
        self.assertEqual(
            sorted(p.name for p in self.mounts.iterdir() if p.is_dir()), [ADMITTED]
        )
        self.assertEqual(list(self.stage.iterdir()), [])
        self.assertGreater(out["bytes"], 0)

    def test_every_key_an_installed_kit_admitted_stays(self) -> None:
        self.record({self.kid: {"key": ADMITTED, "keys": [ADMITTED, OLD]}})
        self.assertEqual(self.prune()["removed"], [SPARE])

    def test_what_a_broken_removal_left_can_go_too(self) -> None:
        # MEASURED 12-23: the power went while an update removed a cache; it stayed in the staging folder, and nothing named it
        self.record({self.kid: {"key": ADMITTED, "keys": [ADMITTED, OLD, SPARE]}})
        broken = self.stage / f"prune.{self.uid}.gone"
        broken.mkdir()
        (broken / "dyld_sim_shared_cache_arm64").write_bytes(b"x" * 8192)
        (self.stage / "nobody can look into it").mkdir(mode=0)

        def prune(dry_run: bool) -> tuple[object, object]:
            with (
                mock.patch.object(S, "refresh_namespace", lambda uid: None),
                mock.patch.object(S, "freed_bytes", lambda t: 10**9 * sum(map(len, t))),
            ):
                out = S.prune_published(
                    self.store,
                    states={self.uid: self.state},
                    prefix=str(self.d / "frostline"),
                    kits=str(self.kit.parent),
                    dry_run=dry_run,
                )
            return out["count"], out["gb"]

        self.assertEqual(prune(True), (2, 1.0))
        self.assertTrue(broken.is_dir())
        self.assertEqual(prune(False), (2, 1.0))
        self.assertEqual(list(self.stage.iterdir()), [])
        self.assertEqual(self.left(), sorted([ADMITTED, OLD, SPARE]))
        self.assertEqual(prune(False), (0, 0.0))

    def test_active_only_takes_the_kit_befores_cache_too(self) -> None:
        # a machine short of room: `gc --free-to`, an update that needs the room, a rollback onto a full disk
        before = self.kit.parent / "old"
        before.mkdir()
        (before / "KIT-MANIFEST.sha256").write_text("old kit\n")
        (self.kit.parent / "prev").symlink_to(before)
        (self.d / "frostline").symlink_to(self.kit)
        old = "manifest:" + hashlib.sha256(b"old kit\n").hexdigest()
        self.record({self.kid: {"key": ADMITTED}, old: {"key": OLD}})

        def removed(active_only: bool) -> list[str]:
            with (
                mock.patch.object(S, "kit_dir", lambda: before / "stack"),
                mock.patch.object(S, "refresh_namespace", lambda uid: None),
            ):
                out = S.prune_published(
                    self.store,
                    states={self.uid: self.state},
                    prefix=str(self.d / "frostline"),
                    kits=str(self.kit.parent),
                    dry_run=not active_only,
                    active_only=active_only,
                )
            return out["accounts"][0]["removed"]

        self.assertEqual(removed(False), [SPARE])
        # the active kit has admitted none yet: the newest is kept for it to carry forward, but not on a machine short of room
        self.record({old: {"key": OLD}})
        self.assertEqual(removed(False), [ADMITTED, SPARE])
        os.utime(self.own / SPARE, (2e9, 2e9))
        self.record({})
        self.assertEqual(removed(False), [ADMITTED, OLD])
        self.record({self.kid: {"key": ADMITTED}, old: {"key": OLD}})
        self.assertEqual(removed(True), [OLD, SPARE])
        self.assertEqual(self.left(), [ADMITTED])
        self.record({})
        self.assertEqual(removed(True), [ADMITTED])

    def test_a_dry_run_lists_and_changes_nothing(self) -> None:
        self.record({self.kid: {"key": ADMITTED}})
        self.assertEqual(self.prune(dry_run=True)["removed"], [OLD, SPARE])
        self.assertEqual(self.left(), [ADMITTED, OLD, SPARE])

    def test_a_leased_generation_stays(self) -> None:
        self.record({self.kid: {"key": ADMITTED}})
        lease = os.open(self.own / OLD, S.DIRFLAGS)
        self.addCleanup(os.close, lease)
        fcntl.flock(lease, fcntl.LOCK_SH)
        out = self.prune()
        self.assertEqual(out["removed"], [SPARE])
        self.assertEqual(out["kept"][OLD], "leased by a running device")

    def test_a_held_account_lock_keeps_its_caches_without_waiting(self) -> None:
        # the caller holds the store's lock for every account: the account's own lock is never waited on under it
        self.record({self.kid: {"key": ADMITTED}})
        held = os.open(self.mounts, S.DIRFLAGS)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        started = time.monotonic()
        out = self.prune()
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(out["removed"], [])
        self.assertEqual(sorted(out["kept"]), [ADMITTED, OLD, SPARE])
        self.assertIn("locked", out["kept"][OLD])
        self.assertEqual(self.left(), [ADMITTED, OLD, SPARE])
        fcntl.flock(held, fcntl.LOCK_UN)
        self.assertEqual(self.prune()["removed"], [OLD, SPARE])

    def test_a_mapped_generation_stays(self) -> None:
        self.record({self.kid: {"key": ADMITTED}})
        with open(self.own / OLD / "dyld_sim_shared_cache_arm64", "rb") as handle:
            with mmap.mmap(handle.fileno(), 0, prot=mmap.PROT_READ):
                out = self.prune()
        self.assertEqual(out["removed"], [SPARE])
        self.assertEqual(out["kept"][OLD], "mapped by a running process")

    def test_with_no_admission_by_an_installed_kit_the_newest_stays(self) -> None:
        self.record({"manifest:gone": {"key": ADMITTED}})
        self.assertEqual(self.prune()["removed"], [ADMITTED, OLD])
        self.assertEqual(self.left(), [SPARE])

    def test_a_cache_the_kit_made_itself_ends_the_wait_for_the_newest(self) -> None:
        # 12-24: after an update the new kit's first cache is the account's own, not published; the gone kit's cache and its view
        # (5.4 GB) stayed as "the newest: no installed kit has admitted one yet"
        own = self.mounts / VIEW2
        self.record({self.kid: {"key": VIEW2}})
        self.assertEqual(self.prune(dry_run=True)["removed"], [ADMITTED, OLD])
        own.mkdir()  # a mount point, or a build that is not done: no cache
        self.assertEqual(self.prune(dry_run=True)["removed"], [ADMITTED, OLD])
        (own / "receipt.json").write_text(json.dumps({"generation": {"view": VIEW}}))
        for doc, gone in (
            (
                {"manifest:gone": {"key": VIEW2}},
                [ADMITTED, OLD],
            ),  # not an installed kit's
            ({self.kid: {"key": "../dyld/" + VIEW2}}, [ADMITTED, OLD]),
            ({self.kid: {"key": SPARE, "keys": [VIEW2]}}, [ADMITTED, OLD]),
            ({self.kid: {"keys": [VIEW2]}}, [ADMITTED, OLD, SPARE]),
            ({self.kid: {"key": VIEW2}}, [ADMITTED, OLD, SPARE]),
        ):
            self.record(doc)
            self.assertEqual(self.prune(dry_run=True)["removed"], gone, doc)
        self.assertEqual(self.prune()["removed"], [ADMITTED, OLD, SPARE])
        self.assertTrue((own / "receipt.json").is_file())

    def made(self, key: str, view: str, at: float) -> None:
        """The generation `key` was built against view `view` at `at` (its receipt's mtime); its folder keeps its age."""
        folder = self.own / key
        age = folder.stat().st_mtime_ns
        receipt = folder / "receipt.json"
        receipt.write_text(json.dumps({"generation": {"view": view}}))
        os.utime(receipt, (at, at))
        os.utime(folder, ns=(age, age))

    def view(self, root: Path, view: str, built: float) -> None:
        (root / view).mkdir(parents=True, exist_ok=True)
        (root / view / "donor.json").write_text(json.dumps({"built": built}))

    def test_a_generation_whose_view_was_built_again_goes_although_admitted(
        self,
    ) -> None:
        # lab 10 12-14: the published 0339d892 (receipt 18:19) named view cef2588b, rebuilt under that key at 19:39 after the
        # store prune had removed it; the generation's 109 view-layer images had new inodes, admission had to relocate it in
        # place, a published generation never can, and every launch of the kit ran uncached
        self.record({self.kid: {"key": ADMITTED, "keys": [ADMITTED, OLD]}})
        views = self.d / f"store.a/{self.uid}/protected/views"
        self.made(ADMITTED, VIEW, 1000.0)
        self.view(views, VIEW, 2000.0)
        self.made(OLD, VIEW2, 3000.0)  # built after its view: it stays
        self.view(views, VIEW2, 2500.0)
        out = self.prune()
        self.assertEqual(out["removed"], [ADMITTED, SPARE])
        self.assertEqual(out["stale"], [ADMITTED])
        self.assertEqual(self.left(), [OLD])
        self.assertFalse((self.mounts / ADMITTED).exists())

    def test_a_view_built_again_in_the_account_state_counts_too(self) -> None:
        # the view a return to the kit rebuilt is the account's own until the next install publishes it
        self.record({self.kid: {"key": ADMITTED}})
        self.made(ADMITTED, VIEW, 1000.0)
        self.view(self.state / "protected/views", VIEW, 2000.0)
        self.assertEqual(self.prune(dry_run=True)["stale"], [ADMITTED])
        self.assertEqual(self.prune()["removed"], [ADMITTED, OLD])

    def test_a_stale_generation_is_not_kept_as_the_newest(self) -> None:
        self.record({"manifest:gone": {"key": ADMITTED}})
        self.made(SPARE, VIEW, 1000.0)
        self.view(self.state / "protected/views", VIEW, 2000.0)
        self.assertEqual(self.prune()["removed"], [ADMITTED, SPARE])
        self.assertEqual(self.left(), [OLD])

    def test_a_leased_stale_generation_stays(self) -> None:
        self.record({self.kid: {"key": ADMITTED}})
        self.made(ADMITTED, VIEW, 1000.0)
        self.view(self.state / "protected/views", VIEW, 2000.0)
        lease = os.open(self.own / ADMITTED, S.DIRFLAGS)
        self.addCleanup(os.close, lease)
        fcntl.flock(lease, fcntl.LOCK_SH)
        out = self.prune()
        self.assertEqual(out["kept"][ADMITTED], "leased by a running device")
        self.assertIn(ADMITTED, self.left())

    def test_a_linked_view_or_receipt_proves_nothing(self) -> None:
        self.record({self.kid: {"key": ADMITTED}})
        elsewhere = self.d / "elsewhere"
        self.view(elsewhere, VIEW, 2000.0)
        (self.state / "protected/views").mkdir(parents=True)
        (self.state / "protected/views" / VIEW).symlink_to(elsewhere / VIEW)
        self.made(ADMITTED, VIEW, 1000.0)
        self.assertNotIn("stale", self.prune(dry_run=True))
        (self.own / OLD / "receipt.json").symlink_to(
            self.own / ADMITTED / "receipt.json"
        )
        own = os.open(self.own, S.DIRFLAGS)
        self.addCleanup(os.close, own)
        self.assertIsNone(S.generation_view(own, OLD))
        self.assertEqual(S.generation_view(own, ADMITTED), (VIEW, 1000 * 10**9))

    def test_a_deeply_nested_donor_or_receipt_is_no_answer(self) -> None:
        # SEC-3120 F1: the account writes its state's donor.json; json.loads of a deep nest raises RecursionError, which
        # stopped the prune of every account after it
        self.record({self.kid: {"key": ADMITTED}})
        deep = b"[" * 200000 + b"]" * 200000
        (self.state / "protected/views" / VIEW).mkdir(parents=True)
        (self.state / "protected/views" / VIEW / "donor.json").write_bytes(
            deep[:900000]
        )
        self.made(ADMITTED, VIEW, 1000.0)
        (self.own / OLD / "receipt.json").write_bytes(deep[:900000])
        out = self.prune()
        self.assertNotIn("stale", out)
        self.assertEqual(out["removed"], [OLD, SPARE])

    def test_one_account_that_fails_does_not_stop_the_next(self) -> None:
        # SEC-3120 F1: the install-time prune walks every account; an error in one is its report, and the loop goes on
        self.record({self.kid: {"key": ADMITTED}})
        other = 1 if self.uid != 1 else 2
        (self.d / f"store.a/{other}/protected/dyld").mkdir(parents=True)
        real = S.prune_account

        def account(
            store: Path, uid: int, *rest: object, **more: object
        ) -> dict[str, object]:
            if uid == other:
                raise RecursionError("maximum recursion depth exceeded")
            return real(store, uid, *rest, **more)

        with (
            mock.patch.object(S, "prune_account", account),
            mock.patch.object(S, "kit_dir", lambda: self.d / "nowhere/stack"),
            mock.patch.object(S, "refresh_namespace", lambda uid: None),
        ):
            out = S.prune_published(
                self.store,
                states={self.uid: self.state, other: self.d / "other"},
                prefix=str(self.d / "frostline"),
                kits=str(self.kit.parent),
            )
        by_uid = {a["uid"]: a for a in out["accounts"]}
        self.assertIn("RecursionError", by_uid[other]["error"])
        self.assertEqual(by_uid[self.uid]["removed"], [OLD, SPARE])

    def test_a_record_that_cannot_be_read_keeps_everything(self) -> None:
        (self.mounts / S.KITS_FILE).symlink_to("/etc/hostname")
        self.assertEqual(self.prune()["removed"], [])
        self.assertEqual(self.left(), [ADMITTED, OLD, SPARE])

    def test_no_installed_kit_keeps_everything(self) -> None:
        self.record({self.kid: {"key": ADMITTED}})
        shutil.rmtree(self.kit)
        self.assertEqual(self.prune()["removed"], [])

    def planted(self, plant: Callable[[Path], None], reads_as: bytes = b"") -> None:
        """`plant` a manifest in the account's state and in a folder of KITS, then prune: it returns, and only the real kit counts.
        `reads_as` is what a reader that took the planted file would hash."""
        for home in (self.state / "kits/prev", self.kit.parent / "odd"):
            home.mkdir(parents=True)
            plant(home / "KIT-MANIFEST.sha256")
        empty = "manifest:" + hashlib.sha256(reads_as).hexdigest()
        self.record({self.kid: {"key": ADMITTED}, empty: {"key": SPARE}})
        self.assertEqual(self.bounded_removed(), [OLD, SPARE])

    def bounded_removed(self) -> list[str]:
        """The keys a dry run of the whole prune would remove, from a child bounded in time and memory."""
        child = subprocess.run(
            [sys.executable, "-B", "-c", BOUNDED_PRUNE, str(TOOLS), str(self.d)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(child.returncode, 0, child.stderr[-2000:])
        return list(json.loads(child.stdout)["accounts"][0]["removed"])

    def test_a_pipe_for_a_manifest_does_not_block(self) -> None:
        self.planted(os.mkfifo)

    def test_a_manifest_linked_to_an_endless_device_is_not_read(self) -> None:
        self.planted(lambda path: os.symlink("/dev/zero", path))

    def test_an_oversized_manifest_is_not_loaded(self) -> None:
        # sparse, and no larger than the proof needs: pr_check counts a file's length against its scratch cap, and two of
        # 2 GB failed whichever check sampled them (12-03, 12-04)
        size = 4 * S.MANIFEST_MAX

        def plant(path: Path) -> None:
            with open(path, "wb") as handle:
                handle.truncate(size)

        self.planted(plant, reads_as=bytes(size))
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        self.assertIsNone(S.manifest_bytes(self.kit.parent / "odd"))
        self.assertLess(
            tracemalloc.get_traced_memory()[1],
            2 * S.MANIFEST_MAX,
            "more of it was read than the bound",
        )

    def test_a_linked_manifest_and_one_in_the_account_state_do_not_count(self) -> None:
        own, linked = self.state / "kits/prev", self.kit.parent / "linked"
        own.mkdir(parents=True)
        linked.mkdir()
        (own / "KIT-MANIFEST.sha256").write_text("own\n")
        (self.d / "elsewhere").write_text("linked\n")
        (linked / "KIT-MANIFEST.sha256").symlink_to(self.d / "elsewhere")
        self.record(
            {
                self.kid: {"key": ADMITTED},
                "manifest:" + hashlib.sha256(b"own\n").hexdigest(): {"key": OLD},
                "manifest:" + hashlib.sha256(b"linked\n").hexdigest(): {"key": SPARE},
            }
        )
        self.assertEqual(self.bounded_removed(), [OLD, SPARE])

    def test_a_shared_file_counts_once_and_only_when_all_its_names_go(self) -> None:
        def entry(inode: int, names: int) -> types.SimpleNamespace:
            return types.SimpleNamespace(
                st_dev=1, st_ino=inode, st_nlink=names, st_blocks=8
            )

        self.assertEqual(S.freed_bytes([[entry(1, 2)]]), 0)
        self.assertEqual(
            S.freed_bytes([[entry(1, 2)], [entry(1, 2), entry(2, 1)]]), 2 * 8 * 512
        )


class PruneViews(unittest.TestCase):
    """the published resource views of kits that are gone: root's, so the account's own views gc never removed them"""

    def setUp(self) -> None:
        self.d = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.uid = os.getuid()
        self.store = self.d / "store"
        self.own = self.d / f"store.a/{self.uid}/protected/views"
        self.stage = self.d / "store.a/.stage"
        self.state = self.d / "state"
        self.points = self.state / "protected/views"
        for folder in (self.own, self.stage, self.points):
            folder.mkdir(parents=True)
        self.kits = self.d / "frostline-kits"
        self.source = {}
        for kit in ("new", "prev"):  # the two installed kits; "gone" was replaced
            view_source = self.kits / kit / S.VIEW_SOURCE
            view_source.parent.mkdir(parents=True)
            view_source.write_text(f"resource view of {kit}\n")
        for kit in ("new", "prev", "gone"):
            self.source[kit] = hashlib.sha256(
                f"resource view of {kit}\n".encode()
            ).hexdigest()
        self.key = {}
        for kit in ("new", "prev", "gone", "gone2"):
            self.key[kit] = hashlib.sha256(kit.encode()).hexdigest()
            view = self.own / self.key[kit]
            (view / "runtime-resources").mkdir(parents=True)
            (view / "runtime-resources/file").write_bytes(b"x" * 8192)
            source = self.source.get(kit, self.source["gone"])
            (view / "donor.json").write_text(
                json.dumps({"key": {"view_source": source}})
            )
            (self.points / self.key[kit]).mkdir()
        self.mounts: list[tuple[str, str, str]] = []
        for patch in (
            mock.patch.object(S, "OWNER", (self.uid, os.getgid())),
            mock.patch.object(S, "namespace_mounts", lambda uid: self.mounts),
            mock.patch.object(S, "kit_dir", lambda: self.d / "nowhere/stack"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def prune(
        self, dry_run: bool = False, pinned: frozenset[str] = frozenset()
    ) -> dict[str, Any]:
        fd = os.open(self.stage, S.DIRFLAGS)
        try:
            sources = S.kit_view_sources(
                self.d / "frostline", self.kits, self.store / "machine.json"
            )
            out = S.prune_views(
                self.store, self.uid, self.state, sources, fd, dry_run, pinned
            )
            assert out is not None
            return out
        finally:
            os.close(fd)

    def keys(self, *kits: str) -> list[str]:
        return sorted(self.key[kit] for kit in kits)

    def test_the_installed_kits_views_stay_the_rest_go_with_their_mount_points(
        self,
    ) -> None:
        out = self.prune()
        self.assertEqual(out["removed"], self.keys("gone", "gone2"))
        self.assertEqual(
            sorted(p.name for p in self.own.iterdir()), self.keys("new", "prev")
        )
        self.assertEqual(
            sorted(p.name for p in self.points.iterdir()), self.keys("new", "prev")
        )
        self.assertEqual(list(self.stage.iterdir()), [])
        self.assertEqual(out["kept"][self.key["prev"]], "an installed kit uses it")
        self.assertGreater(out["bytes"], 0)

    def test_the_view_of_an_ios_that_was_taken_off_goes_too(self) -> None:
        # the key names the runtime where an account has the store; root sees it at the store's own place
        for kit, there in (("new", True), ("prev", False)):
            name = f"cache/runtimes/ios-{kit}/RuntimeRoot"
            (self.store / "cache/runtimes").mkdir(parents=True, exist_ok=True)
            if there:
                (self.store / name).mkdir(parents=True)
            donor = self.own / self.key[kit] / "donor.json"
            key = {
                "view_source": self.source[kit],
                "runtime_root": f"{S.STATE_TARGET}/{name}",
            }
            donor.write_text(json.dumps({"key": key}))
        self.assertEqual(self.prune()["removed"], self.keys("prev", "gone", "gone2"))

    def leave_aside(self, kit: str, identity: str | None = "as built") -> Path:
        """the account's note about its view, whose record names IDENTITY"""
        record = self.own / self.key[kit] / "record.json"
        record.write_text(json.dumps({"identity": identity}))
        held = record.stat()
        note = self.points / f".aside-{self.key[kit]}.json"
        note.write_text(
            json.dumps({"record": [held.st_ino, held.st_size, held.st_mtime_ns]})
        )
        return note

    def test_a_view_that_root_finds_wrong_too_goes_and_no_other(self) -> None:
        """An account that may not remove a wrong view of its own leaves a note. The note asks for a look; root's own look decides"""
        looked: list[str] = []

        def tree_identity(view: Path) -> tuple[str, int]:
            looked.append(view.name)
            return ("as built", 1) if view.name == self.key["prev"] else ("changed", 1)

        with mock.patch.object(S, "tree_identity", tree_identity):
            self.leave_aside("prev")  # right, whatever the account says
            self.leave_aside("new")
            wrong = str(self.own / self.key["new"] / "runtime-resources")
            self.mounts = [("9", wrong, "/state/dn-0123abcd/p/runtime-resources")]
            self.assertEqual(self.prune()["removed"], self.keys("gone", "gone2"))
            self.assertEqual(looked, [self.key["prev"]])  # a mounted one stays
            self.mounts = []
            self.assertEqual(self.prune(dry_run=True)["removed"], self.keys("new"))
            self.assertTrue((self.own / self.key["new"]).is_dir())
            out = self.prune()
        self.assertEqual(out["removed"], self.keys("new"))
        self.assertGreater(out["bytes"], 0)
        self.assertEqual([p.name for p in self.own.iterdir()], self.keys("prev"))
        self.assertFalse((self.points / self.key["new"]).exists())

    def test_a_wrong_view_goes_though_a_cache_was_built_against_it(self) -> None:
        """no start takes it any more, so that cache is no reason to keep it"""
        self.leave_aside("new")
        pinned = frozenset(self.keys("new", "gone"))
        with mock.patch.object(S, "tree_identity", lambda view: ("changed", 1)):
            out = self.prune(pinned=pinned)
        self.assertEqual(out["removed"], self.keys("new", "gone2"))
        self.assertEqual(
            out["kept"][self.key["gone"]],
            "a published shared cache was built against it",
        )

    def test_what_stood_in_stays_when_the_wrong_one_is_gone(self) -> None:
        donor = {"view_source": self.source["new"], "instead_of": "9" * 64}
        (self.own / self.key["prev"] / "donor.json").write_text(
            json.dumps({"key": donor})
        )
        out = self.prune()
        self.assertEqual(out["kept"][self.key["prev"]], "an installed kit uses it")

    def test_a_note_about_another_record_or_none_asks_for_nothing(self) -> None:
        def never(view: Path) -> tuple[str, int]:
            raise AssertionError(f"root looked at {view}")

        with mock.patch.object(S, "tree_identity", never):
            self.leave_aside("new").write_text("not json")
            self.leave_aside("prev")
            record = self.own / self.key["prev"] / "record.json"
            record.write_text('{"identity": "made again"}')
            self.assertEqual(self.prune()["removed"], self.keys("gone", "gone2"))
        self.leave_aside("prev", identity=None)  # nothing to compare with
        with mock.patch.object(S, "tree_identity", lambda view: ("x", 1)):
            self.assertEqual(self.prune()["removed"], [])
        self.leave_aside("prev")
        with mock.patch.object(S, "tree_identity", lambda view: (None, 0)):
            self.assertEqual(self.prune()["removed"], [])

    def test_what_stood_in_for_a_wrong_view_goes_when_that_one_is_right_again(
        self,
    ) -> None:
        donor = {"view_source": self.source["new"], "instead_of": self.key["new"]}
        (self.own / self.key["prev"] / "donor.json").write_text(
            json.dumps({"key": donor})
        )
        note = self.leave_aside("new")
        self.mounts = [
            (
                "9",
                str(self.own / self.key["new"] / "runtime-resources"),
                "/state/dn-0123abcd/p/runtime-resources",
            )
        ]
        out = self.prune()
        self.assertEqual(out["kept"][self.key["prev"]], "an installed kit uses it")
        note.unlink()
        self.assertEqual(self.prune()["removed"], self.keys("prev"))

    def test_the_launch_and_root_read_a_note_the_same_way(self) -> None:
        source = TOOLS.parents[2] / "runtime/ui-runtime-inputs/view_cache.py"
        module = importlib.util.spec_from_file_location("view_cache_t", source)
        assert module is not None and module.loader is not None
        launch: Any = importlib.util.module_from_spec(module)
        module.loader.exec_module(launch)
        name, views = self.key["new"], self.own
        record = views / name / "record.json"
        record.write_text('{"identity": "as built"}')
        launch._leave_aside(
            views / name,
            launch._record_stamp(views / name),
            "as built",
            "other",
            "EBUSY",
        )
        fd = os.open(views, S.DIRFLAGS)
        self.addCleanup(os.close, fd)
        self.assertEqual(S.aside_now(fd, fd, name), launch._aside(views, name))
        self.assertIsNotNone(launch._aside(views, name))
        record.write_text('{"identity": "made again"}')
        self.assertIsNone(launch._aside(views, name))
        self.assertIsNone(S.aside_now(fd, fd, name))

    def test_a_view_a_launch_mounted_stays_but_the_publish_mount_keeps_nothing(
        self,
    ) -> None:
        own = str(self.own)
        self.mounts = [
            (
                "/var/lib/frostline/sr-12345678/p/runtime-resources",
                f"{own}/{self.key['gone']}/runtime-resources",
                "8:1",
            ),
            (
                f"/var/lib/frostline/protected/views/{self.key['gone2']}",
                f"{own}/{self.key['gone2']}",
                "8:1",
            ),
        ]
        out = self.prune()
        self.assertEqual(out["removed"], [self.key["gone2"]])
        self.assertEqual(out["kept"][self.key["gone"]], "mounted by a launch")

    def test_a_dry_run_lists_and_changes_nothing(self) -> None:
        self.assertEqual(
            self.prune(dry_run=True)["removed"], self.keys("gone", "gone2")
        )
        self.assertEqual(len(list(self.own.iterdir())), 4)

    def test_no_installed_kit_or_no_key_keeps_the_view(self) -> None:
        (self.own / self.key["gone"] / "donor.json").unlink()
        (self.own / self.key["gone"] / "donor.json").symlink_to(
            self.own / self.key["gone2"] / "donor.json"
        )
        self.assertEqual(self.prune(dry_run=True)["removed"], [self.key["gone2"]])
        shutil.rmtree(self.kits)
        out = self.prune()
        self.assertEqual((out["removed"], len(list(self.own.iterdir()))), ([], 4))

    def test_a_deeply_nested_view_donor_keeps_the_view(self) -> None:
        # SEC-3120: the views read takes RecursionError as an unreadable donor.json, as the readers of the stale check do
        (self.own / self.key["gone"] / "donor.json").write_bytes(b"[" * 200000)
        out = self.prune(dry_run=True)
        self.assertEqual(out["removed"], [self.key["gone2"]])
        self.assertEqual(out["kept"][self.key["gone"]], "its donor.json is unreadable")

    def test_a_view_a_published_generation_was_built_against_stays(self) -> None:
        # lab 7 12-14: the store prune removed the view of the kit that was gone and kept its generation (the newest, a carry
        # donor); the return to that kit built the view again under the same key and the generation was never admitted again
        dyld = self.d / f"store.a/{self.uid}/protected/dyld"
        for key, view in (("f" * 64, self.key["gone"]), ("9" * 64, "0" * 64)):
            (dyld / key).mkdir(parents=True)
            (dyld / key / "receipt.json").write_text(
                json.dumps({"generation": {"view": view}})
            )
        out = S.prune_published(
            self.store,
            only=self.uid,
            states={self.uid: self.state},
            prefix=str(self.d / "frostline"),
            kits=str(self.kits),
            dry_run=True,
        )
        views = out["accounts"][0]["views"]
        self.assertEqual(views["removed"], [self.key["gone2"]])
        self.assertEqual(
            views["kept"][self.key["gone"]],
            "a published shared cache was built against it",
        )

    def additions(self, kit: str, receipts: dict[str, str], runtime: str = "") -> None:
        """The lists of `kit`: {additions folder: receipt}, of the default iOS or of RUNTIME."""
        top = self.kits / kit / "derive"
        for name, receipt in receipts.items():
            folder = (top / "runtimes" / runtime if runtime else top) / name
            folder.mkdir(parents=True)
            (folder / "layout.json").write_text(json.dumps({"receipt_sha256": receipt}))

    def same_source(self, name: str, additions: object) -> str:
        """One more published view, made with the resource_view.py that both installed kits have by now, and `additions`."""
        same = "resource view of both\n"
        for kit in ("new", "prev"):
            (self.kits / kit / S.VIEW_SOURCE).write_text(same)
        key = hashlib.sha256(name.encode()).hexdigest()
        doc = {
            "view_source": hashlib.sha256(same.encode()).hexdigest(),
            "additions_receipt": additions,
        }
        (self.own / key / "runtime-resources").mkdir(parents=True)
        (self.own / key / "donor.json").write_text(json.dumps({"key": doc}))
        (self.points / key).mkdir()
        return key

    def test_kits_with_the_same_file_are_told_apart_by_their_additions(self) -> None:
        # MEASURED 12-24: 4.38.48 and the kit after it have the same resource_view.py, so the view of a kit that was gone (2.1 GB)
        # stayed after every update
        self.additions("new", {"additions": "a1", "additions-car": "a2"})
        self.additions("prev", {"additions": "b1", "additions-car": "b2"})
        self.additions("new", {"additions-glass": "c1"}, "27.9-fake")
        self.additions("prev", {"additions-glass": "d1"}, "27.9-fake")
        views = {
            name: self.same_source(name, name)
            for name in ("a2", "b2", "c1", "d1", "gone-26", "gone-27")
        }
        out = self.prune(dry_run=True)
        self.assertEqual(
            {name for name, key in views.items() if key in out["removed"]},
            {"gone-26", "gone-27"},
        )
        for name in ("a2", "b2", "c1", "d1"):  # b2 and d1: what --rollback starts on
            self.assertEqual(out["kept"][views[name]], "an installed kit uses it")
        # a phone that is still up on one of them keeps it
        root = f"{self.own}/{views['gone-26']}/runtime-resources"
        self.mounts = [
            ("/var/lib/frostline/sr-12345678/p/runtime-resources", root, "8:1")
        ]
        out = self.prune()
        self.assertEqual(out["kept"][views["gone-26"]], "mounted by a launch")
        self.assertFalse((self.own / views["gone-27"]).exists())
        self.assertTrue((self.own / views["gone-26"]).exists())
        # when the way back goes, its views go
        shutil.rmtree(self.kits / "prev")
        self.mounts = []
        out = self.prune()
        self.assertEqual(
            {name for name, key in views.items() if key in out["removed"]},
            {"b2", "d1", "gone-26"},
        )

    def test_a_tree_made_on_this_machine_is_in_no_kits_list(self) -> None:
        # the XCTest files of a person's own Xcode: every kit takes the tree that is there
        self.additions("new", {"additions": "a1"})
        self.additions("prev", {"additions": "b1"})
        xct = self.same_source("xct", "from-xcode")
        other = self.same_source("other", "from-the-xcode-before")
        ios27 = self.same_source("ios27", "made-27")
        made = {"additions-xct": {"receipt_sha256": "from-xcode"}, "icu": {}}
        opt = {"derived": {"additions-glass": {"receipt_sha256": "made-27"}}}
        machine = self.store / "machine.json"
        machine.parent.mkdir()
        machine.write_text(json.dumps({"derived": made, "runtimes": {"27.9": opt}}))
        out = self.prune(dry_run=True)
        self.assertIn(other, out["removed"])
        self.assertEqual(out["kept"][xct], "an installed kit uses it")
        self.assertEqual(out["kept"][ios27], "an installed kit uses it")
        for broken in ("{", "[]", "{}", '{"derived": {"additions": 3}}'):
            machine.write_text(
                broken
            )  # what it says cannot be told: nothing goes by it
            self.assertNotIn(other, self.prune(dry_run=True)["removed"], broken)

    def test_the_lists_that_are_made_from_a_descriptor_count(self) -> None:
        # another iOS that brings all of Apple's files has no list in the kit (frostline_runtimes.own_lists)
        import frostline_runtimes as RT

        rules = Path(RT.__file__).read_bytes()
        ios = {"status": "complete", "pins": {"font": {"sha256": "f"}}}
        for kit in ("new", "prev"):
            self.additions(kit, {"additions": kit})
            for rel in ("stack/runtimes", "stack/tools"):
                (self.kits / kit / rel).mkdir(parents=True, exist_ok=True)
            (self.kits / kit / "stack/tools/frostline_runtimes.py").write_bytes(rules)
            (self.kits / kit / "stack/runtimes/ios-27.9-fake.json").write_text(
                json.dumps(ios)
            )
        views = {
            name: self.same_source(name, name)
            for name in ("new-27", "prev-27", "gone-27", "font-27")
        }

        def lists(_d: object, home: Path) -> dict[str, dict[str, str]]:
            return {
                "font": {"receipt_sha256": "font-27"},
                "additions-glass": {"receipt_sha256": f"{home.name}-27"},
            }

        def gone() -> set[str]:
            out = self.prune(dry_run=True)
            return {name for name, key in views.items() if key in out["removed"]}

        with mock.patch.object(RT, "own_lists", lists):
            self.assertEqual(gone(), {"gone-27", "font-27"})
            theirs = self.kits / "prev/stack/tools/frostline_runtimes.py"
            theirs.write_bytes(rules + b"#\n")  # another way to make them: not told
            self.assertEqual(gone(), set())
            ios["status"] = "partial"  # set up by nobody
            (self.kits / "prev/stack/runtimes/ios-27.9-fake.json").write_text(
                json.dumps(ios)
            )
            self.assertEqual(gone(), {"prev-27", "gone-27", "font-27"})
            # nor is the way of an older kit to make lists asked for the default iOS, which has its own, or for one that is not set up
            for other in (ios | {"default": True}, ios | {"pins": {}}):
                (self.kits / "prev/stack/runtimes/ios-27.9-fake.json").write_text(
                    json.dumps(other | {"status": "complete"})
                )
                self.assertEqual(gone(), {"prev-27", "gone-27", "font-27"}, other)
            broken = self.kits / "new/stack/runtimes/ios-27.9-fake.json"
            for text in ("{", "[]", '{"pins": 3}'):
                broken.write_text(text)
                self.assertEqual(gone(), set(), text)

    def test_what_cannot_be_told_keeps_the_view(self) -> None:
        self.additions("new", {"additions": "a1"})
        view = self.same_source("view", "x")
        self.assertNotIn(view, self.prune(True)["removed"])  # "prev" has no list
        self.additions("prev", {"additions": "b1", "additions-car": "b2"})
        self.assertIn(view, self.prune(True)["removed"])
        for broken in ("{", "[]", "{}", '{"receipt_sha256": 3}', "[" * 200000):
            listed = self.kits / "prev/derive/additions/layout.json"
            listed.write_text(broken)
            self.assertNotIn(view, self.prune(True)["removed"], broken[:20])
        listed.write_text(json.dumps({"receipt_sha256": "b1"}))
        for odd in (None, 3, ["x"]):
            key = self.same_source(f"odd-{odd}", odd)
            self.assertNotIn(key, self.prune(True)["removed"])

    def test_a_key_that_is_no_key_stops_nothing(self) -> None:
        for donor in ({"key": {"view_source": ["x"]}}, {"key": "x"}, {"key": [1]}):
            (self.own / self.key["gone"] / "donor.json").write_text(json.dumps(donor))
            self.assertIn(self.key["gone2"], self.prune(dry_run=True)["removed"])

    def test_the_whole_prune_counts_views_with_the_caches(self) -> None:
        out = S.prune_published(
            self.store,
            only=self.uid,
            states={self.uid: self.state},
            prefix=str(self.d / "frostline"),
            kits=str(self.kits),
            dry_run=True,
        )
        self.assertEqual(out["count"], 2)
        self.assertEqual(
            out["accounts"][0]["views"]["removed"], self.keys("gone", "gone2")
        )
        self.assertEqual(out["accounts"][0]["removed"], [])


class LinkedKeys(unittest.TestCase):
    """A shared cache carried forward (dyld_cache.carry) is hard links to its donor's files. The update refused the donor
    ("libsystem_kernel.dylib: not one plain file of this tree (links: 2)"), removed it and failed the install."""

    def pair(self, d: Path) -> tuple[Path, Path]:
        old, new = d / "old", d / "new"
        for tree in (old, new):
            (tree / "host").mkdir(parents=True)
        (old / "host/libsystem_kernel.dylib").write_text("x")
        os.link(
            old / "host/libsystem_kernel.dylib", new / "host/libsystem_kernel.dylib"
        )
        return old, new

    def trees(self, *roots: Path) -> dict[str, Any]:
        out = {}
        for root in roots:
            fd = os.open(root, S.DIRFLAGS)
            try:
                out[root.name] = S.linked_files(fd)
            finally:
                os.close(fd)
        return out

    def test_keys_that_share_a_file_are_taken_together(self) -> None:
        with scratch() as d:
            old, new = self.pair(d)
            self.assertEqual(S.left_behind(self.trees(old, new)), set())

    def test_a_key_that_shares_with_one_that_stays_stays_too(self) -> None:
        with scratch() as d:
            old, new = self.pair(d)
            self.assertEqual(S.left_behind(self.trees(new)), {"new"})
            # and a third key linked to `new` alone follows it
            (d / "third").mkdir()
            (new / "second").write_text("y")
            os.link(new / "second", d / "third/second")
            self.assertEqual(
                S.left_behind(self.trees(new, d / "third")), {"new", "third"}
            )
            self.assertEqual(S.left_behind(self.trees(old, new, d / "third")), set())

    def take(self, *roots: Path, then: Callable[[], None] | None = None) -> list[str]:
        """lock_tree over each root with one ledger, then lock_shared; roots must be siblings. -> the keys whose files were taken."""
        ledger = S.Ledger()
        taken: list[str] = []
        rec = Recorder()
        stage = os.open(roots[0].parent, S.DIRFLAGS)
        try:
            with (
                mock.patch.object(S.os, "fchown", rec.fchown),
                mock.patch.object(S.os, "chown", rec.chown),
                mock.patch.object(S, "OWNER", (os.getuid(), os.getgid())),
            ):
                for root in roots:
                    fd = os.open(root, S.DIRFLAGS)
                    try:
                        S.lock_tree(
                            fd, os.fstat(fd).st_dev, ledger, root.name, root.name
                        )
                    finally:
                        os.close(fd)
                # nothing shared was touched while only some of its names had been seen
                self.assertFalse([c for c, _ in rec.calls if c.endswith("dylib")])
                # and no folder was opened up yet
                for path, _ in ledger.folders:
                    mode = os.lstat(path, dir_fd=stage).st_mode
                    self.assertEqual(stat.S_IMODE(mode), 0o700, path)
                if then:
                    then()
                for held in ledger.shared.values():
                    S.lock_shared(held, os.fstat(stage).st_dev, stage)
                    taken += sorted(held.keys)
        finally:
            os.close(stage)
        return taken

    def test_a_shared_file_is_taken_after_every_name_was_seen(self) -> None:
        with scratch() as d:
            old, new = self.pair(d)
            os.chmod(old / "host/libsystem_kernel.dylib", 0o666)
            self.assertEqual(self.take(old, new), ["new", "old"])
            self.assertEqual(
                stat.S_IMODE(os.lstat(new / "host/libsystem_kernel.dylib").st_mode),
                0o644,
            )

    def test_a_name_outside_the_keys_refuses_the_file_untouched(self) -> None:
        with scratch() as d:
            _, new = self.pair(d)
            os.chmod(new / "host/libsystem_kernel.dylib", 0o666)
            with self.assertRaises(S.Unsafe):
                self.take(new)
            self.assertEqual(
                stat.S_IMODE(os.lstat(new / "host/libsystem_kernel.dylib").st_mode),
                0o666,
            )

    def test_a_link_with_several_names_is_taken_only_when_all_are_in_the_keys(
        self,
    ) -> None:
        with scratch() as d:
            old, new = d / "old", d / "new"
            old.mkdir()
            new.mkdir()
            os.symlink("/etc/passwd", old / "one")
            os.link(old / "one", new / "two", follow_symlinks=False)
            self.assertEqual(self.take(old, new), ["new", "old"])
            outside = d / "outside"
            with self.assertRaises(S.Unsafe):
                self.take(
                    old,
                    new,
                    then=lambda: os.link(old / "one", outside, follow_symlinks=False),
                )

    def test_the_wait_for_a_lock_is_bounded(self) -> None:
        with scratch() as d:
            one, two = os.open(d, S.DIRFLAGS), os.open(d, S.DIRFLAGS)
            try:
                fcntl.flock(one, fcntl.LOCK_EX)
                with self.assertRaises(S.Unsafe):
                    S.lock_bounded(two, 1, "x")
                fcntl.flock(one, fcntl.LOCK_UN)
                S.lock_bounded(two, 1, "x")
            finally:
                os.close(one)
                os.close(two)

    def test_the_background_pass_lock_is_held_only_when_free(self) -> None:
        with scratch() as d:
            sfd = os.open(d, S.DIRFLAGS)
            try:
                self.assertIsNone(S.hold_background_lock(sfd))  # no pass ever ran
                (d / "frostline-agent").mkdir()
                (d / "frostline-agent/bgcache.lock").touch()
                held = S.hold_background_lock(sfd)
                assert held is not None
                self.assertIsNone(S.hold_background_lock(sfd))
                os.close(held)
            finally:
                os.close(sfd)


@unittest.skipUnless(
    os.geteuid() == 0, "needs root (publish renames into root's folders)"
)
class Publish(unittest.TestCase):
    ACCOUNT = 65534
    OLD, NEW, VIEW = "1" * 64, "2" * 64, "e" * 64

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = self.d = Path(os.path.realpath(tmp.name))
        os.chmod(d, 0o755)
        self.store, self.state = d / "store", d / "home/state"
        self.dyld = self.state / "protected/dyld"
        self.view = self.state / "protected/views" / self.VIEW
        (self.view / "runtime-resources").mkdir(parents=True)
        (self.view / "runtime-resources/f").write_text("x")
        # the donor of the old kit and the generation carried from it, as dyld_cache.carry leaves them
        (self.dyld / self.OLD / "host").mkdir(parents=True)
        (self.dyld / self.OLD / "host/libsystem_kernel.dylib").write_text("k")
        (self.dyld / self.NEW / "host").mkdir(parents=True)
        os.link(
            self.dyld / self.OLD / "host/libsystem_kernel.dylib",
            self.dyld / self.NEW / "host/libsystem_kernel.dylib",
        )
        for folder, dirs, files in os.walk(d / "home"):
            for name in [".", *dirs, *files]:
                os.chown(os.path.join(folder, name), self.ACCOUNT, self.ACCOUNT)

    def publish(
        self,
        mounts: list[tuple[str, str, str]] | None = None,
        during: Callable[[Path], None] = lambda view: None,
    ) -> tuple[int, Any]:
        args = S.argparse.Namespace(
            account="x", state=str(self.state), store=str(self.store), dry_run=False
        )
        out = io.StringIO()
        with (
            mock.patch.object(S, "POINTER", self.d / "pointer"),
            mock.patch.object(S, "namespace_mounts", lambda uid: mounts or []),
            mock.patch.object(S, "store_dir", lambda arg=None: self.store),
            mock.patch.object(S, "refresh_view_identity", during),
            mock.patch.object(S, "refresh_namespace", lambda uid: None),
            contextlib.redirect_stdout(out),
        ):
            rc = S.publish(args)
        return rc, json.loads(out.getvalue())

    def published(self, rel: str) -> Path:
        return self.d / f"store.a/{self.ACCOUNT}/{rel}"

    def test_a_carried_generation_and_its_donor_publish_together_and_stay_linked(
        self,
    ) -> None:
        rc, report = self.publish()
        self.assertEqual((rc, report["refused"], report["kept"]), (0, {}, {}))
        old = self.published(f"protected/dyld/{self.OLD}/host/libsystem_kernel.dylib")
        new = self.published(f"protected/dyld/{self.NEW}/host/libsystem_kernel.dylib")
        self.assertEqual(inode(old), inode(new))  # the cache recorded this inode
        self.assertEqual(os.stat(new).st_uid, 0)
        self.assertEqual(len(report["published"]), 3)

    def test_a_leased_generation_stays_with_every_file_sharing_one_of_its_files(
        self,
    ) -> None:
        lease = os.open(self.dyld / self.OLD, S.DIRFLAGS)  # what a running device holds
        self.addCleanup(os.close, lease)
        fcntl.flock(lease, fcntl.LOCK_SH)
        rc, report = self.publish()
        self.assertEqual((rc, report["refused"]), (0, {}))
        self.assertEqual(report["published"], ["protected/views/" + self.VIEW])
        self.assertIn("leased", report["kept"]["protected/dyld/" + self.OLD])
        self.assertIn("shares a file", report["kept"]["protected/dyld/" + self.NEW])
        for key in (self.OLD, self.NEW):
            self.assertEqual(
                os.stat(self.dyld / key / "host/libsystem_kernel.dylib").st_uid,
                self.ACCOUNT,
            )

    def test_a_file_named_outside_the_keys_keeps_its_keys_and_fails_nothing(
        self,
    ) -> None:
        outside = self.d / "home/elsewhere"
        os.link(self.dyld / self.OLD / "host/libsystem_kernel.dylib", outside)
        rc, report = self.publish()
        self.assertEqual((rc, report["refused"]), (0, {}))
        self.assertEqual(len(report["kept"]), 2)
        self.assertEqual(os.stat(outside).st_uid, self.ACCOUNT)

    def test_a_stable_root_keeps_its_key_where_it_is(self) -> None:
        want = nsd.expected_root(str(self.view), nsd.mountinfo_rows())
        device = os.stat(self.view).st_dev
        live = [
            (
                "/var/lib/frostline/sr-5386547c/p/runtime-resources",
                want + "/runtime-resources",
                f"{os.major(device)}:{os.minor(device)}",
            )
        ]
        rc, report = self.publish(live)
        self.assertEqual((rc, report["refused"]), (0, {}))
        why = report["kept"]["protected/views/" + self.VIEW]
        self.assertIn("stable simulator root sr-5386547c", why)
        self.assertTrue((self.view / "runtime-resources/f").exists())  # not renamed
        self.assertFalse(self.published("protected/views/" + self.VIEW).exists())

    def test_a_held_shared_cache_folder_keeps_the_caches_without_waiting_under_the_store_lock(
        self,
    ) -> None:
        held = os.open(self.dyld, S.DIRFLAGS)  # a carry, or a build's publication
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        store_free: list[bool] = []

        def bounded(fd: int, seconds: int, what: str) -> None:
            # any wait publish makes: is every other account's publish and prune free to go meanwhile?
            probe = os.open(S.publish_lock(self.store), os.O_RDWR)
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                store_free.append(True)
            except BlockingIOError:
                store_free.append(False)
            finally:
                os.close(probe)
            raise S.Unsafe(f"{what} stayed locked for {seconds} s")

        with mock.patch.object(S, "lock_bounded", bounded):
            rc, report = self.publish()
        self.assertEqual((rc, report["refused"]), (0, {}))
        self.assertNotIn(False, store_free)
        self.assertIn("locked", report["kept"]["protected/dyld"])
        self.assertEqual(report["published"], ["protected/views/" + self.VIEW])
        self.assertEqual(
            os.stat(self.dyld / self.OLD).st_uid, self.ACCOUNT
        )  # not moved

    def test_the_background_pass_cannot_start_while_publish_moves_keys(self) -> None:
        lock = self.state / "frostline-agent/bgcache.lock"
        lock.parent.mkdir()
        lock.touch()
        free: list[bool] = []

        def during(view: Path) -> None:
            fd = os.open(lock, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                free.append(True)
            except BlockingIOError:
                free.append(False)
            finally:
                os.close(fd)

        self.assertEqual(self.publish(during=during)[0], 0)
        self.assertEqual(free, [False])

    def test_a_state_on_another_mount_than_the_store_keeps_its_keys_and_fails_nothing(
        self,
    ) -> None:
        """a rename across mounts is EXDEV, with two devices (a store on a tmpfs) and with one (binds): the install went on to
        `publish`, which ended it with an error although every view and cache works where it is"""
        real = S.mount_id

        def mount_id(fd: int) -> str:
            away = os.readlink(f"/proc/self/fd/{fd}").startswith(str(self.state))
            return "away" if away else real(fd)

        with mock.patch.object(S, "mount_id", mount_id):
            rc, report = self.publish()
        self.assertEqual((rc, report["refused"], report["published"]), (0, {}, []))
        keys = {"protected/dyld/" + self.OLD, "protected/dyld/" + self.NEW}
        self.assertEqual(set(report["kept"]), keys | {"protected/views/" + self.VIEW})
        for key, why in report["kept"].items():
            self.assertIn("another file system or mount", why)
            self.assertEqual(os.stat(self.state / key).st_uid, self.ACCOUNT)
            self.assertFalse(self.published(key).exists())

    def test_the_mount_of_a_folder_is_the_kernels(self) -> None:
        with scratch() as d:
            for a, b, same in ((d, d, True), (d, Path("/proc"), False)):
                fds = [os.open(p, S.DIRFLAGS) for p in (a, b)]
                try:
                    self.assertEqual(S.mount_id(fds[0]) == S.mount_id(fds[1]), same)
                finally:
                    for fd in fds:
                        os.close(fd)

    def test_an_unsafe_key_is_refused_and_the_keys_that_share_nothing_with_it_publish(
        self,
    ) -> None:
        os.mkfifo(self.view / "runtime-resources/pipe")
        rc, report = self.publish()
        self.assertEqual(rc, 1)
        self.assertEqual(list(report["refused"]), ["protected/views/" + self.VIEW])
        self.assertEqual(len(report["published"]), 2)


class Unmount(unittest.TestCase):
    """REVIEW-2112 3: an idmapped bind of the store's own file system is no mount point to os.path.ismount, so `detach` said ok
    and left a removed member's views mounted."""

    def views(
        self, table: list[list[str]], rc: int = 0
    ) -> tuple[bool, list[list[str]]]:
        ran: list[list[str]] = []

        def run(argv: list[str], **_: object) -> mock.Mock:
            ran.append(argv)
            return mock.Mock(returncode=rc)

        with (
            mock.patch.object(S, "mounts_under", side_effect=table),
            mock.patch.object(S.os.path, "ismount", return_value=False),
            mock.patch.object(S.subprocess, "run", run),
        ):
            return S.unmount(Path("/nowhere/store.d/7")), ran

    def test_every_mount_at_the_view_goes(self) -> None:
        point = "/nowhere/store.d/7"
        gone, ran = self.views([[point], [point], [point + "/below"]])
        self.assertTrue(gone)
        self.assertEqual(ran, [["/usr/bin/umount", point]] * 2)

    def test_a_view_that_cannot_be_unmounted_is_said(self) -> None:
        gone, ran = self.views([["/nowhere/store.d/7"]], rc=32)
        self.assertEqual((gone, len(ran)), (False, 1))


class Detach(unittest.TestCase):
    def test_the_views_of_a_deleted_account_go_by_its_number(self) -> None:
        gone: list[Path] = []

        def unmount(view: Path) -> bool:
            gone.append(view)
            return True

        args = types.SimpleNamespace(
            uid=4123, account=None, store="/nowhere/store", for_good=False
        )
        with (
            mock.patch.object(S, "require_root"),
            mock.patch.object(S.pwd, "getpwuid", side_effect=KeyError("no such uid")),
            mock.patch.object(S, "unmount", unmount),
            contextlib.redirect_stdout(io.StringIO()) as said,
        ):
            self.assertEqual(S.detach(args), 0)
        self.assertEqual(
            gone,
            [S.view_dir(Path(args.store), 4123, own) for own in (True, False)],
        )
        self.assertTrue(json.loads(said.getvalue())["ok"])

    def test_the_folders_go_only_when_the_account_leaves(self) -> None:
        """the boot unit's stop runs `detach` too, while phones may show the view"""
        with tempfile.TemporaryDirectory() as d:
            store = Path(d, "store")
            views = [S.view_dir(store, 4123, own) for own in (False, True)]
            for view in views:
                view.mkdir(parents=True)
            other = S.view_dir(store, 4124)
            other.mkdir()

            def leave(for_good: bool, unmounted: bool = True) -> list[bool]:
                args = types.SimpleNamespace(
                    uid=4123, account=None, store=str(store), for_good=for_good
                )
                with (
                    mock.patch.object(S, "require_root"),
                    mock.patch.object(S, "unmount", return_value=unmounted),
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(io.StringIO()),
                    contextlib.suppress(SystemExit),
                ):
                    S.detach(args)
                return [view.exists() for view in views]

            self.assertEqual(leave(False), [True, True])
            self.assertEqual(leave(True, unmounted=False), [True, True])
            self.assertEqual(leave(True), [False, False])
            self.assertEqual(leave(True), [False, False], "a second time is no fault")
            self.assertTrue(other.exists())


class RootWaitsOnNothingInAView(unittest.TestCase):
    """An account's view of the store shows every store file as its own: through it the account can open (and lock) even root's
    0600 files, and lease any of them. So no lock root waits on is in the store or an account's published folder, and no view is
    mounted while file leases are on."""

    def setUp(self) -> None:
        self.d = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.store = self.d / "store"
        (self.store / "cache").mkdir(parents=True)
        self.leases = self.d / "leases-enable"
        self.leases.write_text("1\n")
        self.locks = self.d / "locks"
        self.locks.write_text("")
        for patch in (
            mock.patch.object(S, "POINTER", self.d / "etc/store"),
            mock.patch.object(S, "LEASES", self.leases),
            mock.patch.object(S, "LOCKS", self.locks),
            mock.patch.object(S, "require_root"),
            mock.patch.object(S.os, "chown"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def build(self) -> list[dict[str, str]]:
        """frostline_store.py build with the setup steps recorded, not run: the environment of each."""
        envs: list[dict[str, str]] = []

        def run(argv: list[str], env: dict[str, str]) -> int:
            envs.append(env)
            return 0

        args = types.SimpleNamespace(
            store=str(self.store), min_free_gb=0, setup_args=[], xctest_platform=None
        )
        with (
            mock.patch.object(S, "run_setup", run),
            mock.patch.object(S, "normalize"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(S.build(args), 0)
        self.assertEqual(len(envs), 2)
        return envs

    def test_the_build_refreshes_every_live_namespace(self) -> None:
        """its derive replaced machine.json: an account whose namespace keeps the old one starts no phone (0.2.0, a second account's install)"""
        import frostline_nsproto

        run_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("1002", "1001", "slots", "team.lock"):
            (run_dir / name).mkdir()
        with (
            mock.patch.object(frostline_nsproto, "RUN_DIR", str(run_dir)),
            mock.patch.object(S, "refresh_namespace") as refresh,
        ):
            self.build()
            self.assertEqual(refresh.mock_calls, [mock.call(1001), mock.call(1002)])
        with (
            mock.patch.object(frostline_nsproto, "RUN_DIR", str(run_dir / "none")),
            mock.patch.object(S, "refresh_namespace") as refresh,
        ):
            self.build()  # a first install: no service, no namespace
        refresh.assert_not_called()

    def test_a_command_that_was_cut_off_refreshes_every_live_namespace_too(
        self,
    ) -> None:
        """machine.json may be another file by then, and with the old one no account starts a phone, on any iOS"""
        second = "ios-27.2-24B8117-arm64"
        args = types.SimpleNamespace(
            store=str(self.store),
            min_free_gb=0,
            setup_args=[],
            xctest_platform=None,
            key=second,
            prefix="/opt/frostline",
        )
        for command, answers in (
            (S.build, {0: 0, 2: 2, 130: 130, 1: None}),
            (S.remove_runtime, {0: 0, 1: 1, 3: 3, 130: 130}),
        ):
            for rc, answer in answers.items():
                with (
                    self.subTest(command=command.__name__, rc=rc),
                    mock.patch.object(S, "run_setup", return_value=rc) as run,
                    mock.patch.object(S, "normalize"),
                    mock.patch.object(S, "prune_published") as prune,
                    mock.patch.object(S, "refresh_live_namespaces") as refresh,
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(io.StringIO()) as said,
                ):
                    if answer is None:  # it did not say itself why it ended
                        with self.assertRaises(SystemExit):
                            command(args)
                        self.assertIn("setup failed (rc 1)", said.getvalue())
                    else:
                        self.assertEqual(command(args), answer)
                        self.assertEqual(said.getvalue(), "")
                    self.assertEqual(refresh.call_count, 1)
                    self.assertEqual(
                        run.call_count, 2 if command is S.build and not rc else 1
                    )
                    if command is S.remove_runtime:  # the views of it go once it is off
                        self.assertEqual(
                            prune.mock_calls,
                            [mock.call(self.store, prefix="/opt/frostline")][: not rc],
                        )

    def assert_outside_every_view(self, path: Path) -> None:
        for source in (self.store, S.own_dir(self.store, os.getuid())):
            self.assertFalse(path.is_relative_to(source), f"{path} is in {source}")
        self.assertFalse(path.is_relative_to(Path(f"{self.store}.d")), path)

    def test_the_setup_and_publish_locks_are_outside_every_view(self) -> None:
        for env in self.build():
            lock = Path(env["FROSTLINE_SETUP_LOCK"])
            self.assert_outside_every_view(lock)
            self.assertEqual(stat.S_IMODE(os.lstat(lock.parent).st_mode), 0o700)
        self.assert_outside_every_view(S.publish_lock(self.store))

    def test_a_lock_held_on_the_stores_cache_does_not_stop_roots_setup(
        self,
    ) -> None:
        import frostline_setup

        (self.store / "cache/.lock").write_text("")
        env = self.build()[0]
        self.assertFalse((self.store / "cache/.lock").exists())
        # an account holds the lock file setup took in the store before: it is back (any open of it through a view) and held
        held = os.open(self.store / "cache/.lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        with mock.patch.dict(os.environ, env, clear=True):
            with frostline_setup.cache_lock(self.store / "cache"):
                # and two of root's builds still do not meet
                with self.assertRaises(frostline_setup.SetupError):
                    with frostline_setup.cache_lock(self.store / "cache"):
                        pass

    def test_the_build_runs_no_views_gc_on_the_store(self) -> None:
        # its blocking lock on the store's protected/dyld is a folder any account can open and hold
        import frostline_config
        import frostline_setup
        import frostline_views

        env = self.build()[1]
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(frostline_config, "resolve") as resolve,
            mock.patch.object(frostline_views, "gc_for") as gc_for,
        ):
            self.assertIsNone(frostline_setup.gc_views_after_derive({"done": True}))
        resolve.assert_not_called()
        gc_for.assert_not_called()

    def attach(self, report: list[dict[str, Any]] | None = None) -> list[str]:
        """frostline_store.py attach with the mounts recorded: the leases setting when each ran."""
        seen: list[str] = []

        def run(argv: list[str], **_: object) -> mock.Mock:
            seen.append(self.leases.read_text().strip())
            return mock.Mock(returncode=0)

        args = types.SimpleNamespace(
            store=str(self.store), account=None, uid=4242, no_unit=True
        )
        with (
            mock.patch.object(S, "resolve_uid", return_value=(4242, 4242)),
            mock.patch.object(S, "ensure_own"),
            mock.patch.object(S, "is_view", return_value=False),
            mock.patch.object(S, "unmount", return_value=True),
            mock.patch.object(S.subprocess, "run", run),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            S.attach(args)
        if report is not None:
            report.append(json.loads(out.getvalue()))
        return seen

    def test_no_view_is_mounted_while_leases_are_on(self) -> None:
        seen = self.attach()
        self.assertTrue(seen)
        self.assertEqual(set(seen), {"0"})

    def test_a_box_where_leases_stay_on_gets_no_view(self) -> None:
        self.leases.chmod(0o444)  # as /proc/sys is in a container that cannot change it
        with contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                self.attach()
        self.assertIn("leases-enable", err.getvalue())
        self.assertEqual(self.leases.read_text(), "1\n")

    def test_check_names_leases_that_are_on(self) -> None:
        args = types.SimpleNamespace(store=str(self.d / "empty"))
        (self.d / "empty").mkdir()
        for value, rc in (("1", 1), ("0", 0)):
            self.leases.write_text(value + "\n")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(S.check(args), rc)
            self.assertEqual(
                any("leases" in p for p in json.loads(out.getvalue())["problems"]),
                rc == 1,
            )

    def lease_line(self, path: Path, kind: str = "LEASE", pid: int = 4321) -> str:
        dev = os.stat(path).st_dev
        return (
            f"7: {kind}  ACTIVE    READ {pid} {os.major(dev):02x}:{os.minor(dev):02x}:"
            f"{os.stat(path).st_ino} 0 EOF\n"
        )

    def test_check_and_attach_name_a_lease_held_from_before_leases_went_off(
        self,
    ) -> None:
        self.leases.write_text("0\n")
        (self.store / "machine.json").write_text("{}")
        os.chmod(self.store / "machine.json", 0o644)
        other = (0xFE, 0x1)  # a lease on another file system is not the store's
        self.locks.write_text(
            "1: FLOCK  ADVISORY  WRITE 99 00:01:5 0 EOF\n"
            f"2: LEASE  ACTIVE    READ 98 {other[0]:02x}:{other[1]:02x}:7 0 EOF\n"
            + self.lease_line(self.store / "machine.json")
            + "8: -> "
            + self.lease_line(self.store / "machine.json", "DELEG", 4322)[3:]
        )
        with (
            mock.patch.object(S, "OWNER", (os.getuid(), os.getgid())),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(S.check(types.SimpleNamespace(store=str(self.store))), 1)
        problems = json.loads(out.getvalue())["problems"]
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("pid 4321 holds a lease", problems[0])
        self.assertIn("pid 4322 holds a deleg", problems[1])
        reports: list[dict[str, Any]] = []
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertTrue(self.attach(reports))  # said, and the view is still made
        self.assertIn("pid 4321", err.getvalue())
        self.assertEqual(len(reports[0]["leases_held"]), 2)
        self.locks.write_text(self.locks.read_text().splitlines()[0] + "\n")
        with (
            mock.patch.object(S, "OWNER", (os.getuid(), os.getgid())),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(S.check(types.SimpleNamespace(store=str(self.store))), 0)

    def test_check_fails_when_the_lock_list_cannot_be_read(self) -> None:
        self.leases.write_text("0\n")
        self.locks.unlink()
        with (
            mock.patch.object(S, "OWNER", (os.getuid(), os.getgid())),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(S.check(types.SimpleNamespace(store=str(self.store))), 1)
        self.assertIn("could not be read", json.loads(out.getvalue())["problems"][0])


class CheckReadable(unittest.TestCase):
    """Every account's view shows each store file as its own, root's 0600 ones too: the store keeps nothing private, and `check`
    names any store file closed to other accounts outside the kit's two pinned 0600 receipts."""

    def setUp(self) -> None:
        self.d = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.store = self.d / "store"
        for rel in ("derived/coreglyphs", "derived/extra-fonts", "cache/runtimes"):
            (self.store / rel).mkdir(parents=True)
            os.chmod(self.store / rel, 0o700)  # the derive layouts' root_mode
        for rel in sorted(S.PRIVATE_OK):
            self.write(rel, 0o600)
        self.write("cache/runtimes/seal.json", 0o644)
        leases = self.d / "leases-enable"
        leases.write_text("0\n")
        (self.d / "locks").write_text("")
        for patch in (
            mock.patch.object(S, "LEASES", leases),
            mock.patch.object(S, "LOCKS", self.d / "locks"),
            mock.patch.object(S, "OWNER", (os.getuid(), os.getgid())),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, rel: str, mode: int, root: Path | None = None) -> Path:
        path = (root or self.store) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        os.chmod(path, mode)
        return path

    def check(self) -> tuple[int, dict[str, Any]]:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = S.check(types.SimpleNamespace(store=str(self.store)))
        return rc, json.loads(out.getvalue())

    def test_the_pinned_receipts_and_world_readable_files_pass(self) -> None:
        rc, report = self.check()
        self.assertEqual((rc, report["problems"]), (0, []))

    def test_a_private_store_file_is_named(self) -> None:
        for mode in (0o600, 0o640, 0o400):
            with self.subTest(mode=oct(mode)):
                path = self.write("cache/runtimes/token", mode)
                rc, report = self.check()
                self.assertEqual(rc, 1)
                self.assertEqual(len(report["problems"]), 1)
                self.assertIn(str(path), report["problems"][0])
                self.assertIn("closed to other accounts", report["problems"][0])
                path.unlink()

    def test_a_pinned_receipt_at_another_private_mode_is_named(self) -> None:
        os.chmod(self.store / "derived/coreglyphs/receipt.json", 0o640)
        rc, report = self.check()
        self.assertEqual(rc, 1)
        self.assertIn("coreglyphs/receipt.json", report["problems"][0])

    def test_the_allowlist_name_elsewhere_is_named(self) -> None:
        self.write("cache/derived/coreglyphs/receipt.json", 0o600)
        self.assertEqual(self.check()[0], 1)

    def test_a_published_folder_keeps_its_private_modes(self) -> None:
        # <store>.a/<uid> is shown only to that account, whose own launches built it (views 0700)
        self.write("4242/protected/views/k/record.json", 0o600, Path(f"{self.store}.a"))
        self.assertEqual(self.check()[0], 0)

    def test_the_walk_stops_at_the_problem_cap(self) -> None:
        for n in range(S.PROBLEMS_MAX + 5):
            self.write(f"cache/runtimes/private-{n}", 0o600)
        rc, report = self.check()
        self.assertEqual(rc, 1)
        self.assertEqual(len(report["problems"]), S.PROBLEMS_MAX)
        self.assertTrue(report["stopped_early"])

    def test_the_allowlist_is_exactly_the_kits_private_derive_files(self) -> None:
        spec = TOOLS.parent / "derive-spec"
        private = {
            f"derived/{layout.parent.name}/{entry['p']}"
            for layout in spec.glob("*/layout.json")
            for entry in json.loads(layout.read_text())["entries"]
            if entry.get("k") == "f" and not entry["m"] & 0o004
        }
        self.assertEqual(private, set(S.PRIVATE_OK))


if __name__ == "__main__":
    unittest.main()
