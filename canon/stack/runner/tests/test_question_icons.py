"""The icons of the system's questions (run.py questions_set): Apple's permission service shows a question once its icon lies in its tmp folder, and
drawing it took seconds on each phone. A quiet phone has them drawn, every phone gets those its app can ask for. Which phones take part, what is
laid where, that only a phone without a person's app fills the set, and that a set is whole or gone. Host-only; run.py from source. On a phone
only: that the service takes the file, and that Settings gets an answer to each call of question_icons.m."""

import hashlib
import importlib.util
import json
import os
import plistlib
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "provider_runner_question_icons", ROOT / "runtime/app-runner/run.py"
)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
RUNNER = (ROOT / "runtime/app-runner/run.py").read_text()
LAUNCH = (ROOT / "canon/stack/runner/launch.py").read_text()
PIECE = (ROOT / "runtime/linux-ui-observer/question_icons.m").read_text()

LAYER = {"libFrostlineIndiumMetal.dylib": "aa", "scope": "s", "env": "e"}
PNG = b"\x89PNG\r\n\x1a\n"
MICROPHONE = "kTCCServiceMicrophone@3x.png"
CONTACTS = "kTCCServiceAddressBook@3x.png"
TEXT = {"NSMicrophoneUsageDescription": "to record"}


class QuestionIcons(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "protected/icon-sets"
        self.root.mkdir(parents=True)
        self.args = SimpleNamespace(
            icon_sets=self.root,
            launchd_job=["com.apple.lsd", "com.apple.tccd"],
            runtime_base_layer_receipt="r1",
            device_language=None,
            draw_question_icons=False,
        )
        self.phones = 0

    def app(self, name: str = "App.app", **info: Any) -> Path:
        app = self.base / name
        app.mkdir(exist_ok=True)
        (app / "Info.plist").write_bytes(plistlib.dumps(info))
        return app

    def phone(self) -> tuple[Path, Path]:
        """a new device: its prefix and its home"""
        self.phones += 1
        prefix = self.base / f"launch/r/20261227T000000Z-{self.phones:04x}/p"
        home = prefix / "Users/runner"
        home.mkdir(parents=True)
        return prefix, home

    def draw(self, home: Path, **files: bytes) -> Path:
        """what the permission service leaves in HOME, and Settings' word that it is through"""
        folder = home / runner.QUESTION_FOLDER
        folder.mkdir(parents=True)
        for name in (
            MICROPHONE,
            CONTACTS,
        ):  # for Settings they are named without the first word
            (folder / name.removeprefix("kTCCService")).write_bytes(PNG + name.encode())
        for name, data in files.items():
            (folder / name).write_bytes(data)
        (home / runner.QUESTION_DONE).write_bytes(b"")
        return folder

    def quiet(self) -> tuple[tuple[Path, Path], dict[str, Any]]:
        """a phone that ran Settings alone and has the icons drawn"""
        self.args.draw_question_icons = True
        self.addCleanup(setattr, self.args, "draw_question_icons", False)
        record = {
            "daemon_indium_metal": LAYER,
            "icons": {"since": time.monotonic()},
        }
        return self.phone(), record

    def fill(self) -> str:
        phone, record = self.quiet()
        self.draw(phone[1])
        self.assertTrue(runner.questions_look(self.args, record, *phone))
        self.assertEqual(record["question_icons"]["drawn"], 2)
        self.args.draw_question_icons = False
        return str(record["question_icons"]["set"])

    def start(
        self, app: Path, phone: tuple[Path, Path] | None = None, **record: Any
    ) -> tuple[dict[str, Any], set[str]]:
        """a phone starts APP -> (what the record says, the files that lie there before the app runs)"""
        prefix, home = phone or self.phone()
        rec: dict[str, Any] = {"daemon_indium_metal": LAYER, **record}
        runner.questions_start(self.args, rec, prefix, home, app)
        folder = home / runner.QUESTION_FOLDER
        return rec.get("question_icons") or {}, {
            p.name for p in folder.glob("*") if p.is_file()
        }

    def test_the_question_an_app_can_ask_finds_its_icon(self) -> None:
        app = self.app(**TEXT)
        said, held = self.start(app)
        self.assertEqual((said["why"], held), ("no set yet", set()))
        name = self.fill()
        self.assertEqual(
            said["set"], name, "what a phone misses is what `down` has drawn"
        )
        said, held = self.start(app)
        self.assertEqual((said["placed"], held), (1, {MICROPHONE}))
        self.assertNotIn("why", said)
        self.assertEqual(self.start(self.app(CFBundleName="asks nothing"))[1], set())
        self.assertEqual(self.start(self.app(NSContactsUsageDescription=" "))[1], set())
        both = self.app(**TEXT, NSContactsUsageDescription="to choose")
        self.assertEqual(self.start(both)[1], {MICROPHONE, CONTACTS})

    def test_the_file_is_the_drawn_one_and_the_phones_own(self) -> None:
        self.fill()
        phone = self.phone()
        self.start(self.app(**TEXT), phone)
        laid = phone[1] / runner.QUESTION_FOLDER / MICROPHONE
        self.assertEqual(laid.read_bytes(), PNG + MICROPHONE.encode())
        self.assertEqual(laid.stat().st_nlink, 1)
        self.assertEqual(laid.stat().st_mode & 0o777, 0o600)

    def test_the_app_under_a_ui_test_is_the_one_that_asks(self) -> None:
        self.fill()
        runner_app = self.app("Runner.app", CFBundleName="the test")
        target = self.app("Target.app", **TEXT)
        job = {"program": str(target / "Target")}
        self.assertEqual(self.start(runner_app, uitest_target_job=job)[1], {MICROPHONE})
        self.assertEqual(self.start(runner_app)[1], set())

    def test_phones_that_take_no_part(self) -> None:
        self.fill()
        app = self.app(**TEXT)
        for change in (
            {"icon_sets": None},
            {"launchd_job": []},  # our stand-in shows no question
            {"device_language": "ar"},  # the hand is on the other side there
            {"device_language": "he-IL"},
        ):
            with self.subTest(change=change):
                was = {k: getattr(self.args, k) for k in change}
                vars(self.args).update(change)
                self.assertEqual(self.start(app), ({}, set()))
                vars(self.args).update(was)
        with mock.patch.dict(os.environ, {"FROSTLINE_QUESTION_ICONS": "0"}):
            self.assertEqual(self.start(app), ({}, set()))
        self.args.device_language = "de-DE"
        self.assertEqual(self.start(app)[1], {MICROPHONE})
        self.assertEqual(self.start(app, daemon_indium_metal=None), ({}, set()))

    def test_another_ios_or_drawing_layer_has_a_set_of_its_own(self) -> None:
        name = self.fill()
        self.args.runtime_base_layer_receipt = "r2"
        said, held = self.start(self.app(**TEXT))
        self.assertEqual((said["why"], held), ("no set yet", set()))
        self.assertNotEqual(said["set"], name)
        self.args.runtime_base_layer_receipt = "r1"
        said, _ = self.start(
            self.app(**TEXT),
            daemon_indium_metal={**LAYER, "libFrostlineIndiumMetal.dylib": "bb"},
        )
        self.assertNotEqual(said["set"], name)

    def test_only_a_quiet_phone_with_settings_alone_gives_its_icons(self) -> None:
        _, record = self.quiet()
        self.assertTrue(runner.questions_due(self.args, record, 1))
        self.assertFalse(runner.questions_due(self.args, record, 2))
        self.assertFalse(
            runner.questions_due(self.args, {}, 1), "not the runtime's own app"
        )
        other = {**record, "icons": {**record["icons"], "other_app": True}}
        self.assertFalse(runner.questions_due(self.args, other, 1))
        self.args.draw_question_icons = False
        self.assertFalse(runner.questions_due(self.args, record, 1))
        loop = "if questions_due(args, record, generation) and questions_look(args, record, prefix, users):"
        self.assertEqual(RUNNER.count(loop), 1)
        self.assertEqual(
            RUNNER.count("questions_keep(args"), 2, "questions_look and its def"
        )

    def test_who_waits_for_the_drawing_sees_when_it_is_through(self) -> None:
        phone, record = self.quiet()
        runner.questions_start(self.args, record, *phone, self.app("Preferences.app"))
        self.assertEqual(record["question_icons"]["drawing"], True)
        self.assertTrue(runner.questions_due(self.args, record, 1))
        self.fill()
        self.args.draw_question_icons = (
            True  # and with a set already there nothing is waited for
        )
        self.assertTrue(runner.questions_look(self.args, record, *phone))
        self.assertIn("kept already", record["question_icons"]["drawn"])

    def test_it_waits_for_settings_word_and_not_for_ever(self) -> None:
        phone, record = self.quiet()
        self.draw(phone[1])
        (phone[1] / runner.QUESTION_DONE).unlink()
        self.assertFalse(runner.questions_look(self.args, record, *phone))
        self.assertTrue(runner.questions_due(self.args, record, 1))
        record["icons"]["since"] -= runner.QUESTION_WAIT_S + 1
        self.assertTrue(runner.questions_look(self.args, record, *phone))
        self.assertFalse(runner.questions_due(self.args, record, 1))
        self.assertEqual([p for p in self.root.iterdir() if p.is_dir()], [])

    def test_the_time_counts_from_the_phones_own_start(self) -> None:
        """on a new account the setup's Settings makes the shared cache first, minutes after its home was seeded: its icons were drawn and nobody
        waited for them (MEASURED: 25 of 25 drawn at 298 s, given up at 297 s)"""
        phone, record = self.quiet()
        self.draw(phone[1])
        (phone[1] / runner.QUESTION_DONE).unlink()
        record["icons"]["since"] -= 300
        runner.icons_begin(record, 1)
        self.assertFalse(runner.questions_look(self.args, record, *phone))
        self.assertTrue(runner.questions_due(self.args, record, 1))
        since = record["icons"]["since"]
        runner.icons_begin(record, 2)  # another app in the same phone
        self.assertEqual(record["icons"]["since"], since)
        runner.icons_begin({}, 1)  # a phone that takes no part
        source = Path(runner.__file__).read_text()
        begins = source.index("                icons_begin(record, generation)\n")
        self.assertLess(
            source.index("proc = device_generation(prefix, device,"), begins
        )
        self.assertLess(source.index("record['launch']['pid'] = proc.pid"), begins)

    def test_what_is_no_picture_or_came_past_a_tool_is_not_kept(self) -> None:
        phone, record = self.quiet()
        folder = self.draw(phone[1], **{"kTCCServiceMotion@3x.png": b"<html>"})
        icons = runner.questions_set(self.args, record)
        keep = lambda: runner.questions_keep(  # noqa: E731
            self.args, icons, runner.guest_root(phone[0]), folder
        )
        self.assertIn("no picture", keep())
        (folder / "kTCCServiceMotion@3x.png").unlink()
        (folder / "kTCCServiceMotion@3x.png").symlink_to("/etc/passwd")
        self.assertTrue(str(keep()).startswith("no: "))
        (folder / "kTCCServiceMotion@3x.png").unlink()
        (folder / "notes.txt").write_bytes(b"left out by its name")
        (folder / "a b@3x.png").write_bytes(PNG)
        tools = phone[0].parent / "exec"
        tools.mkdir()
        self.assertIn("tool", keep())
        self.assertEqual([p for p in self.root.iterdir() if p.is_dir()], [])
        tools.rmdir()
        self.assertEqual(keep(), 2)
        doc = json.loads((self.root / icons["set"] / "complete.json").read_text())
        self.assertEqual(set(doc["files"]), {MICROPHONE, CONTACTS})

    def test_a_spoiled_set_is_thrown_away(self) -> None:
        name = self.fill()
        (self.root / name / MICROPHONE).write_bytes(PNG + b"half")
        said, held = self.start(self.app(**TEXT))
        self.assertIn("thrown away", said["why"])
        self.assertEqual(held, set())
        self.assertFalse((self.root / name).exists())

    def test_the_two_kinds_of_sets_leave_each_other_in_peace(self) -> None:
        """both lie in one folder; the housekeeping of one threw away what it could not read"""
        name = self.fill()
        of = {"runtime": "r1", "layer": {"libFrostlineIndiumMetal.dylib": "aa"}}
        runner.icon_sets_retire(self.root, of)
        self.assertTrue((self.root / name / "complete.json").is_file())
        runner.icon_sets_retire(
            self.root, {**of, "layer": {"libFrostlineIndiumMetal.dylib": "bb"}}
        )
        self.assertFalse((self.root / name).exists())

    def test_an_emptied_home_and_another_app_get_theirs_too(self) -> None:
        at = RUNNER.index("if cleared or body.get('app_dir') or body.get('app'):")
        self.assertIn(
            "questions_start(args, record, prefix, users, dev_app or app)",
            RUNNER[at : at + 260],
        )
        self.assertLess(RUNNER.index("      if cleared:\n          archive_dir("), at)

    def test_who_asks_settings_for_them(self) -> None:
        """the launcher names the phone, the piece in Settings makes the calls, and says so when it is through"""
        self.assertIn(
            "os.environ.get('FROSTLINE_DRAW_QUESTION_ICONS') == '1' and base_layer_default",
            LAUNCH,
        )
        self.assertIn(
            "'--draw-question-icons', '--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_DRAW_QUESTION_ICONS=1'",
            LAUNCH,
        )
        self.assertIn('getenv("FROSTLINE_DRAW_QUESTION_ICONS")', PIECE)
        self.assertIn('#define DONE @"/Users/runner/%s"' % runner.QUESTION_DONE, PIECE)
        self.assertLess(PIECE.index('strcmp(on, "1")'), PIECE.index("dispatch_after("))
        self.assertIn(
            "observer_o2('question-icons-compile', 'question_icons.m')", RUNNER
        )


if __name__ == "__main__":
    unittest.main()
