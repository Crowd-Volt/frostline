"""The LaunchServices system store kept in the account's cache is shared by every later launch on its runtime, so it holds nothing
an app controls: on generation 1 of a seed launch the registration helper stamps lsd's boot, waits (bounded) for a marker the host
writes, and only then registers the bundles. The host saves the store after the boot stamp, once it is stable, never once a
registration has begun (the helper's registering stamp or its ready file, before or after the copy) and never past the launcher's
first bound; it writes the marker on every path. Store files already in lsd's folder before the device starts, a later generation, a
launch that is not a seed and a launch without registration keep nothing; a cache folder left without complete.json is replaced.
Host-only; the runner module is loaded from source."""

import ast
import contextlib
import fcntl
import importlib.util
import json
import os
import tempfile
import threading
import unittest
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
RUN_PY = ROOT / "runtime/app-runner/run.py"
HELPER = ROOT / "runtime/linux-ls-register/ls_register.m"
spec = importlib.util.spec_from_file_location("provider_runner_lsd_before_app", RUN_PY)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

CANARY = b"# canary: an account file outside the run\nfailed=0\n"
STORES = (
    "System-com.apple.LaunchServices-1-v2.csstore",
    "SystemDataOnly-System-com.apple.LaunchServices-1-v2.csstore",
)
WAIT = "/frames/lsregister.ready:120:lsregister"
JOBS = "/bin/lsd|com.apple.lsd|lsd:/bin/frostline-lsregister|=|lsregister|/Volumes/SystemRoot/a.app|/Volumes/SystemRoot/t.app"


def finishes(fn: Callable[[], Any], timeout: float = 10.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result); what FN raised is raised here"""
    box: dict[str, Any] = {}

    def call() -> None:
        try:
            box["r"] = fn()
        except BaseException as e:  # a failed assertion in the thread fails the test
            box["e"] = e

    t = threading.Thread(target=call, daemon=True)
    t.start()
    t.join(timeout)
    if "e" in box:
        raise box["e"]
    return not t.is_alive(), box.get("r")


class Clock:
    """the keeper's clock: each sleep advances it; AT[t] runs once the clock reaches t (lsd or the helper writing)"""

    def __init__(self) -> None:
        self.t = 1000.0
        self.at: list[tuple[float, Callable[[], object]]] = []

    def sleep(self, s: float) -> None:
        self.t += s
        due = [f for when, f in self.at if when <= self.t]
        self.at = [(when, f) for when, f in self.at if when > self.t]
        for f in due:
            f()

    def monotonic(self) -> float:
        return self.t


