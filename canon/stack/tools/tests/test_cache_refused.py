"""A shared cache no ordinary launch can take (MEASURED 12-23, a machine right after its kit was changed): the build was made for the view of a
phone that was once started with `noservices`, `status`, `doctor` and `wait --for cache-ready` said ready, and each of eight phones ran without
it. Nobody asked for the right one: two failures from before the machine's change of layout still counted."""

import argparse
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from test_wait import F

WANTED, PUBLISHED = "b" * 64, "c" * 64
LEFT = "ValueError('cccccccccccc: cached image left the view: /System/Library/CoreServices/RawCamera.bundle/RawCamera')"
REFUSED = {
    "state": "not-admitted",
    "key": WANTED,
    "reason": "CacheAbsent('/state/protected/dyld/bbbb')",
    "carry": {"state": "refused", "reason": LEFT},
}


class Machine(unittest.TestCase):
    """an installed kit with a published cache PUBLISHED and launches whose own records say what they got"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(
            dir=os.environ["FROSTLINE_STATE"]
        )  # the guarded reader opens files below the state only
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = self.root / "Preferences.app"
        self.settings.mkdir()
        self.sessions: dict[str, dict[str, Any]] = {}
        self.spawned: list[tuple[str, str]] = []
        self.apart: str | None = None
        self.full: str | None = None
        p = mock.patch.multiple(
            F,
            INSTALLED=True,
            CFG=mock.Mock(home=self.root / "kits/4.12.0-new", protected=self.root),
            BG_RECORD=self.root / "bgcache.json",
            BG_WANT=self.root / "bgcache.want",
            BG_STARTING=self.root / "bgcache.starting",
            BG_LOCK=self.root / "bgcache.lock",
            AGENT_ROOT=self.root,
            stored_sessions=lambda *_: self.sessions,
            own_app_run=lambda s: self.root / s["id"],
            _admitted_shared_cache=lambda: PUBLISHED,
            _uncached_views=dict,
            _cache_tools_problem=lambda: None,
            _cache_apart=lambda: self.apart,
            _cache_no_room=lambda: self.full,
            _runtime_settings_app=lambda: self.settings,
            _cache_spawn=lambda app, variant, why, **_: (
                self.spawned.append((variant, why)) or {"state": "building"}
            ),
        )
        p.start()
        self.addCleanup(p.stop)
        self.publish(PUBLISHED, 100)

    def publish(self, key: str, at: float) -> None:
        receipt = self.root / "dyld" / key / "receipt.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text("{}")
        os.utime(receipt, (at, at))

    def launch(
        self,
        name: str,
        at: float,
        cache: dict[str, Any],
        *,
        view: int = 1482,
        **more: object,
    ) -> dict[str, Any]:
        s = {
            "id": name,
            "device": name,
            "t_up": at,
            "supervisor_cli": str(Path(F.CLI_FILE).resolve()),
            **more,
        }
        (self.root / name).mkdir(exist_ok=True)
        (self.root / name / "result.json").write_text(
            json.dumps({"dyld_cache": cache, "resource_view": {"ls_bundle_dirs": view}})
        )
        self.sessions[name] = s
        return s


class TheStateSaysIt(Machine):
    def test_a_published_cache_the_last_launch_could_not_take_is_not_ready(
        self,
    ) -> None:
        self.launch("one", 200, REFUSED)
        sc = F._shared_cache_state()
        self.assertFalse(F._cache_ready(sc))
        self.assertEqual(sc["next"], F.CACHE_BUILD)
        self.assertEqual(
            sc["refused"], {"device": "one", "at": 200, "key": WANTED, "reason": LEFT}
        )
        self.assertIn("starts slower and takes about four times the memory", sc["note"])
        self.assertIn("RawCamera", sc["note"])
        row = F._doctor_shared_cache() or {}
        self.assertEqual((row["check_status"], row["reason"]), ("warn", LEFT))
        self.assertIn(
            "wait --for cache-ready", row["next"].said()["next"]
        )  # doctor's command for a build that is missing

    def test_it_is_ready_again_when_a_launch_takes_it_or_its_own_is_published(
        self,
    ) -> None:
        self.launch("one", 200, REFUSED)
        self.launch("two", 300, {"state": "admitted", "key": PUBLISHED})
        self.assertTrue(F._cache_ready(F._shared_cache_state()))
        self.launch("three", 400, REFUSED)
        self.assertFalse(F._cache_ready(F._shared_cache_state()))
        self.publish(WANTED, 350)  # there when it started, and refused all the same
        self.assertFalse(F._cache_ready(F._shared_cache_state()))
        self.publish(WANTED, 500)
        self.assertTrue(F._cache_ready(F._shared_cache_state()))

    def test_a_build_for_the_ordinary_phone_ends_the_word_of_a_launch_before_it(
        self,
    ) -> None:
        """what a launch wants may have changed since: the very cache it asked for never comes then"""
        self.launch("one", 200, REFUSED)
        built = {
            "state": "done",
            "variant": "",
            "finished": 300,
            "kit": str(F.CFG.home),
            "result": {"dyld_cache": {"state": "admitted", "key": PUBLISHED}},
        }
        for other in (
            {"variant": "noservices"},
            {"finished": 150},
            {"finished": None, "state": "building"},
            {"kit": "/opt/frostline-kits/another"},
            {"result": {"dyld_cache": {"state": "not-admitted", "key": PUBLISHED}}},
        ):
            with self.subTest(other):
                F._bg_write({**built, **other})
                self.assertFalse(F._cache_ready(F._shared_cache_state()))
        F._bg_write(built)
        self.assertTrue(F._cache_ready(F._shared_cache_state()))
        self.launch("two", 400, REFUSED)
        self.assertFalse(F._cache_ready(F._shared_cache_state()))

    def test_after_two_builds_that_helped_nobody_every_word_is_the_report(self) -> None:
        """`up` and `status` named the wait, the wait `setup`, and `setup` had nothing to do"""
        phone = self.launch("one", 200, REFUSED)
        F._bg_write(
            {
                "state": "done",
                "variant": "",
                "finished": 160,
                "tries": {WANTED: 2},
                "tries_where": {"kit": "4.12.0-new", "apart": False},
            }
        )
        sc = F._shared_cache_state()
        up = F._cache_lazy(phone, None)
        with contextlib.redirect_stderr(io.StringIO()):
            waited = F.cmd_warm_wait(argparse.Namespace(since=0, timeout=20))
        doctor = F._doctor_shared_cache() or {}
        for said in (sc, up, waited, doctor):
            self.assertEqual(said["next"], F.CACHE_REPORT)
        for said in (sc["note"], up["note"], waited["message"], doctor["note"]):
            self.assertIn("two builds of the shared cache did not help", said)
            self.assertIn("RawCamera", said)
        self.assertTrue(sc["refused"]["given_up"])
        self.assertFalse(waited["ok"])
        self.assertEqual(self.spawned, [])

    def test_where_no_cache_is_possible_the_word_is_what_makes_one_possible(
        self,
    ) -> None:
        self.launch("one", 200, REFUSED)
        self.apart = "two file systems"
        self.assertEqual(F._shared_cache_state()["next"], F._bb().ONE_FILE_SYSTEM)

    def test_a_full_disk_takes_no_cache_from_the_phones(self) -> None:
        """`setup` said "without the shared cache" on a machine whose phones take the one that is there"""
        self.full = "no room"
        with mock.patch.object(F, "_admitted_shared_cache", lambda: None):
            asked = F._cache_kick_app(str(self.settings))["shared_cache"]
            self.assertEqual((asked, len(self.spawned)), ({"state": "building"}, 1))
        self.assertEqual(
            F._cache_kick_app(str(self.settings))["shared_cache"]["state"], "admitted"
        )
        self.launch("one", 200, REFUSED)
        F._cache_kick_app(str(self.settings))
        self.assertEqual(len(self.spawned), 2)  # which says why none is made here
        self.full = None
        F._cache_kick_app(str(self.settings))
        self.assertEqual(len(self.spawned), 3)

    def test_two_disks_take_the_cache_from_every_phone(self) -> None:
        """`setup` said nothing when the store had moved to another disk after the build and no phone had started since"""
        self.apart = "two file systems"
        for self.full in (None, "no room"):
            self.spawned.clear()
            F._cache_kick_app(str(self.settings))
            self.assertEqual(len(self.spawned), 1)  # which says what is wrong

    def test_the_last_launch_is_never_one_of_frostlines_own(self) -> None:
        for name, at in (("one", 200), ("build", 300), ("prep", 400)):
            took = {
                "state": "admitted" if name == "one" else "not-admitted",
                "key": PUBLISHED,
            }
            self.launch(name, at, took, app_run="x")
        self.sessions["build"]["device"] = F.BG_DEVICE
        self.sessions["prep"]["device"] = F.LS_DEVICE
        self.assertEqual(F._shared_cache_state()["last_launch"], "admitted")

    def test_a_phone_that_waited_as_a_standby_is_judged_by_its_start(self) -> None:
        self.publish(WANTED, 300)
        self.launch("waited", 200, REFUSED, standby={"claimed_at": 400})
        self.assertTrue(F._cache_ready(F._shared_cache_state()))

    def test_the_fix_of_a_failed_build_is_the_one_it_recorded(self) -> None:
        self.launch("one", 200, REFUSED)
        F._bg_write(
            {
                "state": "failed",
                "result": {"message": "m", "next": "frostline gc --dry-run"},
            }
        )
        self.assertEqual(
            F._shared_cache_state()["next"].said(), {"next": "frostline gc --dry-run"}
        )
        F._bg_write({"state": "done"})
        self.assertEqual(F._shared_cache_state()["next"], F.CACHE_BUILD)

    def test_launches_that_say_nothing_about_an_ordinary_one(self) -> None:
        self.launch("noservices", 200, REFUSED, view=0)
        self.launch("test", 201, REFUSED, xct="/x/config.json")
        self.launch(
            "old-kit",
            202,
            REFUSED,
            supervisor_cli="/opt/frostline-kits/old/stack/tools/frostline.py",
        )
        self.launch("build", 203, REFUSED, device=F.BG_DEVICE)
        self.launch(
            "busy", 204, dict(REFUSED, reason="CacheBusy('another cache operation')")
        )
        self.launch("starting", 205, {})
        (self.root / "gone").mkdir()
        self.sessions["gone"] = dict(
            self.sessions["starting"], id="gone", t_up=206
        )  # no record of its own yet
        self.assertTrue(F._cache_ready(F._shared_cache_state()))

    def test_warm_wait_builds_instead_of_answering_done(self) -> None:
        self.launch("one", 200, REFUSED)

        done = threading.Timer(1.5, self.publish, (WANTED, 300))

        def build(app: str, variant: str, why: str, **_: object) -> dict[str, Any]:
            self.spawned.append((variant, why))
            if not done.is_alive():
                done.start()
            return {"state": "building"}

        with (
            mock.patch.object(F, "_cache_spawn", build),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            out = F.cmd_warm_wait(argparse.Namespace(since=0, timeout=20))
        self.assertTrue(out["ok"])
        self.assertTrue((self.root / "dyld" / WANTED / "receipt.json").exists())
        self.assertEqual([variant for variant, _ in self.spawned], [""])


class TheRightOneIsBuilt(Machine):
    def record(self, **more: object) -> None:
        F._bg_write(
            {
                "app": str(self.settings),
                "variant": "noservices",
                "state": "done",
                **more,
            }
        )

    def tries(self) -> dict[str, int]:
        return F._bg_record().get("tries") or {}

    def test_the_build_after_an_install_is_the_ordinary_phones(self) -> None:
        self.record()
        F._cache_kick_app(str(self.settings))
        self.assertEqual([variant for variant, _ in self.spawned], [""])

    def test_failures_of_another_kit_or_layout_do_not_count(self) -> None:
        here = {"kit": "4.12.0-new", "apart": False}
        for where in (
            None,
            dict(here, kit="canon-4.38.48-old"),
            dict(here, apart=True),
        ):
            with self.subTest(where):
                self.record(
                    tries={WANTED: 2}, **({"tries_where": where} if where else {})
                )
                self.spawned.clear()
                out = F._cache_lazy(
                    self.launch("one", 200, REFUSED, variant="sb941"), None
                )
                self.assertEqual(
                    (out["state"], [v for v, _ in self.spawned]),
                    ("building", ["sb941"]),
                )

    def test_after_two_failures_here_it_says_so_instead_of_building(self) -> None:
        self.record(
            tries={WANTED: 2}, tries_where={"kit": "4.12.0-new", "apart": False}
        )
        out = F._cache_lazy(self.launch("one", 200, REFUSED), None)
        self.assertEqual((out["state"], self.spawned), ("uncached", []))
        self.assertIn("RawCamera", out["note"])
        self.assertEqual(out["next"], F.CACHE_REPORT)

    def test_a_build_no_launch_can_take_is_made_twice_and_not_for_ever(self) -> None:
        for n in range(4):
            built = {"dyld_cache": {"state": "admitted", "key": WANTED}}
            self.record(
                result=built,
                finished=100 + 10 * n,
                **{
                    k: F._bg_record()[k]
                    for k in ("tries", "tries_where")
                    if k in F._bg_record()
                },
            )
            F._cache_lazy(self.launch("one", 105 + 10 * n, REFUSED), None)
        self.assertEqual(
            (len(self.spawned), self.tries()), (1, {WANTED: 2})
        )  # the first of the two was the one it was refused at

    def test_one_build_counts_once_however_many_phones_start_after_it(self) -> None:
        """12-23: after one build, the second of three phones already said that two had not helped"""
        built = {"dyld_cache": {"state": "admitted", "key": WANTED}}
        self.publish(WANTED, 90)
        self.record(variant="", result=built, finished=100, kit=str(F.CFG.home))
        for n in range(3):
            out = F._cache_lazy(self.launch(f"p{n}", 110 + n, REFUSED), None)
            self.assertEqual((out["state"], self.tries()), ("building", {WANTED: 1}))
        self.assertNotIn("two builds", F._shared_cache_state()["note"])
        self.record(**{**F._bg_record(), "finished": 200})
        for n in range(3):
            out = F._cache_lazy(self.launch(f"q{n}", 210 + n, REFUSED), None)
            self.assertEqual((out["state"], self.tries()), ("uncached", {WANTED: 2}))
        self.assertIn("two builds", F._shared_cache_state()["note"])

    def test_a_launch_from_before_the_build_is_no_word_against_it(self) -> None:
        self.record(
            result={"dyld_cache": {"state": "admitted", "key": WANTED}}, finished=300
        )
        F._cache_lazy(self.launch("one", 200, REFUSED), None)
        waited = self.launch("waited", 200, REFUSED, standby={"claimed_at": 400})
        F._cache_lazy(waited, None)
        self.assertEqual(self.tries(), {})

    def test_a_launch_that_took_the_cache_ends_the_count(self) -> None:
        self.record(
            tries={WANTED: 1, "k2": 2},
            tries_where={"kit": "4.12.0-new", "apart": False},
        )
        self.assertIsNone(
            F._cache_lazy(
                self.launch("one", 200, {"state": "admitted", "key": WANTED}), None
            )
        )
        self.assertEqual(self.tries(), {"k2": 2})


if __name__ == "__main__":
    unittest.main()
