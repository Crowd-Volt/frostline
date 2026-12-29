"""The list of iOS's own apps (lsd's system store): a start without a kept one makes it, 20 s of its time, and keeps it only when no saved app
data came into its home. After such a phone's `down` the background worker makes it with one start of its own; a person's phone goes first."""

import json
import os
import re
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))

import frostline_core as F  # noqa: E402
import frostline_runs as FRU  # noqa: E402

STORE = "0123" * 6  # as run.py names a list
QUESTIONS = (
    "questions-" + "89ab" * 6
)  # and a set of the icons of the system's questions
SECOND = "ios-27.2-24B8117-arm64"
Record = dict[str, Any]


class _Machine(unittest.TestCase):
    """a machine with two iOS, one phone's record and its result.json"""

    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.now = 1000.0
        self.sessions: dict[str, Record] = {}
        self.spawn = mock.Mock(return_value={"state": "building"})
        layers = {None: self.root / "default", SECOND: self.root / "second"}
        for layer in layers.values():
            app = layer / "RuntimeRoot/Applications/Preferences.app"
            app.mkdir(parents=True)
            (app / "Info.plist").write_bytes(b"")
        clock = SimpleNamespace(
            time=lambda: self.now,
            sleep=self.sleep,
            strftime=time.strftime,
            gmtime=time.gmtime,
        )
        for name, value in {
            "INSTALLED": True,
            "DEVICE": "d1",
            "AGENT_ROOT": self.root / "agent",
            "OWN_APPS": self.root / "agent/own-apps.json",
            "time": clock,
            "CFG": SimpleNamespace(home=self.root / "kits/kit-1"),
            "FC": SimpleNamespace(protected_dir=lambda _c, name: self.root / name),
            "read_session": lambda: self.sessions.get("d1"),
            "stored_sessions": lambda *_: self.sessions,
            "_cache_spawn": self.spawn,
        }.items():
            p = mock.patch.object(F, name, value)
            p.start()
            self.addCleanup(p.stop)
        for owner, name, does in (
            (F.H, "runtime_layer", lambda _c, key=None: layers.get(key)),
            (FRU, "read_guest_json", lambda path: json.loads(path.read_text())),
        ):
            p = mock.patch.object(owner, name, side_effect=does)
            p.start()
            self.addCleanup(p.stop)

    def sleep(self, s: float) -> None:
        self.now += s

    def phone(
        self,
        store: object = None,
        variant: str = "",
        state: str = "ended",
        **record: object,
    ) -> None:
        run = self.root / "run"
        run.mkdir(exist_ok=True)
        (run / "result.json").write_text(
            json.dumps({"lsd_system_store": store, **record})
        )
        self.sessions["d1"] = {
            "id": "a",
            "device": "d1",
            "state": state,
            "app_run": str(run),
            "variant": variant,
            "t_up": 900.0,
            "ended": 999.9,
        }

    def keep(self, key: str = STORE) -> None:
        d = self.root / "lsd-store" / key
        d.mkdir(parents=True, exist_ok=True)
        (d / "complete.json").write_text("{}")

    def keep_questions(self, name: str = QUESTIONS) -> None:
        d = self.root / "icon-sets" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "complete.json").write_text("{}")

    def note(self) -> Record:
        return json.loads((self.root / "agent/own-apps.json").read_text())


