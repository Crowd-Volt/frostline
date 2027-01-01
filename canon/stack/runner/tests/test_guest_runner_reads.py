"""The runner reads files the app could have left below its write root: lsd's store files (kept in the account's store cache and
seeded into later devices), the registration ready file, darlingserver's log and the prefix's dserver.log (their tails go into
result.json). Each is read through the guarded reader: a link, FIFO, sparse file over the cap, hard link or a swapped folder there is
refused, never followed, waited on or read whole, and a plain file still works. darlingserver's log is made O_EXCL below the write
root and a kept server's log reopened by guest_log. Host-only; the runner module is loaded from source."""

import ast
import contextlib
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "provider_runner_guest_reads", ROOT / "runtime/app-runner/run.py"
)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

CANARY = b"# canary: an account file outside the run\nfailed=0\n"
STORES = (
    "System-com.apple.LaunchServices-1-v2.csstore",
    "SystemDataOnly-System-com.apple.LaunchServices-1-v2.csstore",
)


def finishes(fn: Callable[[], Any], timeout: float = 5.0) -> tuple[bool, Any]:
    """(finished within TIMEOUT, its result): a reader that waits on a FIFO does not finish; what FN raised is raised here"""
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


@contextlib.contextmanager
def no_sleep(first: Callable[[], None] | None = None) -> Generator[None]:
    """the keepers' polling sleeps made instant; FIRST runs at the first one (lsd writing its store after the keeper started)"""
    calls = []

    def sleep(_s: float) -> None:
        calls.append(1)
        if first is not None and len(calls) == 1:
            first()

    with mock.patch.object(runner.time, "sleep", sleep):
        yield


