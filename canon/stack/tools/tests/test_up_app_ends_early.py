"""An app that draws its first picture and crashes before its start is finished. `up` looked only at its screen, which came to no rest,
and answered after 120 s "its unit stopped"; the app had been dead after 0.1 s (MEASURED 12-23, proof train, a React Native app).
Run: python3 -m unittest canon/stack/tools/tests/test_up_app_ends_early.py"""

import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import run_folder_tmp, scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-app-ends-early-"))

import frostline_core as core  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_runs as FRU  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

# the core's own lines of that crash, shortened: a trap in the app, at +0x735E4 of its program
FAULT = (
    "darling: native-fault tid={pid} signal=5 code=1 pc=0x1000735E4 lr=0x10007348C x0=0x0 sp=0x1 fp=0x2 mono_us=1\n"
    "darling: native-fault-addr tid={pid} pid={pid} signal=5 code=1 addr=0x1000735E4 exe=mldr mono_us=2\n"
    "darling: native-fault-symbol tid={pid} what=pc addr=0x1000735E4 image=HelloWorld offset=0x735E4 path=/a/HelloWorld mono_us=3\n"
    "darling: native-fault-symbol tid={pid} what=lr addr=0x10007348C image=React offset=0x7348C path=/a/React mono_us=4\n"
)
# the same of a fatalError() in Swift: it traps inside Apple's shared cache, two calls below the app's own code
FAULT_BELOW = (
    "darling: native-fault-addr tid={pid} pid={pid} signal=5 code=1 addr=0x198025210 exe=mldr mono_us=2\n"
    "darling: native-fault-symbol tid={pid} what=pc addr=0x198025210 image=dyld_sim_shared_cache_arm64 offset=0x18025210 path=/c mono_us=3\n"
    "darling: native-fault-symbol tid={pid} what=lr addr=0x198025210 image=dyld_sim_shared_cache_arm64 offset=0x18025210 path=/c mono_us=4\n"
    "darling: native-fault-symbol tid={pid} what=f0 addr=0x237F43498 image=dyld_sim_shared_cache_arm64.01 offset=0xC4F3498 path=/c mono_us=5\n"
    "darling: native-fault-symbol tid={pid} what=f1 addr=0x100001108 image=EndsEarly offset=0x1108 path=/a/EndsEarly mono_us=6\n"
    "darling: native-fault-symbol tid={pid} what=f2 addr=0x100001E88 image=EndsEarly offset=0x1E88 path=/a/EndsEarly mono_us=7\n"
)
END = "linux-display real-child pid={pid} waited={pid} status=85 mono_us=5\n"
LAUNCHED = "linux-display launched actual-child pid={pid} mono_us=0\n"