class AfterDown(_Machine):
    def test_a_phone_that_could_not_keep_its_list_has_it_made(self) -> None:
        for variant, runtime, layer in (
            ("", None, "default"),
            ("services+runtime." + SECOND, SECOND, "second"),
        ):
            with self.subTest(variant=variant):
                self.phone({"source": "seed", "key": STORE}, variant)
                self.assertEqual(F._own_apps_after_down(), {"state": "building"})
                app = self.root / layer / "RuntimeRoot/Applications/Preferences.app"
                self.assertEqual(self.spawn.call_args.args[0], app)
                self.assertEqual(
                    self.spawn.call_args.kwargs,
                    {"why": "the list of iOS's own apps", "ls_only": True},
                )
                self.assertEqual(
                    self.note(),
                    {
                        "store": STORE,
                        "runtime": runtime,
                        "kit": "kit-1",
                        "app": str(app),
                        "due": True,
                        "tries": {},
                        "asked": 999.9,
                    },
                )

    def test_nothing_is_started_where_nothing_is_missing(self) -> None:
        self.phone(None)
        self.assertIsNone(F._own_apps_after_down())
        self.phone({"source": "seed", "key": STORE}, state="ready")
        self.assertIsNone(F._own_apps_after_down())
        self.phone({"source": "seed", "key": STORE})
        for name, value in (
            ("INSTALLED", False),
            ("DEVICE", F.BG_DEVICE),
            ("DEVICE", F.LS_DEVICE),
        ):
            with self.subTest(value=value), mock.patch.object(F, name, value):
                self.assertIsNone(F._own_apps_after_down())
        self.keep()
        self.assertIsNone(F._own_apps_after_down())
        self.spawn.assert_not_called()

    def test_an_app_that_waited_for_its_question_has_the_icons_drawn(self) -> None:
        """run.py questions_start says `why` when it found no set: the app may ask, and its question had to wait for the drawing"""
        missed = {"set": QUESTIONS, "ask": ["kTCCServiceCamera"], "why": "no set yet"}
        self.keep()
        self.phone({"source": "cache", "key": STORE}, question_icons=missed)
        self.assertEqual(F._own_apps_after_down(), {"state": "building"})
        self.assertIn("questions", self.spawn.call_args.kwargs["why"])
        note = self.note()
        self.assertEqual((note["store"], note["icons"]), (None, QUESTIONS))
        self.phone({"source": "seed", "key": "f" * 24}, question_icons=missed)
        F._own_apps_after_down()  # one start for both
        note = self.note()
        self.assertEqual((note["store"], note["icons"]), ("f" * 24, QUESTIONS))
        self.spawn.reset_mock()
        self.keep_questions()
        for record in (
            missed,  # drawn since
            {"set": "questions-" + "0" * 24, "placed": 1},  # had them
            {"set": "questions-" + "0" * 24, "ask": [], "placed": 0},  # asks nothing
            {"set": "../../x", "why": "no set yet"},  # a guest can write the record
            {"set": 5, "why": "no set yet"},
            "words",
        ):
            with self.subTest(record=record):
                self.phone({"source": "cache", "key": STORE}, question_icons=record)
                self.assertIsNone(F._own_apps_after_down())
        self.spawn.assert_not_called()

    def test_a_list_no_start_keeps_is_given_up_until_the_next_kit(self) -> None:
        self.phone({"source": "seed", "key": STORE})
        F._own_apps_after_down()
        F._own_apps_write(dict(self.note(), due=False, tries={"": 1}))
        F._own_apps_after_down()
        self.assertEqual((self.note()["due"], self.note()["tries"]), (True, {"": 1}))
        F._own_apps_write(dict(self.note(), due=False, tries={"": 2}))
        self.spawn.reset_mock()
        # a guest can write the record that names the key: another one is no fresh start
        for key in (STORE, "f" * 24):
            self.phone({"source": "seed", "key": key})
            self.assertEqual(
                F._own_apps_after_down(), {"skipped": "its last quiet starts kept none"}
            )
        self.spawn.assert_not_called()
        self.phone({"source": "seed", "key": STORE}, "runtime." + SECOND)
        F._own_apps_after_down()  # the other iOS has tries of its own
        self.assertEqual((self.note()["due"], self.note()["tries"]), (True, {"": 2}))
        with mock.patch.object(
            F, "CFG", SimpleNamespace(home=self.root / "kits/kit-2")
        ):
            F._own_apps_after_down()
        self.assertEqual((self.note()["kit"], self.note()["tries"]), ("kit-2", {}))

    def test_the_job_after_a_down_asks_for_it_and_never_fails_for_it(self) -> None:
        for made, want in (
            ({"state": "building"}, {"state": "building"}),
            (OSError("no room"), {"error": "OSError('no room')"}),
        ):
            with (
                mock.patch.object(F, "_cache_reorder_kick", return_value=None),
                mock.patch.object(F, "_bg_busy", return_value=True),
                mock.patch.object(F, "auto_gc", return_value={"ran": True}),
                mock.patch.object(F, "_own_apps_after_down", side_effect=[made]),
            ):
                self.assertEqual(
                    F._after_down(),
                    {
                        "ok": True,
                        "after_down": True,
                        "own_apps": want,
                    },
                )


