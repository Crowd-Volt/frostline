"""`frostline gc` lists the launches' copies of apps that nothing needs any more, with their app and age, and removes those with --yes: never one
that a phone uses, a launch holds or a kept run points to, also when that launch begins after the list was made.
Run: python3 -m unittest canon/stack/tools/tests/test_gc_app_copies.py"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import multiprocessing as mp
import os
import plistlib
import re
import shutil
import tempfile
import time
import unittest
from collections.abc import Callable
from multiprocessing.connection import Connection
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import frostline_appstage
import frostline_errors as ERR
import frostline_gc as GC
import frostline_human
from _run_gc import F, run_gc
from session_store_fake import FakeSessions, session_store

HOUR = 3600.0
ZEROS = "0" * 12


class Copies(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve() / "state"
        self.apps, self.registry = self.state / "frostline-apps", self.state / "apps"
        self.apps.mkdir(parents=True)
        self.registry.mkdir()
        self.store = self.enterContext(session_store(FakeSessions()))
        for name, value in {
            "APPS": self.apps,
            "R": self.state,
            "RUNS": self.state / "runs",
            "CFG": SimpleNamespace(state=self.state, protected=self.state / "own"),
            "DEVICE": "d9",
            "INSTALLED": False,
            "_verdict_helper": lambda: None,
            "supervisor_alive": lambda s: s.get("alive") is True,
        }.items():
            self.enterContext(mock.patch.object(F, name, value))
        self.enterContext(
            mock.patch.object(GC, "unused_caches", lambda *_, **__: ({}, False))
        )
        self.addCleanup(self.let_go)

    def let_go(self) -> None:
        """what the end of a launch step does"""
        for fd in F._HELD.values():
            os.close(fd)
        F._HELD.clear()

    def app(self, bundle: str, mark: str = "1", home: Path | None = None) -> Path:
        """an app that is filed, or lies in HOME"""
        app = (home or self.registry) / f"{bundle.rsplit('.', 1)[-1].title()}.app"
        if app.exists():
            self.forget(app)
        app.mkdir(parents=True)
        (app / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleIdentifier": bundle, "CFBundleExecutable": "x"})
        )
        (app / "x").write_text(mark)
        (app / "en.lproj").mkdir()
        (app / "en.lproj" / "a.strings").write_text("a" * 5000)
        (app / "en.lproj").chmod(0o555)  # as a system app's, and a copy keeps it
        self.addCleanup(self.writable, app)
        return app

    @staticmethod
    def writable(app: Path) -> None:
        with contextlib.suppress(OSError):
            (app / "en.lproj").chmod(0o755)

    def forget(self, app: Path) -> None:
        """`frostline app remove`"""
        self.writable(app)
        shutil.rmtree(app)

    def started(self, app: Path, device: str | None = None) -> Path:
        """the copy that a launch of APP made, the live slot of DEVICE when it was an `up --dev`, once the launch step is over"""
        if device is None:
            d = F.stage_app(app)[0]
        else:
            with mock.patch.object(F, "DEVICE", device):
                d = F.stage_live(app)[0]
        self.let_go()
        self.aged(Path(d), 30)
        self.addCleanup(self.writable, Path(d) / "expanded" / app.name)
        return Path(d)

    @staticmethod
    def aged(d: Path, hours: float) -> None:
        os.utime(d, (time.time() - hours * HOUR, time.time() - hours * HOUR))

    def runs(self, device: str, d: Path, *, alive: bool, ended: float = 0) -> None:
        """the session of a phone that runs from the copy D, or that ended so many hours ago"""
        at = time.time() - max(ended, 1) * HOUR
        doc: dict[str, Any] = {"id": f"s-{device}", "t_up": at, "app": {"dir": str(d)}}
        doc |= {"state": "ready" if alive else "ended", "alive": alive}
        if not alive:
            doc["ended"] = time.time() - ended * HOUR
        self.store.docs[device] = doc

    def kept_run(self, d: Path) -> None:
        """a kept flow run whose phone ran from the copy D"""
        receipt = hashlib.sha256((d / "receipt.json").read_bytes()).hexdigest()
        self.store.run_copies.append({"dir": str(d), "receipt_sha256": receipt})

    def gc(self, *words: str) -> dict[str, Any]:
        with contextlib.redirect_stderr(None):
            return run_gc(F.parser().parse_args(["gc", *words]))

    def listed(self) -> set[Path]:
        got = self.gc().get("app_copies") or {"copies": []}
        return {Path(x["path"]) for x in got["copies"]}

    def there(self) -> set[Path]:
        return set(self.apps.iterdir())


class WhatGoes(Copies):
    def test_the_copies_of_an_app_that_is_not_filed_any_more(self) -> None:
        gone, filed = self.app("com.example.gone"), self.app("com.example.filed")
        left, kept = self.started(gone), self.started(filed)
        self.assertEqual(self.listed(), set())
        self.forget(gone)
        self.assertEqual(self.listed(), {left})
        self.assertEqual(self.there(), {left, kept}, "a list removes nothing")
        out = self.gc("--yes")["app_copies"]
        self.assertEqual((out["count"], out["left"]), (1, []))
        self.assertEqual(self.there(), {kept})

    def test_the_edit_copy_of_a_phone_that_is_down(self) -> None:
        app = self.app("com.example.edited")
        slots = {d: self.started(app, d) for d in ("up", "down", "just-now", "solo")}
        self.runs("up", slots["up"], alive=True)
        self.runs("down", slots["down"], alive=False, ended=5)
        self.runs("just-now", slots["just-now"], alive=False, ended=0.1)
        self.assertEqual(self.listed(), {slots["down"], slots["solo"]})
        self.gc("--yes")
        left = {d for d in self.there() if not d.name.startswith(".")}
        self.assertEqual(left, {slots["up"], slots["just-now"]})
        hashes = {d.name for d in self.there() if d.name.startswith(".")}
        self.assertEqual(hashes, {f".{d.name}.ids.json" for d in left})

    def test_the_edit_copy_of_a_private_phone_names_neither_it_nor_its_app(
        self,
    ) -> None:
        """`up --private`: the copy goes as any other does, and only who holds the key hears whose it is"""
        words, key = self.state / "private" / "devices", self.state / "key"
        words.mkdir(parents=True)
        key.write_text("k" * 43)
        key.chmod(0o600)
        word = {"id": "w1", "sum": hashlib.sha256(b"k" * 43).hexdigest()}
        (words / "hush-1.json").write_text(json.dumps(word))
        slot = self.started(self.app("com.example.whisper"), "hush-1")
        other = self.started(self.app("com.example.edited"), "d2")
        with mock.patch.dict(os.environ, {"FROSTLINE_DEVICE_KEY": str(key)}):
            self.assertEqual(self.listed(), {slot, other})
        with mock.patch.object(F, "_take_copy", lambda *_: None):  # needed by now
            left = self.gc("--yes")
        for out in (self.gc(), left, self.gc("--yes")):
            out = ERR.settled(out)
            said = json.dumps(out) + "\n".join(frostline_human.r_gc(F.UIO, out, None))
            self.assertNotIn("hush", said)
            self.assertNotIn("hisper", said)
            self.assertIn("a private device", said)
            self.assertIn("com.example.edited", said)
        self.assertEqual({d for d in self.there() if d.is_dir()}, set())

    def test_a_running_phone_keeps_its_slot_whatever_it_runs(self) -> None:
        """a `relaunch --app` has the new slot before the session names it"""
        app = self.app("com.example.edited")
        slot, first = self.started(app, "d1"), self.started(app)
        self.forget(app)
        self.runs("d1", first, alive=True)
        self.assertEqual(self.listed(), set())
        self.assertTrue(slot.is_dir())

    def test_the_solo_phone_has_a_slot_too(self) -> None:
        app = self.app("com.example.edited")
        slot, first = self.started(app, "solo"), self.started(app)
        self.assertEqual(self.listed(), {slot})
        self.runs(F.SS.SOLO, first, alive=True)
        self.assertEqual(self.listed(), set())

    def test_a_pinned_run_and_a_kept_flow_run_keep_theirs(self) -> None:
        app = self.app("com.example.gone")
        pinned = self.started(app)
        self.app("com.example.gone", "2")
        flow, slot = self.started(app), self.started(app, "d2")
        self.forget(app)
        self.runs("d1", pinned, alive=False, ended=50)
        run = self.state / "runs/one"
        run.mkdir(parents=True)
        (run / "PINNED").write_text("")
        self.store.docs["d1"]["run"] = str(run)
        self.kept_run(flow)
        self.kept_run(slot)
        self.assertEqual(self.listed(), set())
        (run / "PINNED").unlink()
        self.assertEqual(self.listed(), {pinned})

    def test_a_slot_that_holds_another_build_than_the_runs(self) -> None:
        """`up --state` would not take it, so the run does not keep it"""
        slot = self.started(self.app("com.example.edited"), "d2")
        self.kept_run(slot)
        self.assertEqual(self.listed(), set())
        self.assertEqual(self.started(self.app("com.example.edited", "2"), "d2"), slot)
        self.assertEqual(self.listed(), {slot})

    def test_copies_of_what_is_no_filed_app_stay_while_it_is_there(self) -> None:
        """iOS's own Settings, and the copy of a copy that a prepared phone starts from"""
        home = self.state.parent / "RuntimeRoot"
        own = self.started(self.app("com.example.settings", home=home))
        again = self.started(own / "expanded" / "Settings.app")
        self.assertNotEqual(again, own)
        self.assertEqual(self.listed(), {again})
        self.forget(home / "Settings.app")  # an older kit's, which was removed
        self.assertEqual(self.listed(), {own, again})

    def test_what_is_no_finished_copy_is_not_its_business(self) -> None:
        copy = self.started(self.app("com.example.gone"))
        self.forget(self.registry / "Gone.app")
        others = {
            self.apps / name
            for name in (
                f"xct-Suite-{ZEROS}",
                ".stage-1-2",
                f"com.example.other-{ZEROS}",
            )
        }
        for d in others:
            shutil.copytree(copy, d)
        (self.apps / f"com.example.gone-{'a' * 12}").mkdir()  # no receipt
        (self.apps / f"com.example.gone-{'b' * 12}").symlink_to(copy)
        self.assertEqual(self.listed(), {copy})

    def test_no_copy_goes_when_the_core_cannot_say_what_runs_need(self) -> None:
        """a core of an older kit does not know the question: gc does the rest, as it did before"""
        copy = self.started(self.app("com.example.gone"))
        self.forget(self.registry / "Gone.app")
        call = self.store.call

        def refuses(
            verb: str,
            args: dict[str, Any],
            store: str,
            what: str,
            wait_s: float | None = None,
        ) -> dict[str, Any]:
            if args.get("action") == "run-copies":
                raise F.SS.CC.CoreCallError(5, "no")
            return call(verb, args, store, what, wait_s)

        with mock.patch.object(F.SS.CC, "core_call", refuses):
            for words in ((), ("--yes",)):
                out = self.gc(*words)
                self.assertTrue(out["ok"])
                self.assertEqual(
                    (out["app_copies"]["count"], out["app_copies"]["left"]), (0, [])
                )
                self.assertRegex(out["app_copies"]["error"], "this core did not say")
                self.assertIn("kept", out)
                said = "\n".join(frostline_human.r_gc(F.UIO, ERR.settled(out), None))
                self.assertRegex(
                    said, "(?m)^copies of apps: left out, as this core did not"
                )
                self.assertNotIn("removes exactly this list", said)
        self.assertTrue(copy.is_dir())

    def test_a_core_that_ends_in_the_middle(self) -> None:
        """what went is counted, and the rest stays"""
        first, second = (self.started(self.app(f"com.example.{x}"), "d1") for x in "ab")
        real, asked = F._copies_in_use, []

        def in_use() -> tuple[set, set]:
            asked.append(1)
            if len(asked) > 3:  # the list, the list of --yes, the first copy
                raise F.SS.SessionStoreError(5, "no answer")
            return real()

        with mock.patch.object(F, "_copies_in_use", in_use):
            out = self.gc("--yes")["app_copies"]
        self.assertEqual(
            (out["count"], [x["why"] for x in out["left"]]), (1, ["no answer"])
        )
        self.assertEqual([first.is_dir(), second.is_dir()], [False, True])

    def test_the_state_folder_can_have_two_names(self) -> None:
        phone, run = self.app("com.example.phone"), self.app("com.example.run")
        a, b = self.started(phone), self.started(run)
        link = self.state.parent / "link"
        link.symlink_to(self.state)
        self.runs("d1", link / "frostline-apps" / a.name, alive=True)
        self.kept_run(link / "frostline-apps" / b.name)
        self.forget(phone)
        self.forget(run)
        for state in (self.state, link):
            with mock.patch.object(F, "APPS", state / "frostline-apps"):
                self.assertEqual(
                    (self.gc("--yes").get("app_copies") or {}).get("count", 0), 0
                )
        self.assertEqual(self.there(), {a, b})
        self.store.docs.clear()
        self.store.run_copies.clear()
        self.assertEqual(self.listed(), {a, b})

    def test_a_copy_that_a_launch_without_the_lock_was_given(self) -> None:
        slot = self.started(self.app("com.example.gone"), "d1")
        fd = os.open(slot, os.O_RDONLY | os.O_DIRECTORY)
        F._mark_given(fd, locked=False)
        os.close(fd)
        self.assertEqual(self.listed(), set())