class HowItEnded(unittest.TestCase):
    def ended(self, log: str, pid: int = 41) -> dict[str, Any]:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "stderr.log").write_text(log)
        return FRU.app_exit(
            {"app_run": str(folder)}, pid, scrub=lambda raw: raw, reaped_before=True
        )

    def test_a_crash_is_told_with_its_place(self) -> None:
        got = self.ended((LAUNCHED + FAULT + END).format(pid=41))
        self.assertEqual(got["exit_signal"], "SIGTRAP")
        self.assertEqual(got["fault_at"], "at HelloWorld+0x735e4")
        self.assertEqual(
            FRU.app_ended(41, got, "right after its first picture")["what"],
            "the app (pid 41) exited right after its first picture (SIGTRAP at HelloWorld+0x735e4)",
        )

    def test_a_crash_inside_apple_s_code_names_the_app_s_own_call(self) -> None:
        got = self.ended((LAUNCHED + FAULT_BELOW + END).format(pid=41))
        self.assertEqual(got["fault_at"], "in a call from EndsEarly+0x1108")
        bad_pointer = FAULT_BELOW.replace(
            "image=dyld_sim_shared_cache_arm64 offset=0x18025210",
            "image=unmapped offset=0x0",
        )
        got = self.ended((LAUNCHED + bad_pointer + END).format(pid=41))
        self.assertEqual(got["fault_at"], "in a call from EndsEarly+0x1108")

    def test_a_program_s_name_is_quoted_when_it_is_not_plain(self) -> None:
        for name, want in (
            ("Expo\u00a0Go", '"Expo\u00a0Go"'),
            ("a\u2800(b).:`c`", '"a\u2800(b).:`c`"'),
            ('a"b\\', '"a\\"b\\\\"'),
            ("n" * 120, '"' + "n" * 64 + '..."'),
            ("a.b_c+d-1", "a.b_c+d-1"),
            ("n" * 64, "n" * 64),
        ):
            with self.subTest(name=name[:20]):
                log = FAULT_BELOW.replace("image=EndsEarly", "image=" + name)
                got = self.ended((LAUNCHED + log + END).format(pid=41))
                self.assertEqual(got["fault_at"], f"in a call from {want}+0x1108")

    def test_the_calls_of_another_thread_are_not_the_crash_s(self) -> None:
        other = FAULT_BELOW.replace("tid={pid} what=f", "tid=99 what=f")
        got = self.ended((LAUNCHED + other + END).format(pid=41))
        self.assertNotIn("fault_at", got)

    def test_words_long_before_a_crash_are_not_about_it(self) -> None:
        caught = "Unhandled JS Exception: a picture did not load\n"
        many = caught + "a line of the app\n" * 30
        got = self.ended((LAUNCHED + many + FAULT + END).format(pid=41))
        self.assertNotIn("abort_reason", got)
        frames = "darling: native-fault-frame tid=41 frame=1 fp=0x1 lr=0x2\n" * 32
        got = self.ended((LAUNCHED + caught + frames + FAULT + END).format(pid=41))
        self.assertEqual(got["abort_reason"], caught.strip())

    def test_words_before_an_abort_count_however_long_its_stack_is(self) -> None:
        said = "Unhandled JS Exception: undefined is not a function\n"
        stack = "  at a call of the app\n" * 60
        abort = "frostline-abort pid=41 caller=hermes+0x1\n"
        got = self.ended((LAUNCHED + said + stack + abort + END).format(pid=41))
        self.assertEqual(got["abort_reason"], said.strip())

    def test_no_call_with_a_name_of_its_own_is_no_place(self) -> None:
        nameless = FAULT_BELOW.replace("image=EndsEarly", "image=anon")
        got = self.ended((LAUNCHED + nameless + END).format(pid=41))
        self.assertEqual(got["exit_signal"], "SIGTRAP")
        self.assertNotIn("fault_at", got)

    def test_swift_s_own_words_before_a_trap_are_quoted(self) -> None:
        said = "App/List.swift:12: Fatal error: Index out of range\n"
        got = self.ended((LAUNCHED + said + FAULT + END).format(pid=41))
        self.assertEqual(got["abort_reason"], said.strip())
        self.assertIn(
            'says it aborted: "App/List.swift:12', FRU.app_ended(41, got)["what"]
        )

    def test_the_crash_of_another_process_is_not_the_app_s(self) -> None:
        log = (LAUNCHED + END).format(pid=41) + FAULT.format(pid=77)
        got = self.ended(log)
        self.assertEqual(got["exit_signal"], "SIGTRAP")
        self.assertNotIn("fault_at", got)
        self.assertNotIn("abort_reason", got)

    def test_an_app_that_leaves_by_itself_has_no_place(self) -> None:
        log = (LAUNCHED + FAULT + END.replace("85", "100")).format(pid=41)
        got = self.ended(log)
        self.assertEqual(got["exit_status"], 1)
        self.assertNotIn("fault_at", got)