class Seed(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.run_dir = base / "launch/r/20261213T000000Z-abcd"
        self.prefix = self.run_dir / "p"
        self.frames = self.prefix / "frames"
        self.lsdb = self.prefix / "shared-resources/var/db/lsd"
        self.lsdb.mkdir(parents=True)
        self.frames.mkdir()
        self.home = base / "home"
        self.home.mkdir()
        self.canary = self.home / "canary"
        self.canary.write_bytes(CANARY)
        self.cdir = base / "state/lsd-store/k"
        self.clock = Clock()

    @property
    def marker(self) -> Path:
        return self.frames / runner.LSD_SYSTEM_KEPT

    def write_store(self, extra: bytes = b"") -> None:
        for name in STORES:
            (self.lsdb / name).unlink(missing_ok=True)
            (self.lsdb / name).write_bytes(b"lsd store " + name.encode() + extra)

    def stamp(self, name: str, data: bytes = b"") -> None:
        (self.frames / name).unlink(missing_ok=True)
        (self.frames / name).write_bytes(data)

    def booted(self) -> None:
        self.stamp(runner.LSD_BOOTED)

    def record(self) -> dict[str, Any]:
        return {
            "lsd_system_store": runner.lsd_system_store_seed(
                self.prefix, self.lsdb, "k", self.cdir
            )
        }

    @contextlib.contextmanager
    def clocked(self) -> Generator[None]:
        with (
            mock.patch.object(runner.time, "sleep", self.clock.sleep),
            mock.patch.object(runner.time, "monotonic", self.clock.monotonic),
        ):
            yield

    def keep(
        self,
        record: dict[str, Any],
        t0: float | None = None,
        stop: threading.Event | None = None,
    ) -> dict[str, Any]:
        """run the keeper to its end on the clock; returns its record entry"""
        args = (
            self.prefix,
            self.lsdb,
            record,
            self.clock.t if t0 is None else t0,
            120,
            stop or threading.Event(),
        )
        with self.clocked():
            done, _ = finishes(lambda: runner.lsd_system_store_keep(*args))
        self.assertTrue(done)
        return record["lsd_system_store"]

    def assert_not_kept(self, rec: dict[str, Any], why: str) -> None:
        self.assertFalse(self.cdir.exists())
        self.assertEqual(
            list(self.cdir.parent.iterdir()) if self.cdir.parent.exists() else [], []
        )  # no temp or removed copy left
        self.assertIn(why, rec["kept"])
        self.assertTrue(rec["kept"].startswith("not kept: "))
        self.assertNotIn("saved_before_registration_ms", rec)

    def assert_marker(self, rec: dict[str, Any]) -> None:
        self.assertTrue(self.marker.is_file() and not self.marker.is_symlink())
        self.assertEqual(self.marker.read_text(), rec["kept"] + "\n")
        self.assertIn("marker_ms", rec)


class Keeper(Seed):
    def test_the_store_is_saved_after_the_boot_stamp_and_before_the_marker(
        self,
    ) -> None:
        seen: list[tuple[bool, bool]] = []
        write = runner.guest_write

        def guest_write(
            anchor: Path,
            path: Path,
            data: str,
            mode: int = 0o666,
            parents: bool = False,
        ) -> None:
            if Path(path).name == runner.LSD_SYSTEM_KEPT:
                seen.append(
                    ((self.cdir / "complete.json").is_file(), self.marker.exists())
                )
            write(anchor, path, data, mode, parents)

        record = self.record()
        self.clock.at = [
            (self.clock.t + 3, self.write_store),
            (self.clock.t + 6, self.booted),
        ]
        with mock.patch.object(runner, "guest_write", guest_write):
            rec = self.keep(record)
        self.assertEqual(seen, [(True, False)])  # saved, then the marker
        self.assertEqual(rec["kept"], "kept")
        self.assertGreaterEqual(rec["saved_before_registration_ms"], 6000)
        complete = json.loads((self.cdir / "complete.json").read_text())
        self.assertEqual(sorted(complete["files"]), sorted(STORES))
        self.assertEqual(complete["key"], "k")
        self.assertLessEqual(rec["saved_before_registration_ms"], rec["marker_ms"])
        self.assert_marker(rec)

    def test_nothing_is_saved_before_the_boot_stamp(self) -> None:
        self.write_store()
        rec = self.keep(self.record())
        self.assert_not_kept(rec, "did not boot")
        self.assert_marker(rec)

    def test_a_store_still_changing_is_saved_only_once_unchanged(self) -> None:
        record = self.record()
        self.write_store()
        self.booted()
        grow = [
            lambda n=n: (self.lsdb / STORES[0]).write_bytes(b"x" * n)
            for n in range(1, 6)
        ]
        self.clock.at = [(self.clock.t + 0.5 * (i + 1), f) for i, f in enumerate(grow)]
        rec = self.keep(record)
        self.assertEqual(rec["kept"], "kept")
        self.assertEqual((self.cdir / STORES[0]).read_bytes(), b"x" * 5)

    def test_the_keeper_refuses_once_a_registration_has_begun(self) -> None:
        for name in (runner.LSD_REGISTERING, "lsregister.ready"):
            with self.subTest(name=name):
                self.setUp()
                record = self.record()
                self.write_store()
                self.booted()
                self.stamp(name, b"failed=0\n")
                rec = self.keep(record)
                self.assert_not_kept(rec, "registered first")
                self.assert_marker(rec)

    def during_the_copy(self, happens: Callable[[], None]) -> Any:
        """HAPPENS once the first store file was copied"""
        opened, left = runner.guest_open, [happens]

        def guest_open(*a: Any, **k: Any) -> Any:
            if str(a[1]) == STORES[1] and left:
                left.pop()()
            return opened(*a, **k)

        return mock.patch.object(runner, "guest_open", guest_open)

    def test_a_registration_during_the_copy_discards_the_copy(self) -> None:
        for name in (runner.LSD_REGISTERING, "lsregister.ready"):
            with self.subTest(name=name):
                self.setUp()
                record = self.record()
                self.write_store()
                self.booted()

                def registers(name: str = name) -> None:
                    self.stamp(name, b"failed=0\n")
                    self.write_store(b" + a bundle's registration")

                with self.during_the_copy(registers):
                    rec = self.keep(record)
                self.assert_not_kept(rec, "during the copy")
                self.assert_marker(rec)

    def test_no_boot_before_the_first_bound_keeps_nothing_and_writes_the_marker(
        self,
    ) -> None:
        self.write_store()
        t0 = self.clock.t
        rec = self.keep(self.record())
        self.assert_not_kept(rec, "before the app could start")
        self.assert_marker(rec)
        self.assertLessEqual(self.clock.t - t0, 120 - runner.LSD_KEEP_MARGIN_S + 0.5)
        self.assertLess(
            self.clock.t - t0, 120
        )  # the helper is released before the launcher's retry

    def test_a_copy_that_ends_after_the_bound_never_looks_kept(self) -> None:
        self.write_store()
        self.booted()

        def slow() -> None:
            self.clock.t += 2 * runner.LSD_KEEP_MARGIN_S

        killed = mock.patch.object(runner.shutil, "rmtree", lambda *a, **k: None)
        with self.during_the_copy(slow), killed:
            rec = self.keep(
                self.record(), t0=self.clock.t - 120 + runner.LSD_KEEP_MARGIN_S + 3
            )
        self.assertFalse(
            self.cdir.exists()
        )  # a removal that never ran leaves no folder that looks kept
        self.assertIn("during the copy", rec["kept"])
        self.assert_marker(rec)

    def test_two_that_start_at_once_keep_one_store_that_stays(self) -> None:
        """each found none before it started; the one that is second leaves the first one's as it is, also under its readers' eyes"""
        self.write_store()
        self.booted()
        self.cdir.parent.mkdir(parents=True)
        real, inside, seen = runner.lsd_store_save, threading.Barrier(2, timeout=0.5), []

        def save(*a: Any, **k: Any) -> None:
            with contextlib.suppress(threading.BrokenBarrierError):
                inside.wait()  # both here at once, if anything lets them
            real(*a, **k)
            seen.append(os.stat(self.cdir).st_ino)

        records = [{"lsd_system_store": {"source": "seed", "key": "k", "cache": str(self.cdir)}} for _ in range(2)]

        def keep(record: dict[str, Any]) -> None:
            frames = self.prefix / "frames"
            assert frames.is_dir()
            runner.lsd_system_store_keep(self.prefix, self.lsdb, record, runner.time.monotonic(), 120, threading.Event())

        with mock.patch.object(runner, "lsd_store_save", save):
            both = [threading.Thread(target=keep, args=(r,), daemon=True) for r in records]
            for t in both:
                t.start()
            for t in both:
                t.join(20)
        self.assertEqual(
            sorted(r["lsd_system_store"]["kept"] for r in records),
            ["kept", "not kept: saved by another launch"],
        )
        self.assertEqual(seen, [os.stat(self.cdir).st_ino])
        self.assertEqual([p.name for p in self.cdir.parent.iterdir()], ["k"])

    def test_a_launch_that_was_stopped_with_the_stores_in_hand_holds_up_nobody(self) -> None:
        self.write_store()
        self.booted()
        self.cdir.parent.mkdir(parents=True)
        fd = os.open(self.cdir.parent, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        before = self.clock.t
        rec = self.keep(
            {"lsd_system_store": {"source": "seed", "key": "k", "cache": str(self.cdir)}}
        )
        self.assertEqual(rec["kept"], "not kept: another launch had the kept stores in hand")
        self.assertLess(self.clock.t - before, 5)
        self.assert_marker(rec)

    def test_a_folder_left_without_complete_json_is_replaced(self) -> None:
        self.cdir.mkdir(parents=True)
        (self.cdir / STORES[0]).write_bytes(b"half")
        record = self.record()
        self.write_store()
        self.booted()
        rec = self.keep(record)
        self.assertEqual(rec["kept"], "kept")
        self.assertTrue((self.cdir / "complete.json").is_file())
        self.assertEqual(
            (self.cdir / STORES[0]).read_bytes(), (self.lsdb / STORES[0]).read_bytes()
        )
        self.assertEqual([p.name for p in self.cdir.parent.iterdir()], ["k"])

    def test_a_store_kept_by_another_launch_is_left_alone(self) -> None:
        self.cdir.mkdir(parents=True)
        (self.cdir / "complete.json").write_text("{}")
        record = self.record()
        self.write_store()
        self.booted()
        rec = self.keep(record)
        self.assertIn("another launch", rec["kept"])
        self.assertEqual(sorted(p.name for p in self.cdir.iterdir()), ["complete.json"])
        self.assert_marker(rec)

    def test_a_later_generation_ends_the_keeper_without_a_save(self) -> None:
        self.write_store()
        self.booted()
        stop = threading.Event()
        stop.set()
        rec = self.keep(self.record(), stop=stop)
        self.assert_not_kept(rec, "later generation")
        self.assert_marker(rec)

    def test_a_link_fifo_or_sparse_store_file_keeps_nothing_and_the_marker_is_written(
        self,
    ) -> None:
        def link(p: Path) -> None:
            p.unlink(missing_ok=True)
            os.symlink(self.canary, p)

        def fifo(p: Path) -> None:
            p.unlink(missing_ok=True)
            os.mkfifo(p)

        def sparse(p: Path, size: int) -> None:
            p.unlink(missing_ok=True)
            with open(p, "xb") as f:
                f.truncate(size)

        plants: dict[str, Callable[[], object]] = {
            "link": lambda: link(self.lsdb / STORES[0]),
            "fifo": lambda: fifo(self.lsdb / STORES[0]),
            "sparse": lambda: sparse(self.lsdb / STORES[0], runner.LSD_STORE_CAP + 1),
        }
        for what, plant in plants.items():
            with self.subTest(what=what):
                self.setUp()
                record = (
                    self.record()
                )  # taken before the device starts: the folder is empty
                self.write_store()
                self.booted()
                plant()
                rec = self.keep(record)
                self.assert_not_kept(rec, "")
                self.assert_marker(rec)
                self.assertFalse(
                    any(
                        b"canary" in p.read_bytes()
                        for p in self.cdir.parent.rglob("*")
                        if p.is_file()
                    )
                    if self.cdir.parent.exists()
                    else False
                )

    def test_a_swapped_frames_folder_keeps_nothing(self) -> None:
        host = self.home / "host-frames"
        host.mkdir()
        (host / runner.LSD_BOOTED).write_bytes(b"")
        record = self.record()
        self.write_store()
        os.rename(self.frames, self.frames.with_name("frames.away"))
        os.symlink(host, self.frames)
        rec = self.keep(record)
        self.assert_not_kept(rec, "")
        self.assertIn("not written", rec["marker"])
        self.assertEqual(
            sorted(p.name for p in host.iterdir()), [runner.LSD_BOOTED]
        )  # nothing written through the link


class Gate(Seed):
    def test_a_seed_gives_generation_1_s_helper_the_keep_wait(self) -> None:
        record = self.record()
        for name in (runner.LSD_SYSTEM_KEPT, runner.LSD_BOOTED, runner.LSD_REGISTERING):
            self.stamp(
                name, b"stale\n"
            )  # left in the prefix: removed before the generation starts
        env = {"LINUX_DISPLAY_WAIT_READY": WAIT, "LINUX_DISPLAY_DAEMONS": JOBS}
        with mock.patch.object(runner, "lsd_system_store_keep") as keep:
            keep_s = runner.lsd_system_store_start(record, self.prefix, env)
        assert keep_s is not None
        thread, stop, daemons = keep_s
        thread.join(5)
        lsd, helper = daemons.split(":")
        self.assertEqual(lsd, JOBS.split(":")[0])
        self.assertEqual(helper, JOBS.split(":")[1] + "|--keep-wait=60")
        self.assertEqual(
            env, {"LINUX_DISPLAY_WAIT_READY": WAIT, "LINUX_DISPLAY_DAEMONS": JOBS}
        )  # the app still waits on the ready file; later generations keep the plain helper
        self.assertEqual(sorted(p.name for p in self.frames.iterdir()), [])
        (args,) = [c.args for c in keep.call_args_list]
        self.assertEqual(args[4], 120)  # the launcher's first bound
        self.assertIs(args[5], stop)

    def test_the_helper_wait_is_well_under_the_launcher_bound(self) -> None:
        self.assertLessEqual(runner.LSD_KEEP_WAIT_S, 60)
        self.assertLess(runner.LSD_KEEP_WAIT_S, 120 - runner.LSD_KEEP_MARGIN_S)

    def test_store_files_before_the_device_starts_keep_nothing(self) -> None:
        self.write_store()
        record = self.record()
        self.assertIn("before the device started", record["lsd_system_store"]["kept"])
        self.booted()
        env = {"LINUX_DISPLAY_WAIT_READY": WAIT, "LINUX_DISPLAY_DAEMONS": JOBS}
        with mock.patch.object(runner.threading, "Thread") as thread:
            self.assertIsNone(runner.lsd_system_store_start(record, self.prefix, env))
        thread.assert_not_called()
        self.assertFalse(self.cdir.exists())
        self.assertFalse(self.marker.exists())

    def start(self, record: dict[str, Any]) -> tuple[object, mock.MagicMock]:
        env = {"LINUX_DISPLAY_WAIT_READY": WAIT, "LINUX_DISPLAY_DAEMONS": JOBS}
        with mock.patch.object(runner.threading, "Thread") as thread:
            out = runner.lsd_system_store_start(record, self.prefix, env)
        return out, thread

    def test_a_seed_with_saved_app_data_restored_keeps_nothing(self) -> None:
        for restore in ("restored", "skipped"):
            with self.subTest(restore=restore):
                record = self.record()  # the folder was empty before the device started
                record["app_data"] = {"store": "s", "restore": restore, "files": 1}
                out, thread = self.start(record)
                self.assertIsNone(out)
                thread.assert_not_called()
                self.assertIn(
                    "saved app data was restored", record["lsd_system_store"]["kept"]
                )
        record = self.record()
        record["app_data"] = {"store": "s", "restore": "none saved", "files": 0}
        out, thread = self.start(record)
        self.assertIsNotNone(out)  # nothing saved: the store is kept as before
        thread.assert_called_once()

    def test_a_name_in_lsds_folder_at_generation_1_keeps_nothing(self) -> None:
        for what in ("store file", "other file", "folder", "link", "swapped folder"):
            with self.subTest(what=what):
                self.setUp()
                record = self.record()
                self.assertNotIn("kept", record["lsd_system_store"])
                if what == "store file":
                    self.write_store()
                elif what == "other file":
                    (self.lsdb / "notes").write_bytes(b"x")
                elif what == "folder":
                    (self.lsdb / "d").mkdir()
                elif what == "link":
                    os.symlink(self.canary, self.lsdb / "l")
                else:
                    os.rmdir(self.lsdb)
                    os.symlink(self.home, self.lsdb)
                out, thread = self.start(record)
                self.assertIsNone(out)
                thread.assert_not_called()
                self.assertIn(
                    "lsd's folder held files", record["lsd_system_store"]["kept"]
                )
                self.assertFalse(self.marker.exists())

    def test_a_launch_that_is_not_a_seed_starts_no_keeper(self) -> None:
        self.write_store()
        self.booted()
        env = {"LINUX_DISPLAY_WAIT_READY": WAIT, "LINUX_DISPLAY_DAEMONS": JOBS}
        for rec in ({"source": "cache", "key": "k"}, {}):
            with (
                self.subTest(rec=rec),
                mock.patch.object(runner.threading, "Thread") as thread,
            ):
                record = {"lsd_system_store": dict(rec)} if rec else {}
                self.assertIsNone(
                    runner.lsd_system_store_start(record, self.prefix, env)
                )
                thread.assert_not_called()
                self.assertEqual(record.get("lsd_system_store", {}), rec)
        self.assertFalse(self.cdir.exists())

    def test_a_seed_without_registration_keeps_nothing(self) -> None:
        for env in (
            {},
            {
                "LINUX_DISPLAY_WAIT_READY": "/frames/other.ready:30",
                "LINUX_DISPLAY_DAEMONS": JOBS,
            },
            {
                "LINUX_DISPLAY_WAIT_READY": WAIT,
                "LINUX_DISPLAY_DAEMONS": JOBS.split(":")[0],
            },
        ):
            with (
                self.subTest(env=env),
                mock.patch.object(runner.threading, "Thread") as thread,
            ):
                record = self.record()
                self.assertIsNone(
                    runner.lsd_system_store_start(record, self.prefix, env)
                )
                thread.assert_not_called()
                self.assertIn("no registration", record["lsd_system_store"]["kept"])

    def test_the_store_key_schema_is_4(self) -> None:
        text = RUN_PY.read_text()
        self.assertIn("'schema': 'lsd-system-store/4'", text)
        self.assertNotIn("lsd-system-store/3'", text)


class Helper(unittest.TestCase):
    """the registration helper (built on the lab, read here): with --keep-wait it stamps lsd's boot after its first record lookup,
    waits for the marker at most its bound, stamps the registration, and only then registers any bundle"""

    def test_the_helper_registers_only_after_the_marker_wait(self) -> None:
        text = HELPER.read_text()
        main = text[text.index("int main(") :]
        order = [
            "initWithBundleIdentifier:bid allowPlaceholder:YES",  # the first lookup: lsd has booted
            '"/frames/lsd-booted"',
            'access("/frames/lsd-system.kept", F_OK)',
            '"/frames/lsd-registering"',
            "keep-wait marker=%d waited_ms=%d",
            "registerApplicationDictionary:d",
            '"/frames/lsregister.ready"',
        ]
        at = [main.index(s) for s in order]
        self.assertEqual(at, sorted(at))
        self.assertIn(
            "keep_wait * 10", main
        )  # bounded: tenths of a second up to the flag's seconds
        self.assertIn("keep_wait > 60", main)  # and never past 60 s
        self.assertIn('"--keep-wait=", 12', main)
        self.assertEqual(
            runner.LSD_SYSTEM_KEPT, "lsd-system.kept"
        )  # the names the helper uses
        self.assertEqual(
            (runner.LSD_BOOTED, runner.LSD_REGISTERING),
            ("lsd-booted", "lsd-registering"),
        )

    def test_a_failed_registering_stamp_registers_nothing(self) -> None:
        text = HELPER.read_text()
        main = text[text.index("int main(") :]
        stamp = main.index('fopen("/frames/lsd-registering", "w")')
        line = main[stamp : main.index("\n", stamp)]
        self.assertIn("if (r) fclose(r); else no_register = errno", line)
        skip = main.index("if (no_register) {")
        body = main[skip : main.index("\n", skip)]
        self.assertIn("frostline-lsregister registering-stamp-failed", body)
        self.assertIn("failed++; continue; }", body)
        at = [
            stamp,
            skip,
            main.index("registerApplication:[NSURL"),
            main.index("registerApplicationDictionary:d"),
            main.index(
                '"/frames/lsregister.ready"'
            ),  # still written: the app's wait ends
        ]
        self.assertEqual(at, sorted(at))


class Generations(unittest.TestCase):
    """--keep-wait is generation 1's only: a later generation of the device host (or a new DisplayHost) runs the plain helper"""

    def generations(self) -> ast.FunctionDef:
        tree = ast.parse(RUN_PY.read_text())
        (fn,) = [
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_generations"
        ]
        return fn

    def test_the_keep_wait_is_given_to_generation_1_only(self) -> None:
        fn = self.generations()
        parents = {
            child: node for node in ast.walk(fn) for child in ast.iter_child_nodes(node)
        }
        uses = [
            n
            for n in ast.walk(fn)
            if isinstance(n, ast.Subscript) and ast.unparse(n) == "lsd_keep[2]"
        ]
        self.assertEqual(
            len(uses), 2
        )  # the device host's generation lines and a DisplayHost's environment
        for use in uses:
            node: ast.AST = use
            while not (
                isinstance(node, ast.If) and "generation == 1" in ast.unparse(node.test)
            ):
                node = parents[node]
            self.assertIn("LINUX_DISPLAY_DAEMONS", ast.unparse(node))
            self.assertNotIn("WAIT_READY=", ast.unparse(node.body[0]))
        starts = [
            n
            for n in ast.walk(fn)
            if isinstance(n, ast.Call)
            and ast.unparse(n.func) == "lsd_system_store_start"
        ]
        self.assertEqual(len(starts), 1)
        node = starts[0]
        while not isinstance(node, ast.If):
            node = parents[node]
        self.assertEqual(ast.unparse(node.test), "generation == 1")
        self.assertIn(
            "lsd_keep[1].set()", ast.unparse(node.orelse[0])
        )  # a later generation stops the keeper

    def test_a_second_generation_request_has_no_keep_wait(self) -> None:
        env = {"LINUX_DISPLAY_WAIT_READY": WAIT, "LINUX_DISPLAY_DAEMONS": JOBS}
        for app in (None, "/x/B.app"):
            with (
                self.subTest(app=app),
                mock.patch.object(
                    runner.plistlib,
                    "loads",
                    lambda _b: {"CFBundleIdentifier": "b", "CFBundleExecutable": "B"},
                ),
                mock.patch.object(runner.Path, "read_bytes", lambda _p: b""),
            ):
                lines = runner.device_requests("/p", env, 2, app, set())
            self.assertFalse([line for line in lines if "keep-wait" in line])


class RelaunchFromTheKeptStoreTests(unittest.TestCase):
    """without a device host a relaunch replaces lsd too. After a build's registration was kept it goes on as a launch from the kept store:
    the store goes into the device and no later generation starts the helper or waits for it. A change that lsd had not written yet (its
    mark lies in the folder) would make the next lsd build its whole store anew, 12 to 20 s before the app starts: then the kept store takes
    that one's place, the app's or else the system's, and the mark goes."""

    MAIN = "com.apple.LaunchServices-1-v2.csstore"
    MARK = "com.apple.LaunchServices.dirty"
    DISTRUST = "com.apple.LaunchServices.error"

    def setUp(self) -> None:
        tree = ast.parse(RUN_PY.read_text())
        found = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.If) and "used_from_generation" in ast.unparse(n)
            and ast.unparse(n.test).startswith("device is None")
        ]
        self.assertEqual(len(found), 1)
        self.code = compile(ast.Module(body=[found[0]], type_ignores=[]), "x", "exec")
        self.env = {"LINUX_DISPLAY_WAIT_READY": WAIT, "LINUX_DISPLAY_DAEMONS": JOBS}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.run_dir = base / "run"
        self.run_dir.mkdir()
        self.prefix = base / "r/p"
        self.lsdb = self.prefix / "shared-resources/var/db/lsd"
        self.lsdb.mkdir(parents=True)
        (self.lsdb / self.MAIN).write_bytes(b"the last written")
        self.stores = base / "stores"
        self.record: dict[str, Any] = {
            "lsd_app_store": {"source": "save"},
            "lsd_system_store": {"source": "cache", "key": "k"},
            "launch": {"generations": [{}]},
        }

    def keep(self, folder: str, whole: bool = True) -> list[Path]:
        d = self.stores / folder
        d.mkdir(parents=True)
        (d / ("System-" + self.MAIN)).write_bytes(folder.encode())
        if whole:
            (d / "complete.json").write_text("{}")
        return runner.lsd_store_files(d)

    def relaunch(self, kept: list[Path] | None = None, **over: Any) -> str:
        """what the run's log says of it"""
        names = {
            **vars(runner),
            "device": None,
            "survivors": [],
            "env": self.env,
            "args": mock.Mock(guest_root=False, lsd_system_store=str(self.stores)),
            "record": self.record,
            "app": "/a.app",
            "SRC": "/src",
            "groot": runner.guest_root(self.prefix),
            "prefix": str(self.prefix),
            "run": self.run_dir,
            "generation": 3,
            **over,
        }
        with mock.patch.object(runner, "standby_lsd_kept", lambda *_a: kept or []):
            exec(self.code, names)  # noqa: S102
        log = self.run_dir / "stderr.log"
        return log.read_text() if log.exists() else ""

    def main(self) -> bytes:
        return (self.lsdb / self.MAIN).read_bytes()

    def test_the_kept_store_ends_the_registrations(self) -> None:
        kept = self.keep("app")
        self.assertEqual(self.relaunch(kept), "")
        self.assertEqual(
            self.env, {"LINUX_DISPLAY_DAEMONS": "/bin/lsd|com.apple.lsd|lsd"}
        )
        self.assertEqual(self.record["lsd_app_store"]["used_from_generation"], 4)
        self.assertEqual(self.main(), b"app")
        (self.lsdb / self.MAIN).write_bytes(b"what lsd wrote since")
        self.relaunch(kept)
        self.assertEqual(self.main(), b"what lsd wrote since")  # once per launch

    def test_otherwise_the_next_generation_registers_again(self) -> None:
        before, kept = dict(self.env), self.keep("app")
        self.relaunch([])
        self.relaunch(kept, survivors=[7])  # an lsd left alive still has the store
        self.relaunch(kept, device=mock.Mock())
        with mock.patch.object(runner, "lsd_store_stage", side_effect=OSError("a link in the guest's folder")):
            self.relaunch(kept)
        self.assertEqual(self.main(), b"the last written")
        self.assertEqual(self.env, before)
        self.assertNotIn("used_from_generation", self.record["lsd_app_store"])

    def test_a_change_that_was_not_written_costs_no_new_store(self) -> None:
        self.keep("k")
        (self.lsdb / self.MARK).touch()
        before = dict(self.env)
        said = self.relaunch([])
        self.assertEqual(said, "frostline-lsd-store unwritten generation=3 next=system\n")
        self.assertEqual(self.main(), b"k")
        self.assertFalse((self.lsdb / self.MARK).exists())
        self.assertEqual(self.env, before)  # the helper registers the app into it, as at `up`
        self.assertEqual(self.record["launch"]["generations"][-1]["lsd_unwritten"], "system")

    def test_with_the_apps_own_store_no_helper_runs(self) -> None:
        self.keep("k")
        kept = self.keep("app")
        (self.lsdb / self.MARK).touch()
        self.assertIn("next=app", self.relaunch(kept))
        self.assertEqual(self.main(), b"app")
        self.assertFalse((self.lsdb / self.MARK).exists())
        self.assertNotIn("LINUX_DISPLAY_WAIT_READY", self.env)
        (self.lsdb / self.MARK).touch()  # and later in the same launch, which starts no helper any more
        (self.lsdb / self.MAIN).write_bytes(b"what lsd wrote since")
        self.relaunch(kept)
        self.assertEqual(self.main(), b"app")
        self.assertFalse((self.lsdb / self.MARK).exists())

    def test_without_a_helper_only_a_store_that_has_the_app(self) -> None:
        self.keep("k")
        (self.lsdb / self.MARK).touch()
        del self.env["LINUX_DISPLAY_WAIT_READY"]
        self.assertIn("next=built-anew", self.relaunch([]))
        self.assertEqual(self.main(), b"the last written")
        self.assertTrue((self.lsdb / self.MARK).exists())

    def test_the_mark_stays_where_no_whole_store_took_the_place(self) -> None:
        self.keep("k", whole=False)
        (self.lsdb / self.MARK).touch()
        self.assertIn("next=built-anew", self.relaunch([]))
        self.assertTrue((self.lsdb / self.MARK).exists())
        with mock.patch.object(runner, "lsd_store_stage", side_effect=OSError("no room")):
            self.relaunch(self.keep("app"))
        self.assertTrue((self.lsdb / self.MARK).exists())
        self.assertIn("LINUX_DISPLAY_WAIT_READY", self.env)

    def test_a_store_that_lsd_distrusts_is_left_to_lsd(self) -> None:
        before, kept = dict(self.env), self.keep("app")
        for name in (self.MARK, self.DISTRUST):
            (self.lsdb / name).touch()
        self.relaunch(kept)
        self.assertEqual(self.main(), b"the last written")
        self.assertTrue((self.lsdb / self.MARK).exists())
        self.assertEqual(self.env, before)  # an empty store has no app in it: the helper registers it


class KeptFromBefore(unittest.TestCase):
    def test_a_database_without_ios_27s_own_apps_is_not_used_again(self) -> None:
        """iOS 27's from before name none of iOS's own apps (resource_view.py ls_bundle_file); iOS 26's were right and keep their name."""
        new = [runner.lsd_scan_epoch({"runtime_version": v}) for v in ("26.5", "27.2", "28.0")]
        self.assertEqual(
            [e == runner.LSD_SCAN_EPOCH for e in (*new, runner.lsd_scan_epoch({}))],
            [True, False, False, True],
        )


if __name__ == "__main__":
    unittest.main()