class TheWorker(_Machine):
    def setUp(self) -> None:
        super().setUp()
        self.launched: list[tuple[list[str], list[str]]] = []
        self.up: Callable[[], Record] = lambda: {"ok": True}
        for name, value in {
            "_bg_launch": self.launch,
            "_bg_cpus": lambda: "6-7",
            "SS": SimpleNamespace(read=self.sessions.get, runtime_of=F.SS.runtime_of),
            "_pool_memory": lambda _gb: (True, {}),
            "down_own": lambda _me, sid, _why: ["down", sid],
        }.items():
            p = mock.patch.object(F, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.phone({"source": "seed", "key": STORE})
        F._own_apps_after_down()

    def launch(
        self, argv: list[str], env: Record, timeout: float, stdin: str | None = None
    ) -> tuple[str, str, int, None]:
        del timeout
        self.drawing = env.get("FROSTLINE_DRAW_QUESTION_ICONS") if stdin else None
        words = json.loads(stdin)["spec"]["words"] if stdin else []
        self.launched.append((argv, words))
        return json.dumps(self.up() if words else {}), "", 0, None

    def starts(self, device: str = "d2", **kw: object) -> None:
        self.sessions[device] = {
            "id": "b",
            "device": device,
            "state": "booting",
            "t_up": self.now,
            **kw,
        }

    def test_one_start_without_saved_data_keeps_it_and_is_taken_down(self) -> None:
        def up() -> Record:
            self.keep()
            return {"ok": True}

        self.up = up
        row = F._own_apps_make(["me"], {}) or {}
        (up_argv, words), (down_argv, _) = self.launched
        self.assertEqual(up_argv, ["me", *F._UP_STEP])
        self.assertEqual(words[0], "--ephemeral")
        self.assertIn(str(self.root / "default"), words[words.index("--app") + 1])
        self.assertNotIn("--runtime", words)
        name = words[words.index("--name") + 1]
        self.assertEqual(down_argv, ["down", name])
        jobs = re.search(
            r"^KIT_JOBS='(.*)'$", (TOOLS.parent / "kit/install.sh").read_text(), re.M
        )
        assert jobs
        self.assertTrue(re.fullmatch(jobs[1], name), name)  # an update ends it
        self.assertEqual((row["said"], row["due"], row["tries"]), ("kept", False, {}))
        self.assertIsNone(F._own_apps_make(["me"], {}))  # once

    def test_the_same_start_has_the_icons_of_the_questions_drawn(self) -> None:
        drew: list[object] = []

        def up() -> Record:
            drew.append(self.drawing)
            return {"ok": True}

        self.up = up
        real = self.sleep

        def sleep(s: float) -> None:  # the runner keeps them some seconds later
            real(s)
            if self.now >= 1025.0:
                self.keep_questions()

        missed = {"set": QUESTIONS, "ask": ["kTCCServiceCamera"], "why": "no set yet"}
        for store in (None, STORE):
            with self.subTest(store=store):
                self.now, self.launched[:] = 1000.0, []
                if store:
                    self.keep()
                self.phone({"source": "cache", "key": store}, question_icons=missed)
                F._own_apps_after_down()
                with mock.patch.object(F.time, "sleep", sleep):
                    row = F._own_apps_make(["me"], {"A": "1"}) or {}
                self.assertEqual((row["said"], row["tries"]), ("kept", {}))
                self.assertGreaterEqual(row["seconds"], 25)
                name = self.launched[0][1][self.launched[0][1].index("--name") + 1]
                jobs = (TOOLS.parent / "kit/install.sh").read_text()
                pattern = re.search(r"^KIT_JOBS='(.*)'$", jobs, re.M)
                assert pattern
                self.assertTrue(re.fullmatch(pattern[1], name), name)
                (self.root / "icon-sets" / QUESTIONS / "complete.json").unlink()
        self.assertEqual(drew, ["1", "1"])
        self.phone({"source": "seed", "key": "e" * 24})
        F._own_apps_after_down()
        F._own_apps_make(["me"], {})
        self.assertEqual(drew[2:], [None], "a start for the list alone draws nothing")

    def test_the_second_ios_is_started_by_its_key(self) -> None:
        self.phone({"source": "seed", "key": STORE}, "runtime." + SECOND)
        F._own_apps_after_down()
        F._own_apps_make(["me"], {})
        words = self.launched[0][1]
        self.assertEqual(words[words.index("--runtime") + 1], SECOND)
        self.assertIn(str(self.root / "second"), words[words.index("--app") + 1])

    def test_a_list_kept_meanwhile_needs_no_start(self) -> None:
        self.keep()
        self.assertEqual((F._own_apps_make(["me"], {}) or {})["said"], "kept meanwhile")
        self.assertEqual((self.launched, self.now), ([], 1000.0))

    def test_a_phone_that_starts_first_calls_it_off(self) -> None:
        real = self.sleep

        def sleep(s: float) -> None:
            real(s)
            if self.now == 1003.0:
                self.starts()

        with mock.patch.object(F.time, "sleep", sleep):
            row = F._own_apps_make(["me"], {}) or {}
        self.assertEqual(
            (row["said"], row["tries"], self.launched), ("a phone started", {}, [])
        )
        self.assertEqual(self.now, 1003.0)
        F._own_apps_after_down()  # the next `down` asks again
        self.assertTrue(self.note()["due"])

    def test_a_phone_that_starts_before_the_worker_does_calls_it_off(self) -> None:
        """`frostline down && frostline up APP`: that start begins before the worker has read its note"""
        self.now += 0.1
        self.starts()
        self.now += 0.5
        row = F._own_apps_make(["me"], {}) or {}
        self.assertEqual((row["said"], self.launched), ("a phone started", []))

    def test_a_phone_that_starts_before_the_note_is_written_calls_it_off(self) -> None:
        """MEASURED 12-24: an `up` typed right after the `down` has its t_up 0.09 s before the note: the note names the phone's end"""
        for ended, asked in ((999.9, 999.9), (None, 1000.0)):
            with self.subTest(ended=ended):
                self.now = 1000.0
                self.phone({"source": "seed", "key": STORE})
                self.sessions["d1"]["ended"] = ended
                self.sessions.pop("d2", None)
                F._own_apps_after_down()
                self.assertEqual(self.note()["asked"], asked)
                self.sessions["d2"] = {"device": "d2", "t_up": asked + 0.01}
                self.now += 0.5
                row = F._own_apps_make(["me"], {}) or {}
                self.assertEqual((row["said"], self.launched), ("a phone started", []))

    def test_a_phone_that_is_still_starting_calls_it_off(self) -> None:
        """an `up` on another device that began while the `down` still ran: its t_up is before the end that the note names"""
        for more, said in (
            ({"supervisor_pid": 7}, "a phone started"),
            ({}, "a phone started"),  # no supervisor yet
            ({"state": "launching", "supervisor_pid": 7}, "a phone started"),
            ({"state": "ready", "supervisor_pid": 7}, "its start kept none"),
            ({"supervisor_pid": 8}, "its start kept none"),  # it died in its start
            ({"t_up": 300.0}, "its start kept none"),  # it never got one
            ({"standby": {"pool": {}}}, "its start kept none"),
        ):
            with (
                self.subTest(more=more),
                mock.patch.object(
                    F, "supervisor_alive", lambda x: x.get("supervisor_pid") == 7
                ),
            ):
                self.now = 1000.0
                F._own_apps_write(dict(self.note(), due=True, tries={}))
                self.sessions["d2"] = {
                    "device": "d2",
                    "state": "booting",
                    "t_up": 998.9,
                } | more
                row = F._own_apps_make(["me"], {}) or {}
                self.assertEqual(row["said"], said)

    def test_when_the_down_was_is_read_with_care(self) -> None:
        """a clock that went back since then does not hide a phone that starts now, and an older kit's note does not say it"""
        for asked in (5000.0, None):
            with self.subTest(asked=asked):
                note = {k: v for k, v in self.note().items() if k != "asked"}
                F._own_apps_write(note | ({"asked": asked} if asked else {}))
                self.starts()
                row = F._own_apps_make(["me"], {}) or {}
                self.assertEqual((row["said"], self.launched), ("a phone started", []))
                F._own_apps_write(dict(note, due=True))

    def test_only_a_start_of_a_person_calls_it_off(self) -> None:
        self.starts(F.LS_DEVICE)
        self.starts("d3", standby={"pool": {}})
        self.sessions["d4"] = {"device": "d4", "t_up": 900.0, "ended": 1000.0}
        F._own_apps_make(["me"], {})
        self.assertEqual(len(self.launched), 2)

    def test_a_machine_without_room_is_left_alone(self) -> None:
        with mock.patch.object(
            F, "_pool_memory", return_value=(False, {"why": "memory: 1.0 GB"})
        ):
            row = F._own_apps_make(["me"], {}) or {}
        self.assertEqual(
            (row["said"], row["tries"], self.launched), ("memory: 1.0 GB", {}, [])
        )

    def test_a_start_that_keeps_none_is_a_try(self) -> None:
        for answer, said in (
            ({"ok": True}, "its start kept none"),
            ({"ok": False, "message": "it broke"}, "it broke"),
        ):
            with self.subTest(said=said):
                F._own_apps_write(dict(self.note(), due=True, tries={}))
                self.up = lambda answer=answer: answer
                row = F._own_apps_make(["me"], {}) or {}
                self.assertEqual((row["said"], row["tries"]), (said, {"": 1}))
                self.assertEqual(self.launched[-1][0][0], "down")

    def test_a_start_that_a_person_ended_is_none(self) -> None:
        """MEASURED 12-23: the `up` that ends it has no record of its own yet when the worker looks"""

        def ends(answer: Record) -> Record:
            name = self.launched[-1][1]
            self.sessions[F.BG_DEVICE] = {
                "id": name[name.index("--name") + 1],
                "stop_by": {"why": "a foreground up"},
            }
            return answer

        for answer, up in (
            ("before its first screen", lambda: ends({"ok": False})),
            ("while it saves the list", lambda: ends({"ok": True})),
            ("said by the start", lambda: {"ok": False, "stopped_by": {"why": "x"}}),
        ):
            with self.subTest(answer):
                self.sessions.pop(F.BG_DEVICE, None)
                F._own_apps_write(dict(self.note(), due=True))
                self.up = up
                row = F._own_apps_make(["me"], {}) or {}
                self.assertEqual((row["said"], row["tries"]), ("ended", {}))
                self.assertLess(row["seconds"], F.OWN_APPS_WAIT_S + 2)  # at once
        # another start's stop is not this one's
        self.sessions[F.BG_DEVICE] = {"id": "bgcache-1", "stop_by": {"why": "x"}}
        F._own_apps_write(dict(self.note(), due=True))
        self.up = lambda: {"ok": False, "message": "it broke"}
        self.assertEqual((F._own_apps_make(["me"], {}) or {})["tries"], {"": 1})

    def test_an_app_that_waits_makes_the_list_itself_and_no_up_waits_for_the_quiet_start(
        self,
    ) -> None:
        for waits, want in (
            (["/x/X.app"], ["apps"]),
            ([], ["own-apps", {"A": "1"}, "ls", "apps"]),
        ):
            order: list[object] = []
            looks = iter([waits, []])
            with (
                self.subTest(waits=waits),
                mock.patch.object(
                    F,
                    "_own_apps_make",
                    side_effect=lambda _me, env, o=order: o.append({**env}),
                ),
                mock.patch.object(
                    F, "_bg_holder_write", side_effect=lambda k, o=order: o.append(k)
                ),
                mock.patch.object(
                    F, "_ls_pending", side_effect=lambda n=looks: next(n)
                ),
            ):
                F._bg_ls_drain({"A": "1", "FROSTLINE_DYLD_CACHE_GENERATE": "1"})
            self.assertEqual([*order, "apps"], want)

    def test_a_build_that_waits_for_this_down_goes_first(self) -> None:
        asked: list[str] = []
        for build, want in (
            ({"state": "building"}, ["build"]),
            (None, ["build", "own"]),
        ):
            asked.clear()
            with (
                self.subTest(build=build),
                mock.patch.object(F, "_cache_reorder_kick", return_value=None),
                mock.patch.object(F, "_bg_busy", return_value=False),
                mock.patch.object(F, "auto_gc", return_value={}),
                mock.patch.object(
                    F,
                    "_bg_yield_to_build",
                    side_effect=lambda b=build: asked.append("build") or b,
                ),
                mock.patch.object(
                    F, "_own_apps_after_down", side_effect=lambda: asked.append("own")
                ),
            ):
                F._after_down()
            self.assertEqual(asked, want)

    def test_a_note_that_is_no_note_starts_nothing(self) -> None:
        for text in ("[]", "null", "{", '{"due": true}'):
            with self.subTest(text=text):
                (self.root / "agent/own-apps.json").write_text(text)
                self.assertIsNone(F._own_apps_make(["me"], {}))
        self.assertEqual(self.launched, [])


if __name__ == "__main__":
    unittest.main()