class UpLooksForTheApp(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now, self.t0 = 100.0, 100.0
        self.dead: dict[int, float] = {}  # pid: when it ended
        self.starts: list[tuple[float, int]] = []  # when a pid is in the receipt
        self.oom = False
        self.result: dict[str, Any] = {}  # what the runner wrote of this launch
        self.s = {"id": "s1", "frames": str(self.root), "app_seconds": 60}
        self.enterContext(
            mock.patch.object(core.time, "time", side_effect=lambda: self.now)
        )
        self.enterContext(mock.patch.object(core.time, "sleep", side_effect=self.sleep))
        self.enterContext(mock.patch.object(core, "app_pid", side_effect=self.app_pid))
        self.watch = mock.Mock(deferred_candidate=None)
        self.watch.ready.return_value = None
        self.watch.hold_deadline.return_value = 0
        self.watch.interval.return_value = 0.25
        self.proc = mock.Mock()
        self.proc.poll.return_value = None

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        for at, pid in self.starts:
            if self.now >= at:
                (self.root / "client-pid.txt").write_text(str(pid))

    def app_pid(self, _s: dict[str, Any]) -> int | None:
        try:
            pid = int((self.root / "client-pid.txt").read_text())
        except OSError:
            return None
        return pid if self.now < self.dead.get(pid, float("inf")) else None

    def unit_oom(self, _s: dict[str, Any], update: Callable[..., None]) -> bool:
        if self.oom:
            update(reason=FRU.OOM_REASON)
        return self.oom

    def wait(self) -> int | None:
        with mock.patch.object(core, "DEVICE", None):
            return core._wait_app_ready(
                self.watch,
                self.proc,
                self.root / "stop",
                self.t0 + 120,
                ended=core.AppEnded(self.s),
            )

    def test_an_app_that_is_gone_ends_the_wait_within_two_seconds(self) -> None:
        self.starts, self.dead = [(100.25, 41)], {41: 100.3}
        self.assertEqual(self.wait(), 41)
        self.assertLessEqual(self.now - 100.3, 2.0)

    def test_an_app_that_lives_is_waited_for_as_before(self) -> None:
        self.starts = [(100.25, 41)]
        self.assertIsNone(self.wait())
        self.assertGreaterEqual(self.now, 220)

    def test_an_app_that_is_there_again_within_a_second_has_not_ended(self) -> None:
        self.starts, self.dead = [(100.25, 41), (101.0, 42)], {41: 100.3}
        self.assertIsNone(self.wait())
        self.assertGreaterEqual(self.now, 220)

    def test_an_app_that_is_away_twice_for_a_moment_has_not_ended(self) -> None:
        self.starts = [(100.25, 41), (101.0, 42), (106.75, 43)]
        self.dead = {41: 100.3, 42: 106.0}
        self.assertIsNone(self.wait())
        self.assertGreaterEqual(self.now, 220)

    def test_before_there_is_an_app_nothing_has_ended(self) -> None:
        self.assertIsNone(self.wait())
        self.assertGreaterEqual(self.now, 220)

    def test_a_screen_that_is_ready_wins(self) -> None:
        self.starts, self.dead = [(100.25, 41)], {41: 100.3}
        self.watch.ready.side_effect = lambda: 1.0 if self.now >= 100.75 else None
        self.assertIsNone(self.wait())

    def supervise(
        self, *, stop: bool = False, died: tuple[str, str] | None = None
    ) -> list[dict[str, Any]]:
        app_run = self.root / "app"
        app_run.mkdir(exist_ok=True)
        (app_run / "result.json").write_text(json.dumps(self.result))
        (app_run / "stderr.log").write_text((LAUNCHED + FAULT + END).format(pid=41))
        if stop:
            (self.root / "stop").touch()
        update = mock.Mock()
        with (
            mock.patch.object(core, "ReadyWatch", return_value=self.watch),
            # the rest of this clock, not the machine's: nothing writes to the log here
            mock.patch.object(
                core._LaunchNews,
                "rest",
                lambda _news, longest: core.time.sleep(longest),
            ),
            mock.patch.object(core, "own_app_run", return_value=app_run),
            mock.patch.object(core, "app_exit_scrubber", return_value=lambda raw: raw),
            mock.patch.object(core, "boot_breakdown", return_value={"milestones": {}}),
            mock.patch.object(core, "phases", return_value={}),
            mock.patch.object(core, "context_id", return_value=None),
            mock.patch.object(core, "_claim_bound_check"),
            mock.patch.object(core.SS, "boot_write"),
            mock.patch.object(core, "supervise_tail", return_value=0) as tail,
            mock.patch.object(FRU, "unit_oom", side_effect=self.unit_oom),
            mock.patch.object(core, "stop_run") as stop_run,
            mock.patch.object(core, "_supervise_end", return_value=0) as end,
            mock.patch.object(core, "DEVICE", None),
        ):
            code = core._supervise_app_ready(
                self.s, self.proc, self.root / "stop", update, self.root, float("inf")
            )
        if died:
            self.assertEqual(code, 8)
            stop_run.assert_called_once()
            self.assertEqual(end.call_args.kwargs, {"terminal_state": "failed"})
        self.assertEqual(tail.call_count, 0 if died else 1)
        return [dict(call.kwargs) for call in update.call_args_list]

    def test_the_record_says_all_of_it_in_one_write(self) -> None:
        self.starts, self.dead = [(100.25, 41)], {41: 100.3}
        updates = self.supervise()
        # `up` answers at the first record that is no longer starting: nothing may be missing in it
        said = next(row for row in updates if "state" in row)
        self.assertEqual((said["state"], said["ui"]), ("ready", False))
        self.assertEqual(ERR.launch_failed_state(said), "app-exited")
        self.assertIn("SIGTRAP at HelloWorld+0x735e4", said["reason_ui"])
        self.assertEqual(said["app_exit"]["pid"], 41)
        self.assertIs(said["app_exit"]["verified"], True)
        self.assertEqual(said["app_run"], str(self.root / "app"))
        self.assertEqual(said, updates[-1])

    def test_a_phone_that_died_as_a_whole_is_not_the_app_s_crash(self) -> None:
        self.starts, self.dead = [(100.25, 41)], {41: 100.3}
        server = {"exit_signal": "SIGKILL", "t_run_s": 6.3, "generation": 1}
        for kind, why in (
            ("server-died", "darlingserver died (SIGKILL) 6.3 s into generation 1"),
            ("out-of-memory", FRU.OOM_REASON),
        ):
            with self.subTest(kind):
                self.now = 100.0
                self.oom = kind == "out-of-memory"
                self.result = {} if self.oom else {"server_death": server}
                updates = self.supervise(died=(kind, why))
                self.assertFalse(any("app_exit" in row for row in updates))
                self.assertEqual(
                    (
                        updates[-1]["state"],
                        updates[-1]["reason"],
                        updates[-1]["failure_kind"],
                    ),
                    ("failing", why, kind),
                )
                self.assertNotIn("relaunch", updates[-1]["failure_next"])

    def test_a_log_that_cannot_be_read_does_not_stop_the_supervisor(self) -> None:
        self.starts, self.dead = [(100.25, 41)], {41: 100.3}
        with mock.patch.object(FRU, "app_exit", side_effect=UnicodeError("the app")):
            said = self.supervise()[-1]
        self.assertEqual(said["app_exit"]["read_error"], "UnicodeError")
        self.assertIn("right after its first picture", said["reason_ui"])

    def test_a_test_runner_that_ends_is_no_crash(self) -> None:
        self.s["xct"] = "/run/xct.json"
        self.starts, self.dead = [(100.25, 41)], {41: 100.3}
        self.assertFalse(any("app_exit" in row for row in self.supervise()))

    def picture(self, last: bytes, first: bytes, turned: int = 1) -> list[Any]:
        """what the record names after the app has ended: [path, (width, height, first pixel of the content)]"""
        (self.root / "run").mkdir(exist_ok=True)
        (self.root / "display.rgba").write_bytes(last)
        (self.root / "run/first-presented.rgba").write_bytes(first)
        (self.root / "scene-orientation").write_text(str(turned))
        self.starts, self.dead = [(100.25, 41)], {41: 100.3}
        said: list[tuple[int, int, bytes]] = []

        def png(raw: bytes, w: int, h: int) -> bytes:
            said.append((w, h, bytes(raw[-4:])))
            return b"PNG"

        with (
            mock.patch.object(core, "screen_size", return_value=(2, 120)),
            mock.patch.object(core, "png_bytes", side_effect=png),
        ):
            updates = self.supervise()
        path = updates[-1].get("last_picture")
        if path:
            self.assertEqual(Path(path).read_bytes(), b"PNG")
        return [path, *said]

    @staticmethod
    def screen(last: bytes) -> bytes:
        return b"\1\1\1\xff" * 239 + last

    def test_the_picture_that_was_seen_stays_in_the_run(self) -> None:
        seen, first = self.screen(b"SEEN"), self.screen(b"1st.")
        path = str(self.root / "last-picture.png")
        self.assertEqual(self.picture(seen, first), [path, (2, 120, b"SEEN")])

    def test_a_screen_that_shows_nothing_any_more_gives_the_first_picture(self) -> None:
        blank, first = b"\0\0\0\xff" * 240, self.screen(b"1st.")
        path = str(self.root / "last-picture.png")
        self.assertEqual(self.picture(blank, first), [path, (2, 120, b"1st.")])

    def test_a_clock_above_an_empty_screen_is_no_picture(self) -> None:
        clock = b"12:3" + b"\0\0\0\xff" * 239  # the status bar is in the first 100 rows
        first = self.screen(b"1st.")
        self.assertEqual(self.picture(clock, first)[1], (2, 120, b"1st."))

    def test_half_a_picture_is_no_picture(self) -> None:
        half, first = self.screen(b"SEEN")[4:], self.screen(b"1st.")
        self.assertEqual(self.picture(half, first)[1], (2, 120, b"1st."))

    def test_without_a_picture_the_crash_is_told_all_the_same(self) -> None:
        self.assertEqual(self.picture(b"", b""), [None])

    def test_a_picture_the_device_put_there_as_a_link_is_not_written_through(
        self,
    ) -> None:
        mine = self.root / "mine"
        mine.write_text("mine")
        (self.root / "last-picture.png").symlink_to(mine)
        screen, kept = self.screen(b"SEEN"), self.root / "last-picture.png"
        self.assertEqual(self.picture(screen, screen)[0], str(kept))
        self.assertFalse(kept.is_symlink())
        self.assertEqual(kept.stat().st_mode & 0o777, 0o600)
        self.assertEqual(mine.read_text(), "mine")

    def test_a_landscape_app_s_picture_is_upright(self) -> None:
        screen = self.screen(b"SEEN")
        self.assertEqual(self.picture(screen, screen, turned=3)[1][:2], (120, 2))

    def test_a_down_meanwhile_is_no_crash(self) -> None:
        self.starts, self.dead = [(100.25, 41)], {41: 100.3}
        self.assertFalse(any("app_exit" in row for row in self.supervise(stop=True)))

    def test_a_down_in_the_very_look_that_finds_it_gone_is_no_crash(self) -> None:
        def look(_ended: core.AppEnded) -> int:
            (self.root / "stop").touch()
            return 41

        with mock.patch.object(core.AppEnded, "pid", look):
            self.assertFalse(any("app_exit" in row for row in self.supervise()))


class BeforeAnyPicture(unittest.TestCase):
    """An app that ends in its first lines, before it draws: `up` said "app exited before first UI" and no word of why (MEASURED 12-23),
    with "Fatal error: Unexpectedly found nil …" in the app's log."""

    NIL = "App.swift:14: Fatal error: Unexpectedly found nil while unwrapping an Optional value\n"

    def told(
        self,
        log: str,
        pid: str | None = "41",
        death: dict[str, Any] | None = None,
        **record: str | None,
    ) -> dict[str, Any]:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shown = pid if pid == "1" else "41"
        (self.root / "stderr.log").write_text(log.replace("{pid}", shown))
        (self.root / "result.json").write_text(
            json.dumps({"server_death": death} if death else {})
        )
        if pid is not None:
            (self.root / "client-pid.txt").write_text(pid)
        s = {
            "id": "s1",
            "frames": str(self.root),
            "ui_timeout": 60,
            "app_exited_before_ui": 1.0,
            **record,
        }
        with (
            mock.patch.object(core, "own_app_run", return_value=self.root),
            mock.patch.object(core, "app_exit_scrubber", return_value=lambda raw: raw),
            mock.patch.object(FRU, "pid_reaped", return_value=True),
            mock.patch.object(FRU, "unit_oom", return_value=False),
        ):
            return core._no_picture(s, core.early_exit_loader_line(s))

    def test_the_app_s_own_words_are_in_the_record(self) -> None:
        said = self.told(LAUNCHED + self.NIL + FAULT_BELOW + END)
        self.assertEqual(said["app_exit"]["exit_signal"], "SIGTRAP")
        self.assertIs(said["app_exit"]["verified"], True)
        self.assertEqual(said["app_run"], str(self.root))
        self.assertTrue(
            said["reason_ui"].startswith(
                "the app (pid 41) exited before its first picture (SIGTRAP in a call from EndsEarly+0x1108): "
            ),
            said["reason_ui"],
        )
        self.assertIn(self.NIL.strip(), said["reason_ui"])

    def test_an_app_that_leaves_by_itself_is_told_with_its_status(self) -> None:
        said = self.told(LAUNCHED + END.replace("85", "0"))
        self.assertEqual(
            said["reason_ui"],
            "the app (pid 41) exited before its first picture (exit status 0)",
        )

    def test_what_is_not_known_stays_the_sentence_it_was(self) -> None:
        dead = {"exit_signal": "SIGKILL", "t_run_s": 6.3, "generation": 1}
        cases: dict[str, dict[str, Any]] = {
            "no process of it is known": {"pid": None},
            "a number the device made up": {"pid": "1"},
            "no number": {"pid": "x"},
            "its phone died": {"death": dead},
        }
        for name, case in cases.items():
            with self.subTest(name):
                self.assertEqual(
                    self.told(LAUNCHED + FAULT + END, **case),
                    {"reason_ui": "app exited before first UI"},
                )
        with self.subTest("its log says nothing of an end"):
            self.assertEqual(
                self.told(LAUNCHED), {"reason_ui": "app exited before first UI"}
            )

    def test_the_runner_s_error_is_the_reason(self) -> None:
        self.assertEqual(
            self.told(LAUNCHED + FAULT + END, runner_error="no room"),
            {"reason_ui": "app exited before first UI: runner: no room"},
        )

    def test_the_loader_s_own_line_is_the_reason(self) -> None:
        with mock.patch.object(
            core, "early_exit_loader_line", return_value=("dyld: no such library", "do")
        ):
            self.assertEqual(
                self.told(LAUNCHED + FAULT + END),
                {
                    "reason_ui": "app exited before first UI: dyld: no such library",
                    "loader_line": "dyld: no such library",
                    "loader_next": "do",
                },
            )

    def test_no_picture_in_time_is_no_end(self) -> None:
        self.assertEqual(
            self.told(LAUNCHED + FAULT + END, app_exited_before_ui=None),
            {"reason_ui": "no first UI within 60 s"},
        )


class WhatUpAnswers(unittest.TestCase):
    WITHOUT = "canon4.19 launch: services=False auto=False\n"

    def answer(
        self, when: str, record: dict[str, Any], launched: str = "", **ended: object
    ) -> core.Fail:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "s1"
        (folder / "run").mkdir(parents=True)
        (folder / "run/launch.stdout").write_text(launched)
        exit_ = {"pid": 41, "exit_signal": "SIGTRAP", "verified": True, **ended}
        host = mock.Mock()
        host.Fail, host.ERR, host.DEVICE, host.HUMAN = core.Fail, ERR, "d1", False
        host.RUNS = folder.parent
        host.read_session.return_value = {
            "id": "s1",
            "state": "ready",
            "ui": False,
            "app": {"source": "/apps/MyApp.app"},
            "app_exited_before_ui": 1.0,
            "app_exit": exit_,
            "reason_ui": FRU.app_ended(41, exit_, when)["what"],
            **record,
        }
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
        with self.assertRaises(core.Fail) as cm:
            up_effects.finish_launch(
                Namespace(no_wait=False), host, carry, running=True, transient={}
            )
        f = cm.exception
        self.assertEqual(f.kind, "launch-failed")
        self.assertEqual(
            (f.extra["why"], f.extra["state"]), ("app-exited", "app-exited")
        )
        self.assertEqual(f.extra["app_exit"], exit_)
        self.assertTrue(
            f.message.endswith("a minute more, for frostline relaunch"), f.message
        )
        return f

    def test_the_crash_and_the_command_that_shows_the_rest(self) -> None:
        f = self.answer(
            "right after its first picture",
            {"first_ui": 1.0, "last_picture": "/runs/s1/last-picture.png"},
            fault_at="at HelloWorld+0x735e4",
        )
        self.assertTrue(
            f.message.startswith(
                "the app (pid 41) exited right after its first picture (SIGTRAP at HelloWorld+0x735e4)"
            ),
            f.message,
        )
        self.assertEqual(f.extra["last_picture"], "/runs/s1/last-picture.png")
        self.assertTrue(f.extra["next"].startswith("frostline autopsy"), f.extra)

    def test_an_app_that_ends_before_any_picture_can_be_tried_with_the_services(
        self,
    ) -> None:
        """Apps start without part of iOS's services. No app that needs them to draw is known, so nothing starts them by guess: the one
        that does is a typed line away."""
        offer = "--variant services"
        f = self.answer("before its first picture", {}, self.WITHOUT)
        self.assertEqual(f.extra["next"], "frostline autopsy")
        self.assertTrue(
            f.extra["hint"].endswith(
                "; if this happens only here, start it on a new device with --variant services"
            ),
            f.extra["hint"],
        )
        with self.subTest("the runner's record says that the phone did not end it"):
            f = self.answer(
                "before its first picture", {}, self.WITHOUT, killed_by=None
            )
            self.assertIn(offer, f.extra["hint"])
        for name, case in {
            "its own words say why": {"abort_reason": "Fatal error: found nil"},
            "the phone ended it": {"killed_by": "render-watchdog", "watchdog": {}},
            "iOS ended it": {"ended_by_ios": {"why": "no scenes", "hint": "add one"}},
        }.items():
            with (
                self.subTest(name),
                mock.patch.object(FRU, "watchdog_text", return_value="it drew nothing"),
            ):
                f = self.answer("before its first picture", {}, self.WITHOUT, **case)
                self.assertNotIn(offer, str(f.extra))
        with self.subTest("it ran with them"):
            services = self.WITHOUT.replace("services=False", "services=True")
            f = self.answer("before its first picture", {}, services)
            self.assertNotIn(offer, str(f.extra))
        with self.subTest("it drew a picture"):
            f = self.answer("before", {"first_ui": 1.0}, self.WITHOUT)
            self.assertNotIn(offer, str(f.extra))


if __name__ == "__main__":
    unittest.main()
