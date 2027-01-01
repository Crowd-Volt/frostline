"""Launches of one app at the same moment share one copy of it, a copy that a launch was given stays as it is, and the cleanup after an `up`
takes only what nobody works on: unfinished copies of ended launches go, those still being made and finished ones stay.
Run: python3 -m unittest canon/stack/tools/tests/test_one_copy.py"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import importlib.util
import json
import multiprocessing as mp
import os
import plistlib
import shutil
import signal
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Barrier, Event
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
BID = "com.example.mine"
LAUNCHES = 8


def core() -> ModuleType:
    kit = tempfile.mkdtemp()
    unittest.addModuleCleanup(shutil.rmtree, kit, ignore_errors=True)
    spec = importlib.util.spec_from_file_location(
        "frostline_one_copy", TOOLS / "frostline_core.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with (
        mock.patch.dict(os.environ, FROSTLINE_HOME=kit, FROSTLINE_STATE=kit),
        mock.patch.object(sys, "argv", ["frostline.py"]),
    ):
        spec.loader.exec_module(module)
    return module


F: ModuleType
SESSION_APP_DIRS: Callable[[], set[str]]
SESSIONS_RESERVING: Callable[[], list[tuple[str, dict[str, object]]]]


def setUpModule() -> None:
    global F, SESSION_APP_DIRS, SESSIONS_RESERVING
    F = core()
    SESSION_APP_DIRS = F._session_app_dirs
    SESSIONS_RESERVING = F._sessions_reserving


def whole(d: Path) -> bool:
    """every file that the receipt of the copy D names is there with its size"""
    try:
        receipt = json.loads((d / "receipt.json").read_text())
        app = d / "expanded" / receipt["app_name"]
        return all(
            (app / e["path"]).stat().st_size == e["bytes"]
            for e in receipt["entries"]
            if e["kind"] == "file"
        )
    except (OSError, ValueError):
        return False


class OneCopy(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.apps = self.root / "frostline-apps"
        self.apps.mkdir()
        self.ctx = mp.get_context("fork")
        self.sessions: set[str] = set()
        self.phones: list[tuple[str, dict[str, object]]] = []
        self.addCleanup(self.let_go)
        for name, value in {
            "APPS": self.apps,
            "CFG": SimpleNamespace(state=self.root),
            "_verdict_helper": lambda: None,
            "_session_app_dirs": lambda: self.sessions | SESSION_APP_DIRS(),
            "_sessions_reserving": lambda: self.phones,
        }.items():
            patch = mock.patch.object(F, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        store = mock.patch.object(
            F.FC, "protected_dir", lambda _cfg, name: self.root / name
        )
        store.start()
        self.addCleanup(store.stop)

    def let_go(self) -> None:
        """what the end of a launch step does"""
        for fd in F._HELD.values():
            os.close(fd)
        F._HELD.clear()

    def build(self, mark: str, files: int = 40) -> Path:
        app = self.root / "builds" / mark / "Runner.app"
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": BID, "CFBundleExecutable": "Runner"})
        )
        (app / "Runner").write_text(mark)
        for i in range(files):
            (app / f"{i}.bin").write_bytes(os.urandom(2048))
        (app / "en.lproj").mkdir()
        (app / "en.lproj" / "Localizable.strings").write_text("x")
        (app / "en.lproj").chmod(0o555)  # as a system app's, and a copy keeps it
        return app

    def child(self, work: Callable[[Connection], None]) -> tuple[int, Connection]:
        """WORK in a process of its own, which ends when it is told to or killed"""
        ours, theirs = self.ctx.Pipe()
        p = self.ctx.Process(target=work, args=(theirs,))
        p.start()
        theirs.close()
        self.addCleanup(p.join)
        self.addCleanup(p.kill)
        assert p.pid is not None
        return p.pid, ours

    def end(self, pid: int) -> None:
        os.kill(pid, signal.SIGKILL)
        os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)

    def names(self) -> list[str]:
        return sorted(p.name for p in self.apps.iterdir())

    # ---- launches at the same moment

    def test_launches_at_once_share_the_first_copy_and_none_loses_it(self) -> None:
        for n in range(4):
            app = self.build(f"round{n}")
            start, over = self.ctx.Barrier(LAUNCHES), self.ctx.Event()

            def launch(
                say: Connection,
                app: Path = app,
                start: Barrier = start,
                over: Event = over,
            ) -> None:
                start.wait()
                try:
                    d = Path(F.stage_app(app)[0])
                    first = d.stat().st_ino
                    while not over.is_set():
                        assert whole(d) and d.stat().st_ino == first
                    say.send(d.name)
                except BaseException as e:  # noqa: BLE001 - told to the test
                    say.send(repr(e))

            all_ = [self.child(launch)[1] for _ in range(LAUNCHES)]
            time.sleep(0.2)
            over.set()
            self.assertEqual(len({c.recv() for c in all_}), 1)
            self.assertEqual(len(self.names()), n + 1, "one copy, nothing beside it")

    def test_the_first_copy_stays_and_the_second_goes(self) -> None:
        d, digest, _ = F.stage_app(self.build("a"))
        first = Path(d).stat().st_ino
        late = self.apps / ".stage-999999999-1"
        shutil.copytree(d, late)
        self.assertEqual(F_stage().put_copy(late, Path(d), digest), late)
        self.assertEqual(Path(d).stat().st_ino, first)

    def test_two_that_finish_together_do_not_meet(self) -> None:
        app = self.build("a")
        d = Path(F.stage_app(app)[0])
        self.let_go()
        first = self.root / "first"
        d.rename(first)

        def launch(say: Connection) -> None:
            say.recv()
            say.send(Path(F.stage_app(app)[0]).stat().st_ino)

        _, second = self.child(launch)
        place = os.open(self.apps, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(place, fcntl.LOCK_EX)  # the first launch puts its copy
        second.send("now")
        until = time.monotonic() + 20
        while not list(self.apps.glob(".stage-*/receipt.json")):
            assert time.monotonic() < until and not d.exists()
            time.sleep(0.005)
        self.assertFalse(second.poll(0.3), "the second one waits")
        first.rename(d)
        os.close(place)
        self.assertEqual(second.recv(), d.stat().st_ino)
        self.assertEqual(self.names(), [d.name])

    def test_a_process_forked_meanwhile_does_not_keep_the_place_locked(self) -> None:
        app, holds, forked = self.build("a"), F_stage().holds, []

        def fork(d: Path, digest: str) -> bool:
            if not forked and list(self.apps.glob(".stage-*/receipt.json")):
                forked.append(self.child(lambda say: say.recv()))
            return holds(d, digest)

        with mock.patch.object(F_stage(), "holds", fork):
            d = Path(F.stage_app(app)[0])
        self.assertEqual(len(forked), 1, "while its copy was put in its place")
        for path in (self.apps, d):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            self.addCleanup(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)

    def test_a_broken_copy_is_replaced_whole(self) -> None:
        app = self.build("a")
        d = Path(F.stage_app(app)[0])
        (d / "receipt.json").unlink()
        files = os.open(d / "expanded" / "Runner.app", os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, files)
        seen = []

        def remove(path: Path) -> None:
            seen.append((Path(path).name.endswith("-old"), len(os.listdir(files))))
            fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)  # the new copy is free
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            os.close(fd)
            F.rmtree_staged(path)
            F.rmtree_staged(path)  # another launch's sweep was first: no error

        with mock.patch.object(F, "_stage_app", lambda path, _: stage(path, remove)):
            self.assertEqual(Path(F.stage_app(app)[0]), d)
        self.assertTrue(whole(d))
        self.assertEqual(seen, [(True, 43)], "moved away with all its files, then gone")
        self.assertEqual(self.names(), [d.name])

    def test_a_copy_that_fails_leaves_nothing(self) -> None:
        def full(_src: object, to: Path, **_: object) -> None:
            Path(to).mkdir()
            (Path(to) / "half").write_text("x")
            raise OSError(errno.ENOSPC, "No space left on device")

        with (
            mock.patch.object(shutil, "copytree", full),
            self.assertRaisesRegex(OSError, "No space left"),
        ):
            F.stage_app(self.build("a"))
        self.assertEqual(self.names(), [])

    # ---- the cleanup and the launches that are on their way

    def test_the_cleanup_leaves_a_copy_that_a_launch_was_given(self) -> None:
        app = self.build("mine")

        def launch(say: Connection) -> None:
            say.send(F.stage_app(app)[0])
            say.recv()

        pid, told = self.child(launch)
        mine = Path(told.recv())
        for mark in "abc":
            F.stage_app(self.build(mark))
        self.let_go()
        out = F.prune_staged(BID)
        self.assertTrue(whole(mine), "no session names it yet")
        self.assertEqual((out["staged_removed"], out["errors"]), (1, 0))
        self.end(pid)
        self.assertEqual(F.prune_staged(BID)["staged_removed"], 1)
        self.assertFalse(mine.exists())

    def test_the_cleanup_takes_what_a_killed_save_of_a_registration_left(self) -> None:
        store, key = self.root / "lsd-store", "0123456789abcdef01234567"
        old, new = time.time() - F.LSD_LEFT_S - 60, time.time()
        gone = [f".app-{key}.0123456789ab", f".app-{key}.drop.0123456789ab"]
        gone += [f".{key}.0123456789ab"]  # of the system's own store
        stay = [f"app-{key}", key, ".app-notes", f".app-{key}.0123456789ac"]
        for name in gone + stay:
            (store / name).mkdir(parents=True)
            (store / name / "x.csstore").write_bytes(b"12345")
            os.utime(store / name, (old, old))
        os.utime(store / stay[-1], (new, new))  # a phone saves this one right now
        aim = self.root / "aim"
        aim.mkdir()
        (store / f".app-{key}.0123456789ad").symlink_to(aim)
        out = F.prune_staged(BID)
        left = sorted(p.name for p in store.iterdir())
        self.assertEqual(left, sorted([*stay, f".app-{key}.0123456789ad"]))
        self.assertEqual((out["lsd_removed"], out["bytes"], out["errors"]), (3, 15, 0))
        self.assertTrue(aim.is_dir())

    def test_the_cleanup_asks_the_sessions_again_once_it_has_the_copy(self) -> None:
        mine = Path(F.stage_app(self.build("mine"))[0])
        for mark in "ab":
            F.stage_app(self.build(mark))
        self.let_go()
        answers = [set(), {str(mine)}]
        with mock.patch.object(F, "_session_app_dirs", lambda: answers.pop(0)):
            self.assertEqual(F.prune_staged(BID)["staged_removed"], 0)
        self.assertTrue(whole(mine))

    def test_a_core_that_answers_late_costs_no_launch_its_copy(self) -> None:
        """the launch is given the copy while the cleanup waits for the answer, which knows nothing of it yet"""

        def ends(app: Path, say: Connection) -> None:
            say.send(F.stage_app(app)[0])

        def goes_on(app: Path, say: Connection) -> None:
            ends(app, say)
            say.recv()

        def without_the_lock(app: Path, say: Connection) -> None:
            real = fcntl.flock

            def kept(fd: int, how: int) -> None:
                if how & fcntl.LOCK_SH:  # by an app that has its own folder locked
                    raise BlockingIOError
                real(fd, how)

            with mock.patch.object(F.fcntl, "flock", kept):
                ends(app, say)

        for launch in (ends, goes_on, without_the_lock):
            with self.subTest(launch.__name__):
                app = self.build(launch.__name__)
                mine = Path(F.stage_app(app)[0])
                for mark in "ab":
                    F.stage_app(self.build(launch.__name__ + mark))
                self.let_go()
                there = mine.stat().st_ino
                waits: list[float] = []
                asked = 0

                def answer(
                    app: Path = app,
                    launch: Callable = launch,
                    mine: Path = mine,
                    waits: list[float] = waits,
                ) -> set[str]:
                    nonlocal asked
                    asked += 1
                    if asked == 2:
                        began = time.monotonic()
                        pid, told = self.child(lambda say: launch(app, say))
                        self.assertEqual(Path(told.recv()), mine)
                        waits.append(time.monotonic() - began)
                        if launch is not goes_on:
                            os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
                    return set()

                with mock.patch.object(F, "_session_app_dirs", answer):
                    out = F.prune_staged(BID)
                self.assertEqual((asked, out["errors"]), (2, 0))
                self.assertTrue(whole(mine))
                self.assertEqual(mine.stat().st_ino, there, "not a new one")
                if launch is not without_the_lock:
                    self.assertLess(waits[0], 1.5, "the launch waited for the core")
                for d in self.apps.iterdir():
                    shutil.rmtree(d, ignore_errors=True)

    def test_a_launch_that_ends_while_the_core_answers_keeps_its_copy(self) -> None:
        """it was given the copy before the cleanup came, and has its session only after the core has looked"""
        mine = Path(F.stage_app(self.build("mine"))[0])
        for mark in "ab":
            F.stage_app(self.build(mark))
        asked: list[int] = []

        def answer() -> set[str]:
            asked.append(1)
            if len(asked) > 1:
                self.let_go()
            return set()

        for d in [d for d in F._HELD if d != str(mine)]:
            os.close(F._HELD.pop(d))
        with mock.patch.object(F, "_session_app_dirs", answer):
            self.assertEqual(F.prune_staged(BID)["staged_removed"], 0)
        self.assertTrue(whole(mine))

    def test_a_copy_is_locked_while_it_is_removed(self) -> None:
        """so that the cleanup of another launch leaves it alone"""
        d = Path(F.stage_app(self.build("mine"))[0])
        self.let_go()
        real, seen = F._force_rmtree, []

        def remove(p: Path) -> None:
            seen.append(F._sweep_unfinished())
            self.assertTrue(p.exists())
            real(p)

        with mock.patch.object(F, "_force_rmtree", remove):
            self.assertIsNotNone(F._take_copy(d, lambda: False))
        self.assertEqual((seen, self.names()), ([0], []))

    def test_a_launch_without_the_lock_is_known_until_its_session_is_there(
        self,
    ) -> None:
        d = Path(F.stage_app(self.build("mine"))[0])
        self.let_go()
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        F._mark_given(fd, locked=False)
        F._mark_given(fd)  # and one with the lock after it
        os.close(fd)
        self.assertIsNone(F._take_copy(d, lambda: False))
        self.assertTrue(whole(d))
        now = time.time_ns()
        with mock.patch.object(F.time, "time_ns", lambda: now + 2 * F._GIVEN_AHEAD):
            self.assertIsNotNone(F._take_copy(d, lambda: False))
        self.assertFalse(d.exists())

    def test_a_copy_that_was_just_used_counts_as_new(self) -> None:
        old = self.build("old")
        F.stage_app(old)
        for mark in "ab":
            F.stage_app(self.build(mark))
        d = Path(F.stage_app(old)[0])  # back to the build of before
        self.let_go()
        self.assertEqual(F.prune_staged(BID)["staged_removed"], 1)
        self.assertTrue(whole(d))

    def test_the_cleanup_puts_back_what_it_moved_by_mistake(self) -> None:
        """between its last look and the rename: the copy was swapped for another, or given to a launch that does not wait for the lock"""
        real = os.rename

        def swapped(d: Path) -> None:
            real(d, self.root / "old")
            shutil.copytree(self.root / "old", d, symlinks=True)

        def given(d: Path) -> None:
            fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
            F._mark_given(fd, locked=False)
            os.close(fd)

        for meanwhile in (swapped, given):
            with self.subTest(meanwhile.__name__):
                mine = Path(F.stage_app(self.build(meanwhile.__name__))[0])
                for mark in "ab":
                    F.stage_app(self.build(meanwhile.__name__ + mark))
                self.let_go()
                there: list[int] = []

                def rename(
                    a: Path,
                    b: Path,
                    mine: Path = mine,
                    meanwhile: Callable = meanwhile,
                    there: list[int] = there,
                ) -> None:
                    if a == mine and not there:
                        meanwhile(mine)
                        there.append(mine.stat().st_ino)
                    real(a, b)

                with mock.patch.object(F.os, "rename", rename):
                    out = F.prune_staged(BID)
                self.assertEqual((out["staged_removed"], out["errors"]), (0, 0))
                self.assertTrue(whole(mine))
                self.assertEqual([mine.stat().st_ino], there)
                self.assertFalse([n for n in self.names() if n.startswith(".")])
                for d in self.apps.iterdir():
                    shutil.rmtree(d, ignore_errors=True)

    def test_the_state_folder_can_have_two_names(self) -> None:
        d = Path(F.stage_app(self.build("mine"))[0])
        for mark in "ab":
            F.stage_app(self.build(mark))
        self.let_go()
        link = self.root / "link"
        link.symlink_to(self.apps)
        for of_the_phone, of_the_cleanup in ((link, self.apps), (self.apps, link)):
            phone = {"id": "s", "app": {"dir": str(of_the_phone / d.name)}}
            with (
                mock.patch.object(F, "_session_app_dirs", SESSION_APP_DIRS),
                mock.patch.object(
                    F, "_sessions_reserving", lambda p=phone: [("d1", p)]
                ),
                mock.patch.object(F, "APPS", of_the_cleanup),
            ):
                self.assertEqual(F.prune_staged(BID)["staged_removed"], 0)
            with mock.patch.object(F, "APPS", of_the_cleanup):
                F.prune_staged(BID, also_keep=[of_the_phone / d.name])
            self.assertTrue(whole(d))

    def test_a_copy_that_the_cleanup_took_is_made_again(self) -> None:
        made = F._stage_app
        for how, take in {
            "gone": F._force_rmtree,
            "its receipt gone": lambda d: (d / "receipt.json").unlink(),
        }.items():
            with self.subTest(how):
                app = self.build(how)
                taken = []

                def then_taken(
                    path: Path,
                    staging: Path | None,
                    taken: list[Path] = taken,
                    take: Callable[[Path], None] = take,
                ) -> object:
                    given = made(path, staging)
                    if not taken:
                        taken.append(given[0])
                        take(given[0])
                    return given

                with mock.patch.object(F, "_stage_app", then_taken):
                    d = Path(F.stage_app(app)[0])
                self.assertEqual([d], taken)
                self.assertTrue(whole(d))

    def test_a_copy_that_goes_while_a_launch_looks_is_made_again(self) -> None:
        app = self.build("a")
        d = Path(F.stage_app(app)[0])
        self.let_go()
        read, taken = Path.read_bytes, []

        def read_bytes(path: Path) -> bytes:
            if path == d / "receipt.json" and not taken:
                taken.append(path)
                F._force_rmtree(d)
            return read(path)

        with mock.patch.object(Path, "read_bytes", read_bytes):
            self.assertEqual(Path(F.stage_app(app)[0]), d)
        self.assertTrue(taken and whole(d))

    def made_again_before(
        self, how: int, d: Path, also: Callable[[], object]
    ) -> contextlib.AbstractContextManager[object]:
        """fcntl.flock, before whose first lock of the kind HOW on D the copy is taken away and made again by others, who do ALSO"""
        lock, did = fcntl.flock, []

        def flock(fd: int, asked: int) -> None:
            if asked & how and not did and os.path.samestat(os.fstat(fd), os.stat(d)):
                did.append(d)
                shutil.copytree(d, self.root / "again")
                F._force_rmtree(d)
                (self.root / "again").rename(d)
                also()
            lock(fd, asked)

        self.addCleanup(lambda: self.assertTrue(did))
        return mock.patch.object(fcntl, "flock", flock)

    def test_a_launch_holds_the_copy_that_is_there(self) -> None:
        app = self.build("mine")
        d = Path(F.stage_app(app)[0])
        self.let_go()
        with self.made_again_before(fcntl.LOCK_SH, d, lambda: None):
            self.assertEqual(Path(F.stage_app(app)[0]), d)
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        with self.assertRaises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_the_registrations_of_a_copy_that_is_gone_go_too(self) -> None:
        there = Path(F.stage_app(self.build("mine"))[0])
        for key, app in {"here": there, "gone": there.with_name("gone")}.items():
            store = self.root / "lsd-store" / f"app-{key}"
            store.mkdir(parents=True)
            (store / "complete.json").write_text(json.dumps({"app": str(app)}))
        out = F.prune_staged(BID)
        self.assertEqual((out["lsd_removed"], out["errors"]), (1, 0))
        size = len(json.dumps({"app": str(there.with_name("gone"))}))
        self.assertEqual(out["bytes"], size)
        self.assertEqual(os.listdir(self.root / "lsd-store"), ["app-here"])

    def test_the_cleanup_takes_only_the_copy_it_has_locked(self) -> None:
        d, digest, _ = F.stage_app(self.build("mine"))
        for mark in "ab":
            F.stage_app(self.build(mark))
        self.let_go()
        with self.made_again_before(
            fcntl.LOCK_EX, Path(d), lambda: F._hold_copy(d, digest)
        ):
            self.assertEqual(F.prune_staged(BID)["staged_removed"], 0)
        self.assertTrue(whole(Path(d)), "another launch holds the new one")

    def test_a_launch_that_was_killed_after_it_started_its_device_keeps_its_copy(
        self,
    ) -> None:
        d = Path(F.stage_app(self.build("mine"))[0])
        for mark in "ab":
            F.stage_app(self.build(mark))
        self.let_go()
        young = {"id": "s", "t_up": time.time(), "app": {"dir": str(d)}}
        with (
            mock.patch.object(F, "_session_app_dirs", SESSION_APP_DIRS),
            mock.patch.object(F, "_sessions_reserving", SESSIONS_RESERVING),
            mock.patch.object(F, "stored_sessions", lambda _: {"d1": young}),
        ):
            F.prune_staged(BID)  # its supervisor has not named itself yet
            self.assertTrue(whole(d))
            young["t_up"] -= 3600
            F.prune_staged(BID)
            self.assertFalse(d.exists(), "it never came up")

    def test_a_lock_that_stays_does_not_stop_a_launch(self) -> None:
        app = self.build("a")
        d = Path(F.stage_app(app)[0])
        self.let_go()
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        t = time.monotonic()
        self.assertEqual(Path(F.stage_app(app)[0]), d)
        self.assertLess(time.monotonic() - t, 10)
        os.close(fd)  # the phone of that app goes down, this launch has no session yet
        self.let_go()
        self.assertIsNone(F._take_copy(d, lambda: False))
        self.assertTrue(whole(d))

    # ---- what ended launches left

    def half(self, name: str) -> Path:
        """an unfinished copy of a system app: its folders are read-only"""
        app = self.apps / name / "expanded" / "Runner.app"
        app.mkdir(parents=True)
        (app / "Info.plist").write_text("x")
        app.chmod(0o555)
        return self.apps / name

    def test_a_copy_that_another_launch_still_writes_stays(self) -> None:
        # its name says nothing: a kernel without pidfs inodes, or a process of another pid namespace
        name = self.apps / ".stage-999999999-0"

        def write(say: Connection) -> None:
            F_stage().lock_folder(name, F.rmtree_staged)
            (name / "expanded").mkdir()
            say.send("writing")
            say.recv()

        pid, told = self.child(write)
        self.assertEqual(told.recv(), "writing")
        F.prune_staged(BID)
        self.assertTrue((name / "expanded").is_dir())
        self.end(pid)
        F.prune_staged(BID)
        self.assertEqual(self.names(), [], "killed in the middle: gone")

    def test_a_folder_that_was_swept_before_it_was_locked_is_made_again(self) -> None:
        name, lock, swept = self.apps / ".stage-999999999-1", fcntl.flock, []

        def flock(fd: int, how: int) -> None:
            if not swept:
                swept.append(name)
                name.rmdir()
            lock(fd, how)

        with mock.patch.object(fcntl, "flock", flock):
            fd = F_stage().lock_folder(name, F.rmtree_staged)
        self.addCleanup(os.close, fd)
        self.assertEqual((swept, os.fstat(fd).st_ino), ([name], name.stat().st_ino))

    def test_two_sweeps_of_one_copy_do_not_stop_each_other(self) -> None:
        half, unlink, others = self.half(".stage-999999999-1"), os.unlink, []

        def second(name: str, *, dir_fd: int | None = None) -> None:
            if not others:  # the other sweep takes this file first
                others.append(name)
                with contextlib.suppress(PermissionError):
                    unlink(name, dir_fd=dir_fd)
                raise FileNotFoundError(errno.ENOENT, "gone", name)
            unlink(name, dir_fd=dir_fd)

        (half / "receipt.json").write_text("x")
        (half / "expanded" / "Runner.app").chmod(0o755)
        with mock.patch.object(os, "unlink", second):
            F.prune_staged(BID)
        self.assertEqual((len(others), self.names()), (1, []))

    # ---- the live slot of `up --dev`: made as .<bundle id>-live-<device>.next-<pid>, and .old-<pid> is the one it replaced

    ODD = ("mine", "stage-tool", "prune-tool", "stage-12", "prune-0123456789ab")

    def test_a_slot_that_another_launch_still_makes_stays(self) -> None:
        slots = [self.apps / f".{b}-live-d1.next-999999999" for b in self.ODD]

        def make(say: Connection) -> None:
            for slot in slots:
                F_stage().lock_folder(slot, F.rmtree_staged)
                (slot / "expanded").mkdir()
            say.send("writing")
            say.recv()

        pid, told = self.child(make)
        self.assertEqual(told.recv(), "writing")
        F.prune_staged(BID)
        self.assertEqual(self.names(), sorted(s.name for s in slots))
        self.end(pid)
        F.prune_staged(BID)
        self.assertEqual(self.names(), [], "killed in the middle: gone")

    def test_a_slot_is_locked_while_it_is_made_and_free_when_it_is_there(self) -> None:
        copy, seen = shutil.copy2, []

        def free(d: Path) -> bool:
            fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            finally:
                os.close(fd)
            return True

        def copy2(src: Path, dst: Path) -> None:
            seen.append(free(next(self.apps.glob(".*.next-*"))))
            copy(src, dst)

        with mock.patch.object(shutil, "copy2", copy2):
            d = Path(F._stage_live(self.build("a"))[0])
        self.assertEqual((set(seen), free(d)), ({False}, True))

    def test_a_slot_that_is_swapped_stays_while_its_process_may_run(self) -> None:
        """an older kit locks neither name, and a swap that fails puts the old one back"""
        for pid in (os.getppid(), 1, 999999999, 10**30):
            self.half(f".{BID}-live-d1.next-{pid}")
            self.half(f".{BID}-live-d1.old-{pid}")
        F.prune_staged(BID)
        self.assertEqual(
            self.names(),
            sorted(
                f".{BID}-live-d1.{word}-{pid}"
                for word in ("next", "old")
                for pid in (os.getppid(), 1)
            ),
        )

    def test_other_hidden_names_beside_a_slot_stay(self) -> None:
        names = sorted(
            f".{BID}{rest}"
            for rest in (
                "-live-d1.ids.json",
                "-live-d1.next",
                "-live-d1.old-7x",
                ".old-7",
                "-live-d1.new-7",
            )
        )
        for name in names:
            self.half(name)
        F.prune_staged(BID)
        self.assertEqual(self.names(), names)

    def slot(self, mark: str) -> Path:
        d = Path(F.stage_live(self.build(mark))[0])
        self.assertEqual((d / "expanded" / "Runner.app" / "Runner").read_text(), mark)
        return d

    def test_an_edit_leaves_nothing_behind(self) -> None:
        """its app has a read-only folder, as iOS's own apps and Bazel's products have"""
        for mark in "abcd":
            d = self.slot(mark)
        self.assertEqual(self.names(), sorted((d.name, f".{d.name}.ids.json")))
        self.assertTrue(whole(d))

    # ---- an edit (`relaunch --app`) of a phone that is up: it runs from the folder of its slot, whatever the name of that folder is by then

    STEPS = frozenset(
        ("os.mkdir", "os.rename", "os.rmdir", "os.remove", "os.link", "os.chmod")
        + ("shutil.copyfile", "ctypes.dlsym", "shown")
    )

    def phone(self, d: Path) -> Path:
        """a phone that runs from D, its slot: what it sees of its copy. Its record names the copy its `up` made, as it does until an edit
        came to its end"""
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        self.phones[:] = [("solo", self.record())]
        return Path(f"/proc/self/fd/{fd}")

    def record(self, **more: object) -> dict[str, object]:
        of_its_up = str(self.apps / f"{BID}-0123456789ab")
        return {"device": None, "app": {"bundle_id": BID, "dir": of_its_up}, **more}

    def edit(self, app: Path, shown: Callable[..., None] = lambda *_: None) -> None:
        """`relaunch --app APP` up to the restart of the app. SHOWN is where the phone is shown what its slot holds now"""
        with (
            mock.patch.object(F, "_device_host", return_value=True),
            mock.patch.object(F, "_resolve_caller_app", lambda _args, name: name),
            mock.patch.object(F, "_launch_module", side_effect=OSError("no rules")),
            mock.patch.object(F, "show_to_tree", shown),
        ):
            F._relaunch_stage_locked(
                {"app": {"bundle_id": BID}}, SimpleNamespace(app=str(app))
            )

    def killed_at(self, step: int, app: Path) -> str | None:
        """an edit in a process of its own that is killed before the STEPth thing it changes on the disk. Answers what that was, 'shown'
        behind it once the phone had been shown the new copy; None when the edit was done before"""

        def edit(say: Connection) -> None:
            self.let_go()
            n, shown = 0, ""

            def count(event: str, _args: object) -> None:
                nonlocal n
                if event in self.STEPS and (n := n + 1) == step:
                    say.send(event + shown)
                    os.kill(os.getpid(), signal.SIGKILL)

            def show(*_: object) -> None:
                nonlocal shown
                sys.audit("shown")
                shown = " shown"

            sys.addaudithook(count)
            self.edit(app, show)
            say.send(None)

        pid, told = self.child(edit)
        what: str | None = told.recv()
        os.waitpid(pid, 0)
        return what

    def test_an_edit_that_is_killed_at_any_step_costs_the_phone_nothing(self) -> None:
        old, new = self.build("a", files=1), self.build("b", files=1)
        d, exchange = Path(F.stage_live(old)[0]), F_stage().exchange
        can = exchange(old, new) and exchange(old, new)  # there and back
        for one_step in (True, False):
            seen: list[str] = []
            with contextlib.ExitStack() as stack:
                if not one_step:
                    stack.enter_context(
                        mock.patch.object(F_stage(), "exchange", lambda _a, _b: False)
                    )
                for step in range(1, 1000):
                    self.phones.clear()
                    F.stage_live(old)
                    self.let_go()
                    before = self.phone(d)
                    what = self.killed_at(step, new)
                    if what is None:
                        break
                    seen.append(what)
                    for when in ("killed", "after the next up of another app"):
                        at = f"{one_step=} {step=} {what}: {when}"
                        sees = d if what.endswith(" shown") else before
                        self.assertTrue(whole(sees), at)
                        F.prune_staged("com.example.another")
                    self.assertTrue(whole(d), at)
                    self.phones.clear()  # the phone is down
                    F.prune_staged("com.example.another")
                    self.assertEqual(
                        self.names(), sorted((d.name, f".{d.name}.ids.json")), at
                    )
            renames = 0 if one_step and can else 2
            self.assertEqual(seen.count("os.rename"), renames, seen)
            self.assertEqual(seen.count("shown"), 1, seen)
            self.assertIn("os.remove shown", seen)

    def test_a_copy_beside_a_slot_stays_only_while_its_phone_is_up(self) -> None:
        """whatever build it is: a relaunch that failed or was stopped has shown the phone a build that no record names"""
        d = self.slot("a")
        finished = [
            shutil.copytree(self.slot(mark), self.apps / f".{d.name}.{word}-999999999")
            for mark, word in (("b", "next"), ("c", "old"))
        ]
        half = self.half(f".{d.name}.next-999999998")
        self.phone(d)
        F.prune_staged("com.example.another")
        self.assertEqual([whole(p) for p in finished], [True, True])
        self.assertFalse(half.exists(), "it never was in the slot")
        self.assertEqual((d / "expanded/Runner.app/Runner").read_text(), "c")
        for others in (
            [],
            [("d2", self.record(device="d2"))],
            [("solo", self.record(app={"bundle_id": "com.example.another"}))],
            [("solo", self.record(standby={"claimed_at": None}))],  # after its down
        ):
            for p in finished:
                shutil.copytree(d, p, dirs_exist_ok=True)
            self.phones[:] = [("solo", self.record(standby={"claimed_at": 7.0}))]
            F.prune_staged("com.example.another")
            self.assertEqual([p.exists() for p in finished], [True, True])
            self.phones[:] = others
            F.prune_staged("com.example.another")
            self.assertEqual([p.exists() for p in finished], [False, False], others)

    def test_only_what_was_moved_out_of_a_slot_goes_back(self) -> None:
        """killed between the two renames: .next- is the build that no phone has seen"""
        d = self.slot("a")
        self.let_go()
        self.phone(d)
        new = self.apps / f".{d.name}.next-999999999"
        shutil.copytree(d, new)
        aside = d.rename(self.root / "aside")
        F.prune_staged("com.example.another")
        self.assertEqual((new.exists(), d.exists()), (True, False))
        old = aside.rename(self.apps / f".{d.name}.old-999999999")
        with mock.patch.object(os, "rename", side_effect=OSError(errno.EIO, "no")):
            F.prune_staged("com.example.another")
        self.assertEqual((new.exists(), old.exists(), d.exists()), (True, True, False))
        F.prune_staged("com.example.another")
        self.assertEqual((new.exists(), old.exists(), d.exists()), (True, False, True))

    def test_nothing_goes_while_nobody_can_say_what_the_phones_run(self) -> None:
        left = self.half(f".{BID}-live-d1.old-999999999")
        with mock.patch.object(F, "_session_app_dirs", side_effect=OSError("no core")):
            self.assertEqual(F._sweep_unfinished(), 0)
        self.assertTrue(left.exists())

    def test_an_edit_beside_a_sweep_that_puts_a_copy_back(self) -> None:
        """a copy of an earlier edit is on its way back to the slot while this one is between its two renames"""
        d, real, others = self.slot("a"), os.rename, []
        self.phone(d)
        shutil.copytree(d, self.apps / f".{d.name}.old-999999999")

        def sweep(say: Connection) -> None:
            F.prune_staged("com.example.another")
            say.send("swept")

        def rename(src: Path, dst: Path) -> None:
            if ".next-" in str(src):
                pid, told = self.child(sweep)
                told.poll(0.5)
                others.append(pid)
            real(src, dst)

        with (
            mock.patch.object(F_stage(), "exchange", lambda _a, _b: False),
            mock.patch.object(os, "rename", rename),
        ):
            self.edit(self.build("b"))
        os.waitpid(others[0], 0)
        self.assertEqual((d / "expanded/Runner.app/Runner").read_text(), "b")

    def test_an_edit_that_fails_leaves_the_slot_as_it_was(self) -> None:
        d, app, real = self.slot("a"), self.build("b"), os.rename
        sees = self.phone(d)

        def no_new_one(src: Path, dst: Path) -> None:
            if ".next-" in str(src):
                raise OSError(errno.EIO, "no")
            real(src, dst)

        full = OSError(errno.ENOSPC, "full")
        for module, name, how in (
            (shutil, "copy2", full),
            (os, "rename", no_new_one),
        ):
            with (
                self.subTest(name),
                mock.patch.object(F_stage(), "exchange", lambda _a, _b: False),
                mock.patch.object(module, name, side_effect=how),
                self.assertRaises(OSError),
            ):
                self.edit(app)
            self.assertEqual(self.names(), sorted((d.name, f".{d.name}.ids.json")))
            self.assertEqual((d / "expanded/Runner.app/Runner").read_text(), "a")
            self.assertTrue(whole(d) and whole(sees))

    def test_an_edit_that_ends_after_the_swap_leaves_the_phone_its_files(self) -> None:
        """a Ctrl-C right after the swap, and a phone that could not be shown the new copy. The same edit once more is a whole one"""
        real = F_stage().exchange

        def stopped(a: Path, b: Path) -> bool:
            real(a, b)
            raise KeyboardInterrupt

        def refused(*_: object) -> None:
            raise F.Fail("launch-failed", "cannot show it")

        for mark, end in (("b", KeyboardInterrupt), ("c", F.Fail)):
            with self.subTest(end.__name__):
                d, app = self.slot("a" + mark), self.build(mark)
                self.let_go()
                sees = self.phone(d)
                with (
                    mock.patch.object(
                        F_stage(),
                        "exchange",
                        stopped if end is KeyboardInterrupt else real,
                    ),
                    self.assertRaises(end),
                ):
                    self.edit(app, refused)
                self.assertTrue(whole(sees) and whole(d))
                show = mock.Mock()
                self.edit(app, show)
                self.assertEqual(show.call_args.args[1], [("apps", d.name)])
                self.assertEqual((d / "expanded/Runner.app/Runner").read_text(), mark)
                self.assertEqual(self.names(), sorted((d.name, f".{d.name}.ids.json")))
                self.phones.clear()

    def test_two_names_are_swapped_in_one_step_or_not_at_all(self) -> None:
        exchange, a, b = F_stage().exchange, self.half("a"), self.half("b")
        inodes = a.stat().st_ino, b.stat().st_ino
        self.assertFalse(exchange(a, self.apps / "c"))
        with mock.patch.object(F_stage().ctypes, "CDLL", return_value=object()):
            self.assertFalse(exchange(a, b), "a C library without the call")
        self.assertEqual((a.stat().st_ino, b.stat().st_ino), inodes)
        if not exchange(a, b):
            self.skipTest("this file system has no such step")
        self.assertEqual((b.stat().st_ino, a.stat().st_ino), inodes)

    def test_what_a_launch_of_the_same_number_left_is_no_obstacle(self) -> None:
        d, exchange = self.slot("a"), F_stage().exchange
        for mark, step in (("b", exchange), ("c", lambda _a, _b: False)):
            for word in ("next", "old"):
                self.half(f".{d.name}.{word}-{os.getpid()}")
            with mock.patch.object(F_stage(), "exchange", step):
                self.slot(mark)
            self.assertEqual(self.names(), sorted((d.name, f".{d.name}.ids.json")))

    def test_a_sweep_removes_only_the_folder_it_has_locked(self) -> None:
        half = self.half(".stage-999999999-7")
        with mock.patch.object(F, "_is_at", lambda fd, path: False):
            F.prune_staged(BID)
        self.assertTrue(half.exists())

    def test_a_copy_of_an_older_kit_that_is_still_written_stays(self) -> None:
        ino = F.SS.pidfs_inode(os.getppid())
        assert ino is not None
        live = self.half(f".stage-{os.getppid()}-{ino}")  # no lock: only its name
        dead = self.half(f".stage-{os.getppid()}-{ino + 1}")
        F.prune_staged(BID)
        self.assertEqual((live.exists(), dead.exists()), (True, False))

    def test_what_another_account_keeps_shut_stays_and_is_no_error(self) -> None:
        shut = self.half(".stage-999999999-7")
        shut.chmod(0)
        self.addCleanup(shut.chmod, 0o700)
        if os.access(shut, os.R_OK):
            self.skipTest("root opens everything")
        self.assertEqual(F.prune_staged(BID)["errors"], 0)
        self.assertTrue(shut.exists())

    def test_after_the_machine_stopped_the_halves_go_and_the_whole_stay(self) -> None:
        d = Path(F.stage_app(self.build("a"))[0])
        slot = self.apps / f"{BID}-live-d1"
        shutil.copytree(d, slot)
        self.let_go()
        before = {
            p: p.stat().st_ino for x in (d, slot) for p in [x, *sorted(x.rglob("*"))]
        }
        self.sessions.add(str(slot))
        for name in (
            ".stage-999999999-7",
            ".stage-999999999-7-old",
            f".prune-{BID}-0123456789ab-999999999",
        ):
            self.half(name)
        F.prune_staged("com.example.another")  # the next `up`, of any app
        self.assertEqual(self.names(), sorted((d.name, slot.name)))
        self.assertEqual({p: p.stat().st_ino for p in before}, before)
        self.assertTrue(whole(d) and whole(slot))


def F_stage() -> ModuleType:
    import frostline_appstage

    return frostline_appstage


def stage(path: Path, remove: Callable[[Path], None]) -> object:
    return F_stage().stage_app(path, F.APPS, None, remove, F.Fail)


if __name__ == "__main__":
    unittest.main()
