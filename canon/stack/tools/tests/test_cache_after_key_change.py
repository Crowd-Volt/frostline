"""#2174: after an upgrade that changes the shared-cache key, a member's `up` starts the build doctor says it starts, and setup's first
launches take turns on a team box instead of running past the launch bound together."""

import argparse
import json
import os
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from test_wait import F

BB = F._bb()  # frostline_bgbuild, imported the way the CLI does

KEY = "ab" * 32
NOT_ADMITTED = {"dyld_cache": {"state": "not-admitted", "key": KEY}}


class UpStartsTheBuild(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.settings = root / "runtime/RuntimeRoot/Applications/Preferences.app"
        self.settings.mkdir(parents=True)
        (self.settings / "Info.plist").write_text("<plist/>")
        (root / "machine.json").write_text(
            json.dumps({"runtime_base": {"path": str(root / "runtime")}})
        )
        p = mock.patch.multiple(
            F,
            R=root,
            AGENT_ROOT=root,
            BG_RECORD=root / "bgcache.json",
            BG_WANT=root / "bgcache.want",
            BG_STARTING=root / "bgcache.starting",
            BG_LOCK=root / "bgcache.lock",
            INSTALLED=True,
            own_app_run=lambda s: "/run",
            _launch_caches=lambda run: NOT_ADMITTED,
            _bg_building=lambda: False,
        )
        p.start()
        self.addCleanup(p.stop)
        self.spawned: list[tuple[str, str]] = []
        q = mock.patch.object(
            F,
            "_cache_spawn",
            lambda app, variant, why, **k: (
                self.spawned.append((app, why)) or {"state": "building"}
            ),
        )
        q.start()
        self.addCleanup(q.stop)

    def test_a_member_with_no_build_record_gets_the_build_from_up(self) -> None:
        # the team box (12-05): setup's first launch failed, so no build ever wrote bgcache.json; `up` started nothing
        self.assertFalse((self.root / "bgcache.json").exists())
        out = F._cache_lazy({"variant": ""}, None)
        self.assertEqual(out["state"], "building")
        self.assertEqual(
            self.spawned, [(str(self.settings), f"no generation for key {KEY[:12]}")]
        )

    def test_a_record_whose_app_is_gone_uses_the_runtimes_settings(self) -> None:
        (self.root / "bgcache.json").write_text(
            json.dumps({"app": str(self.root / "old-kit/Preferences.app")})
        )
        F._cache_lazy({}, None)
        self.assertEqual(self.spawned[0][0], str(self.settings))

    def test_the_records_own_app_and_the_try_bound_stand(self) -> None:
        own = self.root / "other/Preferences.app"
        own.mkdir(parents=True)
        (self.root / "bgcache.json").write_text(json.dumps({"app": str(own)}))
        F._cache_lazy({}, None)
        self.assertEqual(self.spawned[0][0], str(own))
        here = {"kit": Path(os.path.realpath(str(F.CFG.home))).name, "apart": False}
        (self.root / "bgcache.json").write_text(
            json.dumps({"tries": {KEY: 2}, "tries_where": here})
        )
        self.assertEqual((F._cache_lazy({}, None) or {})["state"], "uncached")
        self.assertEqual(len(self.spawned), 1)

    def quiet_minute(
        self, sessions: dict[str, dict[str, object]], *, admitted: bool = False
    ) -> dict[str, Any]:
        """what the core's job in a quiet minute answers with these session records"""
        job = F.argparse.Namespace(
            app=None, after_down=False, retention=True, build=False, order_due=False
        )
        with mock.patch.multiple(
            F,
            stored_sessions=lambda *_: sessions,
            supervisor_alive=lambda s: s.get("alive", True),
            own_app_run=lambda s: s,
            _launch_caches=lambda s: s.get("caches", NOT_ADMITTED),
            _admitted_shared_cache=lambda: admitted,
            auto_gc=lambda: {"ran": False},
        ):
            return F.cmd_cache_kick(job)

    def test_the_quiet_minute_asks_for_the_cache_that_a_start_without_waiting_did_not(
        self,
    ) -> None:
        """`up --no-wait` answers before its phone is ready: nobody asked, and a machine whose phones all start that way never got a cache"""
        last: dict[str, object] = {"state": "ready", "ready_at": 5, "variant": "last"}
        phones: dict[str, dict[str, object]] = {
            "a": last,
            "b": {"state": "ready", "ready_at": 1, "variant": "before"},
            "c": {"state": "ready", "ready_at": 98, "alive": False},
            "d": {"state": "booting", "t_up": 99},
            # ready later, and no word of a cache: a phone of another iOS, a copy of a phone
            "e": {"state": "ready", "ready_at": 97, "caches": {}},
            F.BG_DEVICE: {"state": "ready", "ready_at": 100},
        }
        with mock.patch.object(F, "_cache_lazy", wraps=F._cache_lazy) as asked:
            out = self.quiet_minute(phones)
        self.assertEqual(asked.call_args.args[0], last)
        self.assertEqual(out["shared_cache"]["state"], "building")
        self.assertEqual(len(self.spawned), 1)

    def test_the_quiet_minute_asks_for_nothing_with_a_cache_or_after_the_down(
        self,
    ) -> None:
        up: dict[str, dict[str, object]] = {"a": {"state": "ready", "ready_at": 9}}
        self.assertNotIn("shared_cache", self.quiet_minute(up, admitted=True))
        self.assertNotIn("shared_cache", self.quiet_minute({"a": {"state": "ended"}}))
        self.assertEqual(self.spawned, [])
        with mock.patch.object(F, "_cache_lazy", side_effect=OSError("no record")):
            out = self.quiet_minute(up)
        self.assertIn("no record", out["shared_cache"]["error"])
        self.assertEqual(out["retention"], {"ran": False})

    def test_no_runtime_no_build(self) -> None:
        (self.root / "machine.json").unlink()
        self.assertIsNone(F._cache_lazy({}, None))
        self.assertEqual(self.spawned, [])


class FakeLease:
    def __init__(
        self,
        answer: dict | None = None,
        error: Exception | None = None,
        waits: tuple[str, ...] = (),
    ) -> None:
        self.answer, self.error, self.waits, self.released = answer, error, waits, 0

    def acquire(
        self, timeout: float, on_wait: Callable[[str], object] | None = None
    ) -> dict | None:
        for w in self.waits:
            if on_wait is not None:
                on_wait(w)
        if self.error:
            self.released += 1  # as Lease.acquire: a refused request is given back
            raise self.error
        return self.answer

    def release(self) -> None:
        self.released += 1


class SetupTakesTurns(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name) / "Preferences.app"
        self.app.mkdir()
        (self.app / "Info.plist").write_text("<plist/>")
        self.events: list[str] = []
        self.lease: FakeLease | None = None
        self.words: list[str] = []
        self.traced: list[bool] = []

        def run_up(
            me: list[str], *argv: object, **kw: object
        ) -> subprocess.CompletedProcess[str]:
            self.events.append(
                f"launch held={int(self.lease is not None and self.lease.released == 0)}"
            )
            self.words = [str(x) for x in argv]
            env = kw["env"]
            assert isinstance(env, dict)
            self.traced.append("FROSTLINE_READAHEAD_TRACE" in env)
            return subprocess.CompletedProcess(
                [str(x) for x in argv], 0, json.dumps({"ok": True}) + "\n", ""
            )

        p = mock.patch.multiple(
            F,
            INSTALLED=True,
            read_session=lambda: None,
            _run_up=run_up,
            _launch_caches=lambda run: {"custody": "hit"},
            _prewarm_lsd_store=lambda run: None,
            down_own=lambda *a: ["true"],
            _setup_order_defer=lambda path: None,
            _cache_spawn=lambda app, variant, why, **k: (
                self.events.append("build") or {"state": "building"}
            ),
        )
        p.start()
        self.addCleanup(p.stop)

    def prewarm(self, lease: FakeLease, **asked: str) -> dict:
        self.lease = lease
        with mock.patch.object(BB, "Lease", lambda *a: lease):
            return F.cmd_prewarm(
                argparse.Namespace(
                    **{
                        "app": [str(self.app)],
                        "cache": "later",
                        "order": "later",
                        "variant": "",
                        "cpus": None,
                        "slots": None,
                        "timeout": 420,
                        "shot": None,
                    }
                    | asked
                )
            )

    def test_the_launch_of_another_iOS_is_one_launch_and_leaves_no_record_of_its_app(
        self,
    ) -> None:
        self.prewarm(FakeLease(answer={"state": "granted"}))
        self.assertNotIn("--runtime", self.words)
        self.assertEqual(self.traced, [True])
        self.events.clear()
        deferred: list[Path] = []
        with (
            mock.patch.object(F, "_setup_order_defer", deferred.append),
            mock.patch.object(F, "_prewarm_order", side_effect=AssertionError),
        ):
            for order in ("later", "now"):
                out = self.prewarm(
                    FakeLease(answer={"state": "granted"}),
                    runtime="ios-x",
                    cache="off",
                    order=order,
                )
                self.assertEqual((out["ok"], len(out["apps"])), (True, 1))
        at = self.words.index("--runtime")
        self.assertEqual(self.words[at + 1], "ios-x")
        self.assertEqual((self.events, deferred), (["launch held=1"] * 2, []))
        self.assertEqual(self.traced, [True, False, False])
        # its device is taken: a phone of the default iOS that is up says nothing of this one
        busy = subprocess.CompletedProcess(
            [], 1, '{"ok": false, "error": "busy"}\n', ""
        )
        with (
            mock.patch.object(F, "_run_up", lambda *_a, **_k: busy),
            mock.patch.object(F, "_phone_of_this_kit", side_effect=AssertionError),
        ):
            out = self.prewarm(
                FakeLease(answer={"state": "granted"}), runtime="ios-x", cache="off"
            )
        self.assertEqual((out["ok"], out["apps"][0]["error"]), (False, "busy"))

    def test_the_first_launch_of_another_iOS_ends_after_its_icons_are_kept(
        self,
    ) -> None:
        """The first Settings of a person showed grey squares: only the shared-cache build waited for the icons, and
        an iOS beside the default one has no such build"""
        F.RUNS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=F.RUNS) as run:
            result = Path(run, "result.json")
            result.write_text(json.dumps({"icons": {"done": False}}))
            seen: list[object] = []

            def drawn(seconds: float) -> None:
                if seconds < 1:  # Python's own, while it waits for a program to end
                    return
                self.events.append("looked")
                if self.events.count("looked") == 3:
                    result.write_text(json.dumps({"icons": {"done": True}}))

            def down(*_a: object) -> list[str]:
                seen.append(json.loads(result.read_text())["icons"]["done"])
                return ["true"]

            asked = {"cache": "off"}
            with (
                mock.patch.object(
                    F, "read_session", side_effect=[None, {"app_run": run}] * 3
                ),
                mock.patch.object(F, "down_own", down),
                mock.patch.object(F.time, "sleep", drawn),
            ):
                self.prewarm(FakeLease(answer={}), runtime="ios-x", **asked)
                self.assertEqual((seen, self.events.count("looked")), ([True], 3))
                # the default iOS: its cache build waits for them, not this launch
                result.write_text(json.dumps({"icons": {"done": False}}))
                self.prewarm(FakeLease(answer={}), **asked)
                self.assertEqual(
                    (seen, self.events.count("looked")), ([True, False], 3)
                )
                # a launch without icons of its own waits for nothing
                result.write_text(json.dumps({"icons": None}))
                with mock.patch.object(F, "down_own", lambda *_a: ["true"]):
                    self.prewarm(FakeLease(answer={}), runtime="ios-x", **asked)
                self.assertEqual(self.events.count("looked"), 3)

    def test_the_launch_holds_the_box_turn_and_gives_it_back_before_the_build(
        self,
    ) -> None:
        lease = FakeLease(
            answer={"state": "granted"},
            waits=(
                "member-a's shared-cache build is running: this one starts after it",
            ),
        )
        out = self.prewarm(lease)
        self.assertEqual(self.events, ["launch held=1", "build"])
        self.assertEqual(lease.released, 1)
        self.assertTrue(out["box_turn"]["taken"])
        self.assertIn("member-a's", out["box_turn"]["behind"])

    def test_no_turn_in_time_or_a_refusal_still_launches(self) -> None:
        out = self.prewarm(
            FakeLease(error=BB.LeaseError("did not get its turn", "memory"))
        )
        self.assertEqual(self.events, ["launch held=0", "build"])
        self.assertFalse(out["box_turn"]["taken"])

    def test_a_disk_without_room_for_another_keeps_the_cache_it_has(self) -> None:
        with mock.patch.multiple(
            F,
            _cache_apart=lambda: None,
            _cache_no_room=lambda: "no room",
            _admitted_shared_cache=lambda: "c" * 64,
            _refused_shared_cache=lambda: None,
        ):
            out = self.prewarm(FakeLease(answer=None))
        self.assertEqual(self.events, ["launch held=0"])
        self.assertEqual(out["shared_cache"]["state"], "admitted")

    def test_a_personal_box_or_no_service_has_no_turn(self) -> None:
        out = self.prewarm(FakeLease(answer=None))
        self.assertNotIn("box_turn", out)
        self.assertEqual(self.events, ["launch held=0", "build"])