class ALaunchThatBeginsAfterTheList(Copies):
    def setUp(self) -> None:
        super().setUp()
        self.gone = self.app("com.example.gone")

    def after_the_list(self, begin: Callable[[], object]) -> dict[str, Any]:
        """`gc --yes`, with BEGIN between its list and the removal"""
        real, asked = F.unused_app_copies, []

        def list_then_begin(remove: set[str] | None = None) -> dict[str, Any]:
            if remove is not None:
                begin()
            asked.append(remove)
            return real(remove)

        with mock.patch.object(F, "unused_app_copies", list_then_begin):
            out = self.gc("--yes")
        self.assertEqual(len(asked), 2)
        self.assertEqual(len(asked[1]), 1, "it was in the list")
        return out["app_copies"]

    def elsewhere(self, stage: Callable[[], object]) -> None:
        """STAGE in a launch step of its own process, which goes on until the test ends"""
        ours, theirs = mp.get_context("fork").Pipe()

        def launch(pipe: Connection) -> None:
            stage()
            pipe.send(1)
            pipe.recv()

        p = mp.get_context("fork").Process(target=launch, args=(theirs,))
        p.start()
        self.addCleanup(p.join)
        self.addCleanup(p.kill)
        self.assertTrue(ours.poll(20) and ours.recv())
        self.pipe = ours

    def test_it_is_given_the_copy(self) -> None:
        copy = self.started(self.gone)
        again = self.state.parent / "Gone.app"  # `up PATH` files it, then copies it
        shutil.copytree(self.gone, again)
        self.addCleanup(self.writable, again)
        self.forget(self.gone)

        def up() -> None:
            shutil.copytree(again, self.gone)
            self.assertEqual(Path(F.stage_app(self.gone)[0]), copy)

        out = self.after_the_list(lambda: self.elsewhere(up))
        self.assertEqual((out["count"], out["gb"]), (0, 0))
        self.assertEqual([x["path"] for x in out["left"]], [str(copy)])
        self.assertTrue((copy / "expanded" / "Gone.app" / "x").is_file())

    def test_it_is_given_the_slot(self) -> None:
        slot = self.started(self.gone, "d9")

        def up() -> None:
            self.assertEqual(Path(F.stage_live(self.gone)[0]), slot)

        out = self.after_the_list(lambda: self.elsewhere(up))
        self.assertEqual((out["count"], len(out["left"])), (0, 1))
        self.assertTrue((slot / "expanded" / "Gone.app" / "x").is_file())

    def test_it_is_over_and_its_phone_runs(self) -> None:
        slot = self.started(self.gone, "d1")
        out = self.after_the_list(lambda: self.runs("d1", slot, alive=True))
        self.assertEqual((out["count"], len(out["left"])), (0, 1))
        self.assertTrue(slot.is_dir())

    def while_the_core_answers(self, begin: Callable[[], object]) -> dict[str, Any]:
        """`gc --yes`, with BEGIN after the core was asked who needs the slot, and before its answer is there"""
        real, asked = F._copies_in_use, []

        def in_use() -> tuple[set, set]:
            got = real()
            asked.append(1)
            if len(asked) == 3:  # the list, the list of --yes, the slot
                began = time.monotonic()
                begin()
                self.assertLess(time.monotonic() - began, 1.5, "it waited for the lock")
            return got

        with mock.patch.object(F, "_copies_in_use", in_use):
            out = self.gc("--yes")["app_copies"]
        self.assertEqual(len(asked), 3)
        return out

    def test_the_core_answers_late(self) -> None:
        """the same build, and one that is swapped in; a launch step that is over by then, and one that goes on"""
        for n, (build, over) in enumerate(itertools.product("12", (True, False))):
            self.app("com.example.gone")
            slot = self.started(self.gone, f"d{n}")
            self.app("com.example.gone", build)

            def up(slot: Path = slot) -> None:
                self.assertEqual(Path(F.stage_live(self.gone)[0]), slot)

            def up_and_over(up: Callable = up) -> None:
                up()
                self.let_go()

            def goes_on(up: Callable = up) -> None:
                self.elsewhere(up)

            with (
                self.subTest(build=build, over=over),
                mock.patch.object(F, "DEVICE", f"d{n}"),
            ):
                out = self.while_the_core_answers(up_and_over if over else goes_on)
                self.assertEqual((out["count"], len(out["left"])), (0, 1))
                there = slot / "expanded" / "Gone.app" / "x"
                self.assertEqual(there.read_text(), build)
            self.store.docs[f"d{n}"] = {"id": "s", "t_up": time.time(), "app": {}}

    def test_an_edited_build_is_swapped_in_as_the_slot_is_moved(self) -> None:
        slot = self.started(self.gone, "d9")
        self.app("com.example.gone", "edited")
        real, swapped = os.rename, []

        def rename(a: Path, b: Path) -> None:
            if a == slot and ".prune-" in str(b) and not swapped:
                swapped.append(1)
                self.assertEqual(Path(F.stage_live(self.gone)[0]), slot)
            real(a, b)

        with mock.patch.object(F.os, "rename", rename):
            out = self.gc("--yes")["app_copies"]
        self.assertEqual((swapped, out["count"], len(out["left"])), ([1], 0, 1))
        self.assertEqual((slot / "expanded" / "Gone.app" / "x").read_text(), "edited")
        self.assertFalse([p for p in self.there() if ".prune-" in p.name])

    def test_it_ends_its_step_while_the_copy_is_being_locked(self) -> None:
        slot = self.started(self.gone, "d1")
        real, locked = F.fcntl.flock, []

        def then_the_session_is_written(fd: int, how: int) -> None:
            real(fd, how)
            if how & F.fcntl.LOCK_EX and not locked:
                locked.append(1)
                self.runs("d1", slot, alive=True)

        with mock.patch.object(F.fcntl, "flock", then_the_session_is_written):
            out = self.gc("--yes")["app_copies"]
        self.assertEqual((out["count"], len(out["left"])), (0, 1))
        self.assertTrue(slot.is_dir())

    def test_another_slot_lies_there_by_then(self) -> None:
        """the lock is on the folder that was judged, not on its name"""
        slot = self.started(self.gone, "d1")
        lock = F.fcntl.flock
        old = slot.with_name(".old")

        def swapped_before(fd: int, how: int) -> None:
            if how & F.fcntl.LOCK_EX and not old.exists():
                slot.rename(old)
                shutil.copytree(old, slot)
            lock(fd, how)

        with mock.patch.object(F.fcntl, "flock", swapped_before):
            self.assertIsNone(F._take_copy(slot, lambda: False))
        self.assertTrue((slot / "receipt.json").is_file())

    def test_only_what_was_listed_goes(self) -> None:
        self.started(self.gone, "d1")
        later: list[Path] = []
        out = self.after_the_list(lambda: later.append(self.started(self.gone, "d2")))
        self.assertEqual(out["count"], 1)
        self.assertEqual(self.listed(), set(later))

    def test_a_launch_makes_a_slot_that_went_a_moment_ago(self) -> None:
        slot = self.started(self.gone, "d9")
        self.gc("--yes")
        self.assertFalse(slot.exists())
        self.assertEqual(Path(F.stage_live(self.gone)[0]), slot)
        exchange, swapped = frostline_appstage.exchange, []

        def taken_before(a: Path, b: Path) -> bool:
            F._force_rmtree(slot)
            swapped.append(exchange(a, b))
            return bool(swapped[0])

        self.app("com.example.gone", "2")
        with mock.patch.object(frostline_appstage, "exchange", taken_before):
            self.assertEqual(Path(F.stage_live(self.gone)[0]), slot)
        self.assertEqual(
            (swapped, (slot / "expanded/Gone.app/x").read_text()), ([False], "2")
        )

    def test_a_slot_that_went_under_a_launch_is_made_again(self) -> None:
        hold, asked = F._hold_copy, []

        def taken_first(d: Path, digest: str) -> bool:
            asked.append(d)
            if len(asked) == 1:
                F._force_rmtree(d)
            return hold(d, digest)

        with mock.patch.object(F, "_hold_copy", taken_first):
            slot = Path(F.stage_live(self.gone)[0])
        self.assertEqual((len(asked), slot.is_dir()), (2, True))
        with (
            mock.patch.object(F, "_hold_copy", lambda *_: False),
            self.assertRaises(F.Fail),
        ):
            F.stage_live(self.gone)

    def test_a_removal_that_is_killed_is_finished_by_the_next_launch(self) -> None:
        slot = self.started(self.gone, "d1")
        with (
            mock.patch.object(F, "_force_rmtree", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.gc("--yes")
        self.assertFalse(slot.exists())
        self.assertEqual(F._sweep_unfinished(), 1)
        self.assertEqual({d.name for d in self.there()}, {f".{slot.name}.ids.json"})


class WhatIsSaid(Copies):
    def said(self, *words: str) -> str:
        out = ERR.settled(self.gc(*words))
        return "\n".join(frostline_human.r_gc(F.UIO, out, None))

    def test_app_and_age_and_the_command_for_the_list(self) -> None:
        shop = self.app("com.example.shop")
        for i in range(
            20
        ):  # ZFS counts a file's room only seconds after it was written
            (shop / f"{i}.bin").write_text("x")
        self.started(shop)
        self.started(self.app("com.example.edited"), "d1")
        self.forget(shop)
        said = self.said()
        self.assertRegex(
            said, r"copies of apps that no phone needs: 2 can go, \d+\.\d+ MB"
        )
        for row in (
            r"Shop \(com\.example\.shop\) +30\.0 h .*the app is not filed any more",
            r"Edited \(com\.example\.edited\) +30\.0 h .*the edit copy of d1, which is down",
        ):
            self.assertRegex(said, row)
        self.assertTrue(
            said.endswith(
                "Next:  frostline gc --yes\nHint:  it removes exactly this list"
            ),
            said,
        )
        out = self.gc()
        rooms = [x["bytes"] for x in out["app_copies"]["copies"]]
        self.assertEqual(sum(rooms), out["app_copies"]["bytes"])
        self.assertGreater(rooms[0], rooms[1], "the largest first")
        said = self.said("--yes")
        self.assertRegex(
            said, r"with 2 copies of apps that no phone needed, \d+\.\d+ MB"
        )
        self.assertNotIn("copies of apps", self.said())

    def test_their_room_counts_for_free_to(self) -> None:
        """a copy is made again, a record is not: `--free-to` takes fewer records for it"""
        need: list[float] = []
        plan = GC.plan

        def seen(*args: object, need_bytes: float = 0) -> dict[str, Any]:
            need.append(need_bytes)
            return plan(*args, need_bytes=need_bytes)  # type: ignore[arg-type]

        free = {"count": 1, "bytes": 3e9, "gb": 3.0, "copies": [], "left": []}
        for room in (free, dict(free, gb=0.0)):
            with mock.patch.object(F, "unused_app_copies", lambda *_, r=room: r):
                with mock.patch.object(GC, "plan", seen):
                    out = self.gc("--free-to", "1000000")
                self.assertEqual(out["would_free_gb"], room["gb"])
                self.assertEqual(self.gc("--yes")["freed_gb"], room["gb"])
        self.assertAlmostEqual(need[1] - need[0], 3e9, delta=1e9)

    def test_a_long_list_is_cut_and_says_so(self) -> None:
        app = self.app("com.example.edited")
        for i in range(33):
            self.started(app, f"d{i}")
        said = self.said()
        self.assertEqual(
            len(re.findall(r"the edit copy of d\d+, which is down", said)), 30
        )
        self.assertIn("  ... 3 more (--json for all)", said)

    def test_the_answer_is_json(self) -> None:
        self.started(self.app("com.example.edited"), "d1")
        for words in ((), ("--yes",)):
            json.dumps(ERR.settled(self.gc(*words)))


if __name__ == "__main__":
    unittest.main()