class GuestTree(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.run_dir = base / "launch/r/20261213T000000Z-abcd"
        self.prefix = self.run_dir / "p"
        self.lsdb = self.prefix / "shared-resources/var/db/lsd"
        self.lsdb.mkdir(parents=True)
        (self.prefix / "frames").mkdir()
        self.home = base / "home"
        self.home.mkdir()
        self.canary = self.home / "canary"
        self.canary.write_bytes(CANARY)
        self.cache = base / "state/lsd-system-store"

    def plant_link(self, path: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        os.symlink(self.canary, path)

    def plant_fifo(self, path: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        os.mkfifo(path)

    def plant_sparse(self, path: Path, size: int) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        with open(path, "xb") as f:
            f.truncate(size)

    def plant_hard_link(self, path: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        os.link(self.canary, path)

    def swap_folder(self, folder: Path, names: dict[str, bytes]) -> None:
        """the folder renamed away, a link to an account folder holding the same names put in its place"""
        host = self.home / ("host-" + folder.name)
        host.mkdir()
        for name, data in names.items():
            (host / name).write_bytes(data)
        os.rename(folder, folder.with_name(folder.name + ".away"))
        os.symlink(host, folder)

    def assert_no_canary_below(self, root: Path) -> None:
        for p in root.rglob("*") if root.exists() else ():
            if p.is_file() and not p.is_symlink():
                self.assertNotIn(b"canary", p.read_bytes(), p)


class GuardedRead(GuestTree):
    def test_a_plain_file_is_read_and_its_tail_kept(self) -> None:
        f = self.prefix / "frames/plain"
        f.write_bytes(b"x" * 100 + b"end")
        self.assertEqual(runner.guest_read(self.run_dir, f, 4096), b"x" * 100 + b"end")
        self.assertEqual(runner.guest_read(self.run_dir, f, 3, tail=True), b"end")

    def test_over_the_cap_is_refused_not_truncated(self) -> None:
        f = self.prefix / "frames/big"
        self.plant_sparse(f, 1 << 40)
        with self.assertRaises(OSError) as e:
            runner.guest_read(self.run_dir, f, 4096)
        self.assertEqual(e.exception.errno, runner.errno.EFBIG)
        self.assertEqual(len(runner.guest_read(self.run_dir, f, 4096, tail=True)), 4096)

    def test_a_link_fifo_and_hard_link_are_refused(self) -> None:
        f = self.prefix / "frames/x"
        for plant in (self.plant_link, self.plant_fifo, self.plant_hard_link):
            with self.subTest(plant=plant.__name__):
                plant(f)
                done, _ = finishes(
                    lambda: self.assertRaises(
                        OSError, runner.guest_read, self.run_dir, f, 4096
                    )
                )
                self.assertTrue(done)


class StoreKeep(GuestTree):
    """lsd's seeded system store, kept per runtime in the account's cache, and the per-app store after a registration"""

    def write_store(self) -> None:
        for (
            name
        ) in STORES:  # a new file: never written through what an earlier case planted
            (self.lsdb / name).unlink(missing_ok=True)
            (self.lsdb / name).write_bytes(b"lsd store " + name.encode())

    def keep_system(self) -> tuple[bool, Path]:
        cdir = self.cache / "k"
        (self.prefix / "frames/lsregister.ready").unlink(missing_ok=True)
        (self.prefix / "frames/lsd-booted").write_bytes(b"")
        record = {
            "lsd_system_store": {"source": "seed", "key": "k", "cache": str(cdir)}
        }
        t0 = time.monotonic() - 120 + runner.LSD_KEEP_MARGIN_S + 2  # a 2 s window
        args = (self.prefix, self.lsdb, record, t0, 120, threading.Event())
        with no_sleep():
            done, _ = finishes(lambda: runner.lsd_system_store_keep(*args), 20)
        return done, cdir

    def keep_app(
        self, ready: bytes | None = b"failed=0", deadline_s: float = 2
    ) -> tuple[bool, Path]:
        adir = self.cache / "app-a"
        if ready is not None:
            (self.prefix / "frames/lsregister.ready").write_bytes(ready)
        with no_sleep(self.write_store):
            done, _ = finishes(
                lambda: runner.lsd_app_store_keep(
                    self.prefix, self.lsdb, adir, "a", "/x/A.app", deadline_s
                ),
                20,
            )
        return done, adir

    def assert_kept(self, cdir: Path, **meta: str) -> None:
        complete = json.loads((cdir / "complete.json").read_text())
        self.assertEqual(sorted(complete["files"]), sorted(STORES))
        for name in STORES:
            data = (self.lsdb / name).read_bytes()
            self.assertEqual((cdir / name).read_bytes(), data)
            self.assertEqual(complete["files"][name], hashlib.sha256(data).hexdigest())
        self.assertEqual({k: complete[k] for k in meta}, meta)

    def assert_not_kept(self, cdir: Path) -> None:
        self.assertFalse(cdir.exists())
        self.assertEqual(
            [p.name for p in cdir.parent.iterdir()] if cdir.parent.exists() else [], []
        )  # no temp left
        self.assert_no_canary_below(self.cache)

    def test_a_plain_store_is_kept(self) -> None:
        self.write_store()
        done, cdir = self.keep_system()
        self.assertTrue(done)
        self.assert_kept(cdir, key="k")
        done, adir = self.keep_app()
        self.assertTrue(done)
        self.assert_kept(
            adir, key="a", app="/x/A.app", schema=runner.LSD_APP_STORE_SCHEMA
        )

    def test_a_link_fifo_sparse_or_hard_linked_store_file_is_not_kept(self) -> None:
        plants = {
            "link": self.plant_link,
            "fifo": self.plant_fifo,
            "hard link": self.plant_hard_link,
            "sparse": lambda p: self.plant_sparse(p, runner.LSD_STORE_CAP + 1),
        }
        for what, plant in plants.items():
            for name in STORES:
                with self.subTest(what=what, name=name):
                    self.write_store()
                    plant(self.lsdb / name)
                    t0 = time.monotonic()
                    done, cdir = self.keep_system()
                    self.assertTrue(done)
                    self.assertLess(time.monotonic() - t0, 10)
                    self.assert_not_kept(cdir)

    def test_a_swapped_lsd_folder_is_not_kept(self) -> None:
        self.swap_folder(self.lsdb, {name: CANARY for name in STORES})
        done, cdir = self.keep_system()
        self.assertTrue(done)
        self.assert_not_kept(cdir)

    def test_the_app_store_refuses_what_the_system_store_refuses(self) -> None:
        for what in ("link", "sparse", "swapped"):
            with self.subTest(what=what):
                self.setUp()
                write, name = self.write_store, STORES[0]

                def planted(
                    what: str = what,
                    write: Callable[[], None] = write,
                    name: str = name,
                ) -> None:
                    write()
                    if what == "link":
                        self.plant_link(self.lsdb / name)
                    elif what == "sparse":
                        self.plant_sparse(self.lsdb / name, runner.LSD_STORE_CAP + 1)
                    else:
                        self.swap_folder(self.lsdb, {n: CANARY for n in STORES})

                with mock.patch.object(self, "write_store", planted):
                    done, adir = self.keep_app()
                self.assertTrue(done)
                self.assert_not_kept(adir)

    def test_the_ready_file_is_read_as_a_guest_file(self) -> None:
        """the account file says failed=0: read through a link, hard link or swapped frames folder, it would start the save"""

        def ready() -> Path:  # in this case's own tree (setUp runs again per case)
            return self.prefix / "frames/lsregister.ready"

        plants = {
            "link": lambda: self.plant_link(ready()),
            "fifo": lambda: self.plant_fifo(ready()),
            "sparse": lambda: self.plant_sparse(ready(), 1 << 40),
            "hard link": lambda: self.plant_hard_link(ready()),
            "swapped": lambda: self.swap_folder(
                self.prefix / "frames", {"lsregister.ready": b"failed=0\n"}
            ),
        }
        for what, plant in plants.items():
            with self.subTest(what=what):
                self.setUp()
                self.canary.write_bytes(b"failed=0\n")
                plant()
                t0 = time.monotonic()
                done, adir = self.keep_app(ready=None, deadline_s=1)
                self.assertTrue(done)
                self.assertLess(time.monotonic() - t0, 10)
                self.assert_not_kept(adir)

    # only lsd's own store names count, a handful of them, bounded in total; else nothing is kept
    def plant_names(self, names: list[str], data: bytes = b"other") -> None:
        for name in names:
            (self.lsdb / name).write_bytes(data)

    def test_other_csstore_names_never_reach_the_cache(self) -> None:
        self.write_store()
        others = [f"extra-{i}.csstore" for i in range(8)]
        self.plant_names([*others, ".System-x.csstore", "Systemx.csstore"])
        done, cdir = self.keep_system()
        self.assertTrue(done)
        self.assert_kept(cdir, key="k")
        self.assertEqual(sorted(os.listdir(cdir)), sorted([*STORES, "complete.json"]))

    def test_more_store_names_than_the_count_cap_keep_nothing(self) -> None:
        self.write_store()
        self.plant_names(
            [f"System-com.apple.LaunchServices-{v}-v2.csstore" for v in (2, 3, 4, 5, 6)]
        )
        self.assertGreater(len(STORES) + 5, runner.LSD_STORE_COUNT)
        done, cdir = self.keep_system()
        self.assertTrue(done)
        self.assert_not_kept(cdir)

    def test_sparse_store_files_over_the_total_cap_keep_nothing(self) -> None:
        """each file under the one-file cap, together over the total (caps made small: the copy stays a few MiB)"""
        cap = 1 << 20
        names = [*STORES, "System-com.apple.LaunchServices-2-v2.csstore"]
        with (
            mock.patch.object(runner, "LSD_STORE_CAP", cap),
            mock.patch.object(runner, "LSD_STORE_TOTAL_CAP", 2 * cap),
        ):
            for name in names:
                self.plant_sparse(self.lsdb / name, cap)
            t0 = time.monotonic()
            done, cdir = self.keep_system()
            self.assertTrue(done)
            self.assertLess(time.monotonic() - t0, 10)
            self.assert_not_kept(cdir)

    def test_the_total_cap_is_two_files_at_the_one_file_cap(self) -> None:
        self.assertEqual(runner.LSD_STORE_TOTAL_CAP, 2 * runner.LSD_STORE_CAP)
        self.assertEqual(runner.LSD_STORE_COUNT, 6)

    def test_the_cache_read_side_lists_only_lsds_names(self) -> None:
        cdir = self.cache / "k"
        cdir.mkdir(parents=True)
        for name in (*STORES, "extra.csstore", "System-x.csstore~).tmp.csstore"):
            (cdir / name).write_bytes(b"x")
        self.assertEqual([f.name for f in runner.lsd_store_files(cdir)], sorted(STORES))


class ServerLog(GuestTree):
    """darlingserver's log RUN/server.log (generation 1) and RUN/server-gN/server.log, made by the runner's Server start"""

    def server(self, exec_dir: Path) -> SimpleNamespace:
        sock = self.prefix / "sock"
        code = 'import sys, time; print("darlingserver up", flush=True); open(sys.argv[1], "w").close(); time.sleep(30)'
        srv = SimpleNamespace(
            exec_dir=str(exec_dir),
            prefix=str(self.prefix),
            argv=[sys.executable, "-I", "-S", "-c", code, str(sock)],
        )

        def stop() -> int:
            if srv.proc.poll() is None:
                srv.proc.kill()
            srv.log.close()
            return srv.proc.wait()

        srv.stop = stop
        return srv

    def enter(self, srv: SimpleNamespace) -> None:
        runner.guest_server_enter(
            srv, self.run_dir, SimpleNamespace(SOCKET="sock", Refused=RuntimeError)
        )
        self.addCleanup(srv.stop)

    def test_a_plain_start_writes_its_log(self) -> None:
        for exec_dir in (self.run_dir, self.run_dir / "server-g2"):
            with self.subTest(exec_dir=exec_dir.name):
                exec_dir.mkdir(exist_ok=True)
                (self.prefix / "sock").unlink(missing_ok=True)
                srv = self.server(exec_dir)
                self.enter(srv)
                srv.stop()
                self.assertEqual(
                    (exec_dir / "server.log").read_bytes(), b"darlingserver up\n"
                )

    def test_a_name_the_guest_left_is_moved_aside_never_opened(self) -> None:
        log = self.run_dir / "server-g2/server.log"
        log.parent.mkdir()
        plants = (self.plant_link, self.plant_fifo, self.plant_hard_link)
        for plant in (*plants, lambda p: p.write_bytes(b"left by the app\n")):
            with self.subTest(plant=getattr(plant, "__name__", "file")):
                (self.prefix / "sock").unlink(missing_ok=True)
                plant(log)
                srv = self.server(log.parent)
                done, _ = finishes(lambda srv=srv: self.enter(srv))
                self.assertTrue(done)
                srv.stop()
                self.assertEqual(self.canary.read_bytes(), CANARY)
                self.assertFalse(log.is_symlink())
                self.assertEqual(log.read_bytes(), b"darlingserver up\n")
                self.assertEqual(os.stat(log).st_nlink, 1)
                self.assertTrue(
                    any(
                        n.startswith("server.log.guest-")
                        for n in os.listdir(log.parent)
                    )
                )

    def test_a_swapped_server_folder_is_refused(self) -> None:
        folder = self.run_dir / "server-g2"
        folder.mkdir()
        self.swap_folder(folder, {})
        with self.assertRaises(OSError):
            self.enter(self.server(folder))
        self.assertEqual(sorted(os.listdir(self.home / "host-server-g2")), [])

    def test_a_kept_servers_log_is_reopened_by_guest_log(self) -> None:
        log = self.run_dir / "server.log"
        resident = SimpleNamespace(
            AdoptedChild=lambda pid, pidfd: SimpleNamespace(pid=pid, pidfd=pidfd)
        )
        h = SimpleNamespace(Server=type("Server", (), {}))
        kept = {
            "exec_dir": str(self.run_dir),
            "prefix": str(self.prefix),
            "argv": ["darlingserver"],
            "pid": 1,
            "pidfd": None,
        }
        for plant in (None, self.plant_link, self.plant_fifo, self.plant_hard_link):
            with self.subTest(plant=plant and plant.__name__):
                log.unlink(missing_ok=True)
                log.write_bytes(b"generation 1\n")
                if plant is not None:
                    plant(log)
                with mock.patch.object(
                    runner, "_resident_module_any", lambda: resident
                ):
                    done, srv = finishes(
                        lambda: runner._adopt_server(h, kept, self.run_dir)
                    )
                self.assertTrue(done)
                with srv.log as f:
                    f.write(b"resumed\n")
                self.assertEqual(self.canary.read_bytes(), CANARY)
                self.assertFalse(log.is_symlink())
                self.assertEqual(os.stat(log).st_nlink, 1)
                if plant is None:
                    self.assertEqual(log.read_bytes(), b"generation 1\nresumed\n")
                else:
                    self.assertTrue(log.read_bytes().endswith(b"resumed\n"))


class DeathTails(GuestTree):
    """the last lines of server.log (below RUN) and of the prefix's dserver.log a server death record keeps"""

    def tails(self) -> list[tuple[Path, Path]]:
        return [
            (self.run_dir, self.run_dir / "server-g2/server.log"),
            (
                runner.guest_root(self.prefix),
                self.prefix / "private/var/log/dserver.log",
            ),
        ]

    def setUp(self) -> None:
        super().setUp()
        for _anchor, path in self.tails():
            path.parent.mkdir(parents=True)

    def test_a_plain_log_keeps_its_last_lines(self) -> None:
        for anchor, path in self.tails():
            path.write_bytes(b"".join(b"line %d\n" % i for i in range(100)))
            self.assertEqual(
                runner._tail_lines(anchor, path), [f"line {i}" for i in range(60, 100)]
            )

    def test_a_link_fifo_or_hard_link_gives_no_tail(self) -> None:
        for anchor, path in self.tails():
            for plant in (self.plant_link, self.plant_fifo, self.plant_hard_link):
                with self.subTest(path=path.name, plant=plant.__name__):
                    plant(path)
                    done, tail = finishes(
                        lambda a=anchor, p=path: runner._tail_lines(a, p)
                    )
                    self.assertEqual((done, tail), (True, None))

    def test_a_sparse_log_is_read_at_its_end_only(self) -> None:
        for anchor, path in self.tails():
            self.plant_sparse(path, 1 << 40)
            t0 = time.monotonic()
            tail = runner._tail_lines(anchor, path)
            self.assertLess(time.monotonic() - t0, 5)
            self.assertLessEqual(sum(map(len, tail)), 16384)

    def test_a_swapped_log_folder_gives_no_tail(self) -> None:
        for anchor, path in self.tails():
            with self.subTest(path=path.name):
                self.swap_folder(path.parent, {path.name: CANARY})
                self.assertIsNone(runner._tail_lines(anchor, path))


def function_source(name: str) -> str:
    """the source of run.py's top-level function NAME"""
    text = (ROOT / "runtime/app-runner/run.py").read_text()
    tree = ast.parse(text)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(text, fn) or ""


class StoreStage(GuestTree):
    """a kept store copied into a later device's lsd folder: by the folder fd, a new file renamed over each name"""

    def kept(self) -> list[Path]:
        kept = self.home / "kept"
        kept.mkdir(exist_ok=True)
        for name in STORES:
            (kept / name).write_bytes(b"kept " + name.encode())
        return sorted(kept.iterdir())

    def stage(self) -> list[tuple[Path, Path]]:
        return runner.lsd_store_stage(
            runner.guest_root(self.prefix), self.lsdb, self.kept()
        )

    def test_a_plain_stage_puts_the_kept_files_in(self) -> None:
        pairs = self.stage()
        self.assertEqual(
            [(a.name, b.name) for a, b in pairs], [(n, n) for n in sorted(STORES)]
        )
        for name in STORES:
            self.assertEqual((self.lsdb / name).read_bytes(), b"kept " + name.encode())
            self.assertEqual(os.stat(self.lsdb / name).st_mode & 0o777, 0o660)

    def test_a_name_the_guest_left_is_replaced_never_written_through(self) -> None:
        for plant in (self.plant_link, self.plant_fifo, self.plant_hard_link):
            with self.subTest(plant=plant.__name__):
                for name in STORES:
                    plant(self.lsdb / name)
                done, _ = finishes(self.stage)
                self.assertTrue(done)
                self.assertEqual(self.canary.read_bytes(), CANARY)
                for name in STORES:
                    self.assertFalse((self.lsdb / name).is_symlink())
                    self.assertEqual(
                        (self.lsdb / name).read_bytes(), b"kept " + name.encode()
                    )

    def test_a_swapped_lsd_folder_is_refused(self) -> None:
        self.swap_folder(self.lsdb, {name: CANARY for name in STORES})
        with self.assertRaises(OSError):
            self.stage()
        host = self.home / ("host-" + self.lsdb.name)
        for name in STORES:
            self.assertEqual((host / name).read_bytes(), CANARY)

    def test_the_launch_stages_its_cached_stores_by_fd(self) -> None:
        src = function_source("main")
        self.assertNotIn("shutil.copyfile(f, lsdb", src)
        self.assertNotIn("os.chmod(lsdb", src)
        # the system's, the launch's app's and the one that a warm phone starts with
        self.assertEqual(src.count("lsd_store_stage(guest_root(prefix), lsdb, "), 1)
        self.assertEqual(
            src.count("lsd_app_store_stage(guest_root(prefix), lsdb, "), 2
        )
        self.assertIn(
            "guest_mkdir(guest_root(prefix), Path(prefix) / 'shared-resources/var/db/lsd'",
            src,
        )


class OutputDigests(GuestTree):
    """the digests the record keeps of the maps snapshot and of the uis-* outputs: never of a host file"""

    def test_the_maps_snapshot_digest_is_of_the_bytes_written(self) -> None:
        maps = "00400000-00452000 r-xp 00000000 08:02 173521 /x\n"
        want = hashlib.sha256(maps.encode()).hexdigest()
        target = self.run_dir / "maps-0.txt"
        plants: list[Callable[[Path], None]] = [
            self.plant_link,
            self.plant_fifo,
            lambda p: self.plant_sparse(p, 1 << 40),
        ]
        for plant in (None, *plants):
            with self.subTest(plant=plant and getattr(plant, "__name__", "sparse")):
                if plant is not None:
                    plant(target)
                done, digest = finishes(
                    lambda: runner.guest_write(self.run_dir, target, maps)
                )
                self.assertTrue(done)
                self.assertEqual(digest, want)
                self.assertEqual(digest, runner.sha(target))
                self.assertEqual(self.canary.read_bytes(), CANARY)
        self.assertNotIn("sha(target)", function_source("_generations"))

    def uis(self) -> list[dict[str, object]]:
        return runner.guest_digests(
            runner.guest_root(self.prefix), self.prefix / "frames", "uis-", 4096, 8
        )

    def test_plain_uis_outputs_get_the_digests_they_had(self) -> None:
        frames = self.prefix / "frames"
        for i in range(3):
            (frames / f"uis-{i}.msg").write_bytes(b"row %d\n" % i)
        (frames / "other").write_bytes(b"not an output")
        got = self.uis()
        self.assertEqual(
            got,
            [
                {
                    "path": str(frames / f"uis-{i}.msg"),
                    "bytes": 6,
                    "sha256": runner.sha(frames / f"uis-{i}.msg"),
                }
                for i in range(3)
            ],
        )

    def test_a_link_fifo_sparse_or_hard_link_output_is_refused(self) -> None:
        out = self.prefix / "frames/uis-audit.msg"
        plants: list[Callable[[Path], None]] = [
            self.plant_link,
            self.plant_fifo,
            self.plant_hard_link,
            lambda p: self.plant_sparse(p, 1 << 40),
        ]
        for plant in plants:
            with self.subTest(plant=getattr(plant, "__name__", "sparse")):
                plant(out)
                t0 = time.monotonic()
                done, _ = finishes(lambda: self.assertRaises(OSError, self.uis))
                self.assertTrue(done)
                self.assertLess(time.monotonic() - t0, 5)

    def test_a_swapped_frames_folder_or_too_many_outputs_is_refused(self) -> None:
        frames = self.prefix / "frames"
        for i in range(9):
            (frames / f"uis-{i}").write_bytes(b"x")
        with self.assertRaises(OSError):
            self.uis()
        for i in range(9):
            (frames / f"uis-{i}").unlink()
        self.swap_folder(frames, {"uis-0": CANARY})
        with self.assertRaises(OSError):
            self.uis()
        self.assertNotIn("glob('uis-*')", function_source("_generations"))


class ServerPatch(GuestTree):
    """the harness Server's guarded start: put on by main and by a resumed runner, and checked before any server is made"""

    def harness(self) -> SimpleNamespace:
        class Server:
            def __init__(self, exec_dir: str, build: object, prefix: str) -> None:
                self.exec_dir, self.prefix = exec_dir, prefix
                self.argv = ["taskset", "-c", "0", "prlimit", "--", "darlingserver"]

            def __enter__(self) -> "Server":
                # the harness's own start: open(os.path.join(self.exec_dir, "server.log"), "xb")
                return self

        return SimpleNamespace(Server=Server, SOCKET="sock", Refused=RuntimeError)

    def test_an_unpatched_server_is_refused(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "not patched"):
            runner.guarded_server(self.harness(), self.run_dir, {}, self.prefix)

    def test_the_patch_guards_the_start_and_raises_nofile(self) -> None:
        for soft in (None, 65536):
            with self.subTest(soft=soft):
                h = self.harness()
                runner.guest_server_patch(h, self.run_dir, soft)
                srv = runner.guarded_server(h, self.run_dir, {}, self.prefix)
                self.assertEqual(
                    "--nofile=65536:" in srv.argv, soft is not None, srv.argv
                )
                enter = mock.Mock()
                with mock.patch.object(runner, "guest_server_enter", enter):
                    srv.__enter__()
                enter.assert_called_once_with(srv, self.run_dir, h)

    def test_main_and_a_resumed_runner_both_patch(self) -> None:
        src = function_source("main")
        self.assertIn("harness_ready(h, run, ", src)
        self.assertIn("guest_server_patch(h, run, ", function_source("harness_ready"))
        self.assertNotIn("h.Server.__enter__ =", src)
        h = self.harness()
        seen = []

        def generations(S: dict[str, Any]) -> None:
            srv = runner.guarded_server(S["h"], S["run"], {}, S["prefix"])
            seen.append(srv.argv)

        S = {
            "record": {"darlingserver_nofile": {"soft": 4096}},
            "args": SimpleNamespace(),
            "run": self.run_dir,
            "prefix": self.prefix,
            "h": h,
            "LIMITS": [],
        }
        with (
            mock.patch.object(
                runner, "record_writer", lambda *_: (None, None, None, lambda: None)
            ),
            mock.patch.object(runner, "_generations", generations),
            mock.patch.object(runner, "_runner_end", lambda S: None),
        ):
            runner.runner_resume_main({"S": S, "verdicts": None}, {"event": "resume"})
        self.assertNotIn("error", S["record"])
        self.assertEqual(len(seen), 1)
        self.assertIn("--nofile=4096:", seen[0])


if __name__ == "__main__":
    unittest.main()
