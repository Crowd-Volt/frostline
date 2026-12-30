"""A launch refused before iOS starts is worded the same on every route (fresh VM 12-15, sealed 4.38.39, Ubuntu 24.04).

The installer's first launch printed "warning, no first screen (app exited before first UI: runner: runner exited with
status 1: RuntimeError('runtime-before failed') ...); your apps may still work". The step refuses every launch, so:
- `up` says what the step means and what to run, on the runner-ended route too (not only once cleanup-done is seen);
- prewarm passes those words and the next step on to setup;
- setup's first-launch stage fails with those words instead of a warning that apps may still work.
"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-refused-runtime-"))

import frostline_core as core  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_setup as SETUP  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

REFUSED = {
    "status": "blocked",
    "error": "RuntimeError('runtime-before failed')",
    "steps": [
        {"name": "core-authenticated", "exit": 0},
        {"name": "runtime-before", "exit": 2},
    ],
}
OTHER = {"error": "RuntimeError('x')", "steps": [{"name": "app-before", "exit": 1}]}
WORDS, NEXT = ERR.PREP_STEP_WORDS["runtime-before"]


class UpOnTheRunnerEndedRoute(unittest.TestCase):
    """the supervisor saw the runner end before the first UI: state ready, ui False, runner_error set"""

    def finish(self, result: object, **record: object) -> core.Fail:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "s1"
        (folder / "run").mkdir(parents=True)
        host = mock.Mock()
        host.Fail, host.ERR, host.DEVICE, host.HUMAN = core.Fail, ERR, "d1", False
        host.RUNS = folder.parent
        host.read_session.return_value = {
            "id": "s1",
            "state": "ready",
            "ui": False,
            "runner_error": "runner exited with status 1: RuntimeError('runtime-before failed') (x/result.json)",
            "reason_ui": "app exited before first UI: runner: runner exited with status 1",
            **record,
        }
        host.own_app_run.return_value = folder / "app-run"
        carry = {
            "session": "s1",
            "run": str(folder),
            "budget": 300,
            "app_seconds": 600,
            "lifetime": {},
            "free_gb": 10,
            "cache_warning": None,
            "recipe_app": None,
            "given": {},
            "replayed": {},
            "t_start": 100,
        }
        with (
            mock.patch.object(up_effects.FRU, "read_guest_json", return_value=result),
            self.assertRaises(core.Fail) as cm,
        ):
            up_effects.finish_launch(
                Namespace(no_wait=False), host, carry, running=True, transient={}
            )
        return cm.exception

    def test_a_refused_runtime_says_what_it_means_and_to_run_doctor(self) -> None:
        f = self.finish(REFUSED)
        self.assertEqual(f.kind, "launch-failed")
        self.assertIn(WORDS, f.message)
        self.assertNotIn("RuntimeError", f.message)
        self.assertIn("frostline --device d1 down", f.message)
        self.assertEqual(f.extra["step"], "runtime-before")
        self.assertTrue(f.extra["next"].startswith("frostline doctor"), f.extra)

    def test_another_failed_step_or_no_record_keeps_the_runner_s_words(self) -> None:
        for result in (OTHER, None, {"steps": "x"}):
            with self.subTest(result=result):
                f = self.finish(result)
                self.assertIn("app exited before first UI", f.message)
                self.assertNotIn("step", f.extra)

    def test_a_start_that_frostline_ended_itself_says_so(self) -> None:
        # MEASURED 2026-12-25: `up` said only "app exited before first UI"; which check had stopped it stood in the run's app.stderr
        why = "resource view generation differs from its build identity"
        f = self.finish(
            None,
            runner_error=None,
            app_exited_before_ui=1.0,
            own_check=why,
            reason_ui="app exited before first UI: Frostline ended it: its own check of the files a phone starts from failed: "
            + why,
            last_picture="/runs/s1/last-picture.png",  # it may come after the first picture
        )
        self.assertEqual(f.kind, "launch-failed")
        self.assertIn(why, f.message)
        self.assertEqual((f.extra["why"], f.extra["own_check"]), ("own-check", why))
        self.assertEqual(f.extra["last_picture"], "/runs/s1/last-picture.png")
        self.assertEqual(
            (f.extra["next"], f.extra["or"]), ("frostline down", ["frostline doctor"])
        )
        self.assertIn("give the same command again", f.extra["hint"])


class PrewarmPassesTheWordsOn(unittest.TestCase):
    def row(
        self, answer: dict[str, Any], down: Exception | None = None
    ) -> dict[str, Any]:
        return self.rows([answer], down)[0]

    def rows(
        self, answers: list[dict[str, Any]], down: Exception | None = None
    ) -> list[dict[str, Any]]:
        app = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Preferences.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(b"")
        ups = [
            subprocess.CompletedProcess(
                [], 1, json.dumps(ERR.settled(answer)) + "\n", ""
            )
            for answer in answers
        ]
        ended = down or subprocess.CompletedProcess([], 0, "", "")
        with contextlib.ExitStack() as stack:
            for name, value in (
                ("read_session", None),
                ("_launch_caches", {"custody": "hit"}),
                ("down_own", ["true"]),
                ("INSTALLED", False),
            ):
                stack.enter_context(
                    mock.patch.object(core, name, return_value=value)
                    if callable(getattr(core, name))
                    else mock.patch.object(core, name, value)
                )
            stack.enter_context(
                mock.patch.object(core.subprocess, "run", side_effect=[ended] * 3)
            )
            run_up = stack.enter_context(
                mock.patch.object(core, "_run_up", side_effect=ups)
            )
            out = core.cmd_prewarm(
                Namespace(
                    app=[str(app)],
                    shot=None,
                    timeout=60,
                    variant="",
                    cache="later",
                    order="later",
                )
            )
        self.assertEqual(run_up.call_count, len(answers))
        return out["apps"]

    def test_a_row_says_how_long_the_launch_was_waited_for(self) -> None:
        """14 s until it had answered, of which its own clock knows 9; the stop after it takes 26 s more"""
        now = [1000.0]

        def launch(*_a: object, **_k: object) -> dict[str, Any]:
            now[0] += 14
            return {"ok": True, "boot": {"first_frame": 9.0}}

        def stopped(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
            now[0] += 26
            return subprocess.CompletedProcess([], 0, "", "")

        with (
            mock.patch.object(core.time, "time", lambda: now[0]),
            mock.patch.object(core, "_prewarm_up", side_effect=launch),
            mock.patch.object(core, "_prewarm_lsd_store", return_value=None),
            mock.patch.object(core.subprocess, "run", side_effect=stopped),
            mock.patch.object(core, "read_session", return_value=None),
            mock.patch.object(core, "_launch_caches", return_value={"custody": "hit"}),
            mock.patch.object(core, "down_own", return_value=["true"]),
            mock.patch.object(core, "INSTALLED", new=False),
            tempfile.TemporaryDirectory() as d,
        ):
            (Path(d) / "Info.plist").write_bytes(b"")
            asked = Namespace(
                app=[d], shot=None, timeout=60, variant="", cache="later", order="later"
            )
            row = core.cmd_prewarm(asked)["apps"][0]
        took = (row["waited_s"], row["first_frame_s"], row["seconds"])
        self.assertEqual(took, (14.0, 9.0, 40.0))

    def test_only_an_ios_beside_the_default_one_waits_for_its_icons(self) -> None:
        """the default iOS has them from its shared-cache build; one that did not start has none to wait for"""
        for runtime, ok, waited in (
            ("27.2", True, 1),
            (None, True, 0),
            ("27.2", False, 0),
        ):
            stopped = subprocess.CompletedProcess([], 0, "", "")
            with (
                self.subTest(runtime=runtime, ok=ok),
                mock.patch.object(core, "_prewarm_up", return_value={"ok": ok}),
                mock.patch.object(core, "_prewarm_lsd_store", return_value=None),
                mock.patch.object(core, "_icons_drawn") as drawn,
                mock.patch.object(core.subprocess, "run", return_value=stopped),
                mock.patch.object(
                    core, "read_session", return_value={"app_run": "/its/run"}
                ),
                mock.patch.object(core, "_launch_caches", return_value={}),
                mock.patch.object(core, "down_own", return_value=["true"]),
                mock.patch.object(core, "INSTALLED", new=False),
                tempfile.TemporaryDirectory() as d,
            ):
                (Path(d) / "Info.plist").write_bytes(b"")
                asked = Namespace(
                    app=[d],
                    shot=None,
                    timeout=60,
                    variant="",
                    runtime=runtime,
                    cache="later",
                    order="later",
                )
                with contextlib.suppress(core.Fail):
                    core.cmd_prewarm(asked)
                self.assertEqual(bool(drawn.call_count), bool(waited))
                if waited:
                    drawn.assert_called_with("/its/run")

    def test_the_phone_of_a_person_who_was_first_is_the_check_of_the_kit(self) -> None:
        """An `up` that waited for an update gets in before the update's own first start"""
        busy = {"ok": False, "error": "busy", "message": "1 device session is running"}
        cli = str(Path(core.CLI_FILE).resolve())
        phone = {"device": "mine", "supervisor_cli": cli, "state": "launching"}
        looks: list[list[tuple[str, dict[str, Any]]]] = []

        def live() -> list[tuple[str, dict[str, Any]]]:
            return looks.pop(0) if len(looks) > 1 else looks[0]

        with (
            mock.patch.object(core, "live_sessions", side_effect=live),
            mock.patch.object(core.time, "sleep") as slept,
        ):
            ready = {**phone, "state": "ready", "ui": True}
            looks[:] = [[("mine", phone)], [("mine", phone)], [("mine", ready)]]
            with contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual(self.row(busy)["proved_by"], "mine")
            self.assertEqual(slept.call_count, 2)
            self.assertEqual(
                said.getvalue().count("your own phone (mine) started first"), 1
            )
            slept.reset_mock()
            # a phone that ended without a picture, or whose app did and that stays, one of another kit, the background's own: setup
            # starts one itself, at once
            for others in (
                [],
                [("mine", {**ready, "supervisor_cli": "/opt/other/frostline.py"})],
                [(core.BG_DEVICE, {**ready, "device": core.BG_DEVICE})],
                [("mine", {**ready, "standby": {"pool": True}})],
                [("mine", {**ready, "ui": False})],
            ):
                looks[:] = [others]
                row = self.rows([busy, {"ok": True}])[0]
                self.assertEqual((row["ok"], row["attempt"]), (True, 2))
                self.assertNotIn("proved_by", row)
            slept.assert_not_called()
            # one that never comes to a picture: waited for once, not again beside setup's own start
            looks[:] = [[("mine", phone)]]
            clock = iter(range(0, 9999, 40))
            with (
                mock.patch.object(core.time, "monotonic", side_effect=clock),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertNotIn("proved_by", self.rows([busy, busy])[0])
            self.assertLess(next(clock), 60 + 4 * 40)

    def test_a_look_that_hangs_does_not_leave_the_phone_running(self) -> None:
        """MEASURED 12-30: the look at the first phone of a new member hung, its timeout ended the whole command, and that phone kept
        the machine until its 10 minutes were over"""
        ran: list[list[str]] = []

        def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            ran.append(argv)
            if "look" in argv:
                raise subprocess.TimeoutExpired(argv, 60)
            return subprocess.CompletedProcess(argv, 0, "", "")

        with (
            mock.patch.object(core, "_prewarm_up", return_value={"ok": True}),
            mock.patch.object(core, "_prewarm_lsd_store", return_value=None),
            mock.patch.object(core.subprocess, "run", side_effect=run),
            mock.patch.object(core, "read_session", return_value=None),
            mock.patch.object(core, "_launch_caches", return_value={}),
            mock.patch.object(core, "down_own", return_value=["its", "down"]),
            mock.patch.object(core, "INSTALLED", new=False),
            tempfile.TemporaryDirectory() as d,
        ):
            (Path(d) / "Info.plist").write_bytes(b"")
            shot = str(Path(d) / "shot.png")
            asked = Namespace(app=[d], shot=shot, timeout=60, variant="", cache="later")
            row = core.cmd_prewarm(asked)["apps"][0]
        self.assertEqual(
            (row["ok"], row["down_ok"], ran[1]), (True, True, ["its", "down"])
        )

    def test_a_first_start_that_gave_way_counts_the_persons_phone(self) -> None:
        """it was ended for the member's own `up`, whose phone has no session yet for a moment"""
        gone = {
            "ok": False,
            "error": "launch-failed",
            "stopped_by": {"why": core.FIRST_START_YIELDED},
        }
        cli = str(Path(core.CLI_FILE).resolve())
        phone = {"device": None, "supervisor_cli": cli, "state": "ready", "ui": True}
        looks: list[list[tuple[str, dict[str, Any]]]] = [[], [], [("mine", phone)]]
        with (
            mock.patch.object(
                core,
                "live_sessions",
                side_effect=lambda: looks.pop(0) if len(looks) > 1 else looks[0],
            ),
            mock.patch.object(core, "_session_device", return_value="mine"),
            mock.patch.object(core.time, "sleep") as slept,
        ):
            rows = self.rows([gone])
            self.assertEqual(slept.call_count, 2)
        self.assertEqual(
            [(r["attempt"], bool(r.get("proved_by"))) for r in rows], [(1, True)]
        )
        # somebody's own `down` of it is no reason to wait for a phone
        with mock.patch.object(core, "live_sessions", side_effect=AssertionError):
            self.assertNotIn(
                "proved_by", self.row({**gone, "stopped_by": {"why": "done"}})
            )

    def test_a_refused_launch_row_carries_the_words_and_next(self) -> None:
        answer = {
            "ok": False,
            "error": "launch-failed",
            "message": "the launch ended before the home screen: " + WORDS,
            "why": "ended-early",
            "step": "runtime-before",
            "next": NEXT,
        }
        row = self.row(answer)
        self.assertFalse(row["ok"])
        self.assertEqual(row["refused"], WORDS)
        self.assertEqual({k: row[k] for k in ("next", "hint")}, NEXT.said())

    def test_a_row_names_the_kind_and_a_launch_without_an_answer_is_out_of_time(
        self,
    ) -> None:
        full = {"ok": False, "error": "full", "message": "no room for another device"}
        self.assertEqual(self.row(full)["error"], "full")
        self.assertIsNone(self.row({"ok": True})["error"])
        late = subprocess.TimeoutExpired("up", 720)
        with mock.patch.object(core, "_run_up", side_effect=late):
            answer = core._prewarm_up(["f"], timeout=720)
        self.assertEqual(
            (answer["error"], self.row(answer)["limit_s"]), ("timeout", 720)
        )
        self.assertEqual(self.row({"ok": False, "error": "timeout"})["limit_s"], 60)
        self.assertNotIn("limit_s", self.row(full))
        # MEASURED 12-23: a phone that hung 3 s after iOS had started was said to have "not begun": every phase run.sh writes is told apart
        run_sh = (TOOLS.parent / "runner/run.sh").read_text()
        stages: list[str | None] = [
            None,
            *re.findall(r"^ *phase ([a-z-]+)$", run_sh, re.M),
        ]
        self.assertIn("launch-returned", stages)
        for stage in stages:
            slow = {"ok": False, "error": "timeout", "stage": stage}
            self.assertEqual(self.row(slow)["began"], stage == "launch-returned", stage)
        ended = {"ok": False, "error": "launch-failed", "stopped_by": {"why": "down"}}
        self.assertEqual(self.row(ended)["error"], "stopped")

    def test_a_launch_whose_end_takes_too_long_keeps_its_own_answer(self) -> None:
        late = subprocess.TimeoutExpired("down", 180)
        row = self.row({"ok": False, "error": "timeout"}, down=late)
        self.assertEqual((row["error"], row["down_ok"]), ("timeout", False))
        self.assertTrue(self.row({"ok": True})["down_ok"])

    def test_another_failure_carries_no_words(self) -> None:
        row = self.row({"ok": False, "error": "launch-failed", "step": "app-before"})
        self.assertFalse(row["ok"])
        self.assertNotIn("refused", row)


class Stage:
    def __init__(self, said: list[tuple[str, str]]) -> None:
        self.said, self.extra = said, ""

    def __enter__(self) -> "Stage":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def note(self, text: str) -> None:
        pass

    def ok(self, text: str | None = None) -> None:
        self.said.append(("ok", text or ""))

    def warn(self, text: str | None = None) -> None:
        self.said.append(("warn", text or ""))

    def failed(self, text: str | None = None) -> None:
        self.said.append(("fail", text or ""))


class UI:
    def __init__(self) -> None:
        self.said: list[tuple[str, str]] = []

    def stage(self, *_: object, **__: object) -> Stage:
        return Stage(self.said)

    def detail(self, *_: object) -> None:
        pass


class SetupsFirstLaunchStage(unittest.TestCase):
    @contextlib.contextmanager
    def box(self) -> Generator[Path, None, None]:
        with tempfile.TemporaryDirectory() as tmp:
            layer = Path(tmp) / "layer"
            app = layer / "RuntimeRoot/Applications/Preferences.app"
            app.mkdir(parents=True)
            (app / "Info.plist").write_bytes(b"")
            with mock.patch.dict(
                "os.environ", {"FROSTLINE_HOME": tmp, "FROSTLINE_STATE": tmp}
            ):
                yield layer

    def said(self, row: dict[str, Any]) -> tuple[str, str]:
        ui = UI()
        reply = subprocess.CompletedProcess(
            [], 1, json.dumps(ERR.settled({"ok": False, "apps": [row]})) + "\n", ""
        )
        with (
            self.box() as layer,
            mock.patch.object(SETUP.subprocess, "run", return_value=reply),
        ):
            SETUP.prewarm(Namespace(no_prewarm=False, prewarm_app=None), ui, layer)
        self.assertEqual(len(ui.said), 1, ui.said)
        return ui.said[0]

    def test_a_refused_runtime_fails_the_stage_with_what_to_run(self) -> None:
        mark, text = self.said(
            {
                "ok": False,
                "message": "the launch ended before the home screen: " + WORDS,
                "refused": WORDS,
                "next": NEXT,
            }
        )
        self.assertEqual(mark, "fail")
        self.assertIn(WORDS, text)
        self.assertIn("Every launch is refused", text)
        self.assertIn("frostline doctor", text)
        self.assertNotIn("may still", text)

    def test_any_other_failure_says_when_apps_may_still_start(self) -> None:
        mark, text = self.said({"ok": False, "message": "no first UI within 300 s"})
        self.assertEqual(mark, "warn")
        self.assertIn("no first UI within 300 s", text)
        self.assertIn("when every row is ok", text)


if __name__ == "__main__":
    unittest.main()