class BuildAfterTheTurn(unittest.TestCase):
    def test_a_busy_answer_right_after_setups_turn_is_waited_out(self) -> None:
        answers = [
            BB.LeaseError(
                "cache-fixture already has a shared-cache build waiting or running",
                "busy",
            ),
            BB.LeaseError(
                "cache-fixture already has a shared-cache build waiting or running",
                "busy",
            ),
            {"state": "granted"},
        ]

        def acquire(
            self: object, timeout: float, on_wait: Callable[[str], object] | None = None
        ) -> dict:
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a

        with (
            mock.patch.object(BB.Lease, "acquire", acquire),
            mock.patch.object(BB, "BUSY_RETRY_S", 0),
        ):
            lease, why = BB.take(lambda w: None)
        self.assertIsNone(why)
        self.assertIsNotNone(lease)
        self.assertEqual(answers, [])

    def test_a_busy_past_the_old_ten_seconds_still_gets_its_turn(self) -> None:
        # CV arm-1 12-16 (MEASURED): the update's order pass held ghrunner's request 18 s; the new kit's build gave up after 10 s
        answers: list[object] = [BB.LeaseError("busy", "busy")] * 8 + [
            {"state": "granted"}
        ]
        said: list[str] = []

        def acquire(
            self: object, timeout: float, on_wait: Callable[[str], object] | None = None
        ) -> dict:
            a = answers.pop(0)
            if isinstance(a, BB.LeaseError):
                raise a
            return a

        with (
            mock.patch.object(BB.Lease, "acquire", acquire),
            mock.patch.object(BB, "BUSY_RETRY_S", 0),
        ):
            lease, why = BB.take(said.append)
        self.assertIsNone(why)
        self.assertIsNotNone(lease)
        self.assertEqual(len(said), 1)

    def test_other_refusals_and_a_lasting_busy_are_not_retried_for_ever(self) -> None:
        def memory(
            self: object, timeout: float, on_wait: Callable[[str], object] | None = None
        ) -> None:
            raise BB.LeaseError("no memory", "memory")

        with mock.patch.object(BB.Lease, "acquire", memory):
            lease, why = BB.take(lambda w: None)
        self.assertIsNone(lease)
        self.assertIn("no memory", str(why))
        calls = []

        def busy(
            self: object, timeout: float, on_wait: Callable[[str], object] | None = None
        ) -> None:
            calls.append(1)
            raise BB.LeaseError("busy", "busy")

        with (
            mock.patch.object(BB.Lease, "acquire", busy),
            mock.patch.object(BB, "BUSY_RETRY_S", 0.01),
            mock.patch.object(BB, "WAIT_S", 0.05),
        ):
            lease, why = BB.take(lambda w: None)
        self.assertIsNone(lease)
        self.assertIn("busy", str(why))
        self.assertGreater(len(calls), 1)
