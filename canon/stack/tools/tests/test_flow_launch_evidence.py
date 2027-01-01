"""p-launch-log: a flow step that fails during or right after a launch keeps what explains it.

CI 12-08..12-10 (ci-proof-04 section 2): three flows failed at `_common/launch.yaml` step 1.2 after a 15-30 s relaunch.
Every tree read answered that the in-app observer was not running, or the app sat on its splash. The report held no app or
device log, and the run folder is not readable without sudo, so the cause could not be told. Now the report and the flow's
output keep, under `launch`: whether the app lives (or its exit status or signal), the observer's state, and the bounded
tails of the app's stderr, stdout and JS console since that launch, scrubbed. Launch secrets withhold the logs."""

import json
import os
import signal
import subprocess
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import run_folder_tmp, scratch_dir
from test_flow_maestro import APP, F

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

FLOW = (
    "appId: dev.example.app\n---\n"
    "- launchApp\n"
    "- extendedWaitUntil: {visible: {id: home}, timeout: 2000}\n"
)
PASSING_REPORT_KEYS = {
    "ok",
    "file",
    "name",
    "appId",
    "app_id_alias",
    "files",
    "flow_s",
    "passed",
    "warned",
    "failed",
    "skipped",
    "retried",
    "output",
    "steps",
}


def dead_pid() -> int:
    """a PID that was a process and is not one now"""
    child = subprocess.Popen(["true"])
    child.wait()
    return child.pid


class LaunchEvidence(unittest.TestCase):
    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        self.app_run, self.frames = self.d / "run", self.d / "prefix" / "frames"
        self.app_run.mkdir()
        self.frames.mkdir(parents=True)
        self.out = self.d / "out"
        self.out.mkdir()
        F.STATE.mkdir(parents=True, exist_ok=True)  # the observer counter lives there
        self.session: dict[str, Any] = {
            "id": f"launch-evidence-{id(self)}",
            "state": "ready",
            "app": {"bundle_id": APP},
            "app_run": str(self.app_run),
            "frames": str(self.frames),
            "run": str(self.d),
        }
        self.log("stderr.log", "before-launch: an earlier generation\n")
        self.on_launch: list[tuple[str, str]] = [
            ("stderr.log", "linux-display real-child started\n"),
            ("frostline-js-console.log", "[js] Running main application\n"),
        ]
        self.wait_error = F.StepFailed(
            "extendedWaitUntil visible id home still not visible after 2.0 s"
        )

    def log(self, name: str, text: str) -> None:
        folder = self.frames if name.startswith("frostline-") else self.app_run
        with (folder / name).open("a") as f:
            f.write(text)

    def fake_step(self, s: object, st: dict, out_dir: object, state: dict) -> dict:
        if st["cmd"] == "launchApp":
            for name, text in self.on_launch:
                self.log(name, text)
            return {"relaunched": "native"}
        raise self.wait_error

    def run_flow(
        self, text: str = FLOW, *, env: tuple[str, ...] = (), app_pid: int | None = None
    ) -> dict[str, Any]:
        """the flow's result (its Fail's fields when it failed) and report.json"""
        path = self.d / "f.yaml"
        path.write_text(text)
        words = ["test", "flow", str(path), "--output", str(self.out)]
        for kv in env:
            words += ["-e", kv]
        args = F.parser().parse_args(words)
        with (
            mock.patch.object(F, "read_session", return_value=self.session),
            mock.patch.object(F, "live_session", return_value=self.session),
            mock.patch.object(F, "supervisor_alive", return_value=True),
            mock.patch.object(F, "fixture", return_value=None),
            mock.patch.object(F, "flow_step", side_effect=self.fake_step),
            mock.patch.object(F, "frame_bytes", return_value=None),
            mock.patch.object(F, "forward_failure_indicators", return_value=[]),
            mock.patch.object(F, "flow_left_up", return_value=None),
            mock.patch.object(F, "app_pid", return_value=app_pid),
            mock.patch.object(
                F, "get_tree", side_effect=F.Fail("timeout", "no observer result")
            ),
        ):
            try:
                result = dict(F.cmd_flow(args))
            except F.Fail as failure:
                result = dict(failure.extra, message=failure.message, kind=failure.kind)
        result["report_file"] = json.loads((self.out / "report.json").read_text())
        return result

    def test_a_phone_whose_server_died_is_no_failed_flow(self) -> None:
        """a suite runs a flow again unless it ended at a step (11) or was refused (2): this one counted as FAILED"""
        died = {"pid": 5, "exit_signal": "SIGABRT", "generation": 7}
        for death, kind, code in (
            (died, "gone", 6),
            (dict(died, teardown=True), "flow-failed", 11),
        ):
            with self.subTest(kind=kind):
                (self.app_run / "result.json").write_text(
                    json.dumps({"server_death": death})
                )
                result = self.run_flow()
                self.assertEqual((result["kind"], F.EXIT[result["kind"]]), (kind, code))
                self.assertEqual("server_died" in result["report_file"], kind == "gone")
                self.assertEqual(
                    "the phone's server died" in result["message"], kind == "gone"
                )
                self.assertEqual(result["report_file"]["steps"][-1]["status"], "failed")

    def test_the_app_died_by_a_signal(self) -> None:
        pid = dead_pid()
        (self.frames / "client-pid.txt").write_text(str(pid))
        self.session["app_exit"] = {
            "pid": pid,
            "verified": True,
            "exit_signal": "SIGSEGV",
        }
        self.on_launch.append(("stderr.log", "Thread 0 crashed: EXC_BAD_ACCESS\n"))
        launch = self.run_flow()["launch"]
        self.assertEqual(
            launch["app"], {"pid": pid, "exit_signal": "SIGSEGV", "alive": False}
        )
        self.assertEqual(
            launch["logs"]["native"],
            ["linux-display real-child started", "Thread 0 crashed: EXC_BAD_ACCESS"],
        )  # since the launch: the earlier generation's line is not there
        self.assertEqual(launch["logs"]["js"], ["[js] Running main application"])
        self.assertNotIn(
            "stdout", launch["logs"]
        )  # a log the app never wrote is left out

    def test_the_runner_receipt_gives_the_signal(self) -> None:
        """lab 5 device proof: the app SIGSEGVed mid-wait; the session's app_exit had no status yet, and the launcher stamps
        every line with mono_us, which the receipt pattern did not allow"""
        pid = dead_pid()
        (self.frames / "client-pid.txt").write_text(str(pid))
        self.session["app_exit"] = {"pid": pid, "verified": True}
        receipt = f"linux-display real-child pid={pid} waited={pid} status=8b mono_us=466088901\n"
        self.on_launch.append(("stderr.log", receipt))
        launch = self.run_flow()["launch"]
        self.assertEqual(
            launch["app"], {"pid": pid, "exit_signal": "SIGSEGV", "alive": False}
        )

    def test_the_app_exited_with_a_status(self) -> None:
        pid = dead_pid()
        (self.frames / "client-pid.txt").write_text(str(pid))
        self.session["app_exit"] = {"pid": pid, "verified": True, "exit_status": 1}
        result = self.run_flow()
        self.assertEqual(
            result["launch"]["app"], {"pid": pid, "exit_status": 1, "alive": False}
        )
        self.assertEqual(
            result["report_file"]["launch"], result["launch"]
        )  # the report keeps the same

    def abort(self) -> tuple[int, str]:
        pid = dead_pid()
        (self.frames / "client-pid.txt").write_text(str(pid))
        self.session["app_exit"] = {"pid": pid, "verified": True}
        words = "libc++abi: terminating due to uncaught exception of type facebook::jsi::JSError: Value is undefined, expected an Object"
        self.on_launch += [
            ("stderr.log", f"linux-display launched actual-child pid={pid}\n"),
            ("stderr.log", words + "\n"),
            (
                "stderr.log",
                f"frostline-abort pid={pid} caller=libc++abi.dylib+0x147d0 frames=hermesvm+0x1a094\n",
            ),
        ]
        return pid, words

    def test_a_step_that_timed_out_after_an_abort_names_it(self) -> None:
        """density-5 REPRO cv-openlink-exit: the step error said only that the process exited (or timed out), and autopsy said ok"""
        pid, words = self.abort()
        result = self.run_flow()
        want = f'still not visible after 2.0 s (the app (pid {pid}) exited; its log says it aborted: "{words}")'
        self.assertIn(want, result["message"])
        self.assertIn(want, result["failure"]["error"])
        self.assertIn(want, result["report_file"]["steps"][-1]["error"])

    def test_a_step_that_names_the_abort_already_is_not_told_twice(self) -> None:
        pid, words = self.abort()
        self.wait_error = F.StepFailed(
            f'Hello is not running: its log says it aborted: "{words}" (run record r)'
        )
        self.assertEqual(self.run_flow()["failure"]["error"].count(words), 1)

    def test_a_step_after_a_plain_exit_names_the_exit(self) -> None:
        pid = dead_pid()
        (self.frames / "client-pid.txt").write_text(str(pid))
        self.session["app_exit"] = {
            "pid": pid,
            "verified": True,
            "exit_signal": "SIGSEGV",
        }
        self.assertIn(
            f"still not visible after 2.0 s (the app (pid {pid}) exited while the session stayed up (SIGSEGV))",
            self.run_flow()["failure"]["error"],
        )

    def test_a_step_while_the_app_runs_is_unchanged(self) -> None:
        self.assertEqual(
            self.run_flow(app_pid=os.getpid())["failure"]["error"],
            "extendedWaitUntil visible id home still not visible after 2.0 s",
        )

    def test_the_app_hung_on_its_splash(self) -> None:
        self.on_launch.append(("frostline-js-console.log", "[js] SplashScreen shown\n"))
        F.counter_set(self.session, "text", 4)
        (self.frames / "frostline-text-cmd-3.taken").write_text("tree\n")
        (self.frames / "frostline-text-result-3.json").write_text('{"status": "ok"}')
        launch = self.run_flow(app_pid=os.getpid())["launch"]
        self.assertEqual(launch["app"], {"alive": True, "pid": os.getpid()})
        self.assertEqual(launch["observer"], {"last_command": 3, "state": "answered"})
        self.assertEqual(launch["logs"]["js"][-1], "[js] SplashScreen shown")
        self.assertLess(launch["since_launch_s"], 180)

    def test_the_observer_never_picked_up_a_read(self) -> None:
        F.counter_set(self.session, "text", 8)
        (self.frames / "frostline-text-cmd-7.txt").write_text("tree\n")
        self.wait_error = F.StepFailed(
            "no observer result for text command 7 (tree): the in-app observer did not pick it up in 10s (it is not running)"
        )
        launch = self.run_flow(app_pid=os.getpid())["launch"]
        self.assertEqual(launch["observer"]["state"], "no-pickup")
        self.assertEqual(launch["observer"]["last_command"], 7)
        self.assertIn("not running", launch["observer"]["why"])

    def test_the_tails_are_bounded(self) -> None:
        self.log(
            "stderr.log", "x" * (2 << 20) + "\n"
        )  # 2 MiB before the launch: none of it is this launch's
        line = "frostline-text-cmd n=1 verb=tree status=ok " + "y" * 300 + "\n"
        self.on_launch = [("stderr.log", line * 2000)]  # 690 KiB since the launch
        launch = self.run_flow(app_pid=os.getpid())["launch"]
        native = launch["logs"]["native"]
        self.assertLessEqual(len(native), 200)
        self.assertLessEqual(sum(len(x) + 1 for x in native), 64 << 10)
        self.assertEqual(
            set(native), {line.rstrip("\n")}
        )  # whole lines only: the cut one is dropped
        self.assertNotIn("x" * 100, json.dumps(launch))

    def test_short_lines_stop_at_200(self) -> None:
        self.on_launch = [("stderr.log", "".join(f"line {i}\n" for i in range(5000)))]
        native = self.run_flow(app_pid=os.getpid())["launch"]["logs"]["native"]
        self.assertEqual(native, [f"line {i}" for i in range(4800, 5000)])

    def test_secret_shapes_are_scrubbed(self) -> None:
        self.on_launch = [("stderr.log", "login password=hunter2-planted-881 ok\n")]
        result = self.run_flow(app_pid=os.getpid())
        self.assertTrue(
            result["launch"]["logs"]["native"][0].startswith("login password=")
        )
        self.assertNotIn("hunter2-planted-881", json.dumps(result))

    def test_a_launch_secret_is_never_in_the_report(self) -> None:
        planted = "pl4nted-S3cret-value-0042"
        self.session["secrets"] = {
            "env": ["API_TOKEN"],
            "args": [],
            "file": "/nonexistent",
        }
        self.on_launch.append(("stderr.log", f"config token={planted} loaded\n"))
        self.on_launch.append(("frostline-js-console.log", f"[js] key {planted}\n"))
        self.on_launch.append(("stdout.log", f"API_TOKEN is {planted}\n"))
        result = self.run_flow(app_pid=os.getpid())
        self.assertIn("--secret-env", result["launch"]["logs_withheld"])
        self.assertNotIn("logs", result["launch"])
        self.assertNotIn(planted, json.dumps(result))
        self.assertNotIn(planted, (self.out / "report.json").read_text())

    def test_a_flow_env_secret_is_redacted_from_the_logs(self) -> None:
        planted = "flow-env-S3cret-7731"
        self.on_launch.append(("stderr.log", f"typed {planted} into the field\n"))
        result = self.run_flow(env=("PASSWORD=" + planted,), app_pid=os.getpid())
        self.assertTrue(any("typed" in x for x in result["launch"]["logs"]["native"]))
        self.assertNotIn(planted, json.dumps(result))
        self.assertNotIn(planted, (self.out / "report.json").read_text())

    def test_a_guest_link_is_not_followed(self) -> None:
        outside = self.d / "outside.txt"
        outside.write_text("OUTSIDE-the-frames-folder\n")
        self.on_launch = [("stderr.log", "launched\n")]
        os.symlink(outside, self.frames / "frostline-js-console.log")
        launch = self.run_flow(app_pid=os.getpid())["launch"]
        self.assertNotIn("OUTSIDE", json.dumps(launch))
        self.assertTrue(launch["logs"]["js"][0].startswith("(not read: "))

    def test_a_guest_fifo_reads_as_empty_without_blocking(self) -> None:
        os.mkfifo(
            self.app_run / "stdout.log"
        )  # no writer: a blocking open would wait for ever

        def hung(_signum: int, _frame: object) -> None:
            raise TimeoutError("reading a FIFO blocked: O_NONBLOCK is gone")

        old = signal.signal(signal.SIGALRM, hung)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        signal.alarm(10)
        try:
            launch = self.run_flow(app_pid=os.getpid())["launch"]
        finally:
            signal.alarm(0)
        self.assertEqual(launch["logs"]["stdout"], [])

    def test_a_relaunch_with_a_new_frames_folder_keeps_every_new_line(self) -> None:
        """REV-2514 #1: a native relaunch moves frames/ aside and starts a new one at the same path; the new JS console grows
        past the old one's size before the failure, so a size-only mark skipped its first lines"""
        self.log(
            "frostline-js-console.log",
            "".join(f"[js] gen1 line {i:02d} ........\n" for i in range(10)),
        )
        new = [f"[js] gen2 line {i:02d} ++++++++" for i in range(12)]

        def relaunch(s: object, st: dict, out_dir: object, state: dict) -> dict:
            if st["cmd"] == "launchApp":
                os.rename(self.frames, self.frames.with_name("frames.g1"))
                self.frames.mkdir()
                self.log("frostline-js-console.log", "".join(x + "\n" for x in new))
                return {"relaunched": "native"}
            raise self.wait_error

        with mock.patch.object(self, "fake_step", side_effect=relaunch):
            launch = self.run_flow(app_pid=os.getpid())["launch"]
        self.assertEqual(launch["logs"]["js"], new)

    def test_a_shorter_file_is_read_from_its_start(self) -> None:
        self.log("stderr.log", "old generation line\n" * 50)
        self.on_launch = []

        def truncate(s: object, st: dict, out_dir: object, state: dict) -> dict:
            if st["cmd"] == "launchApp":
                os.truncate(
                    self.app_run / "stderr.log", 0
                )  # same file, cut: what is in it now is new
                self.log("stderr.log", "new 1\nnew 2\n")
                return {"relaunched": "native"}
            raise self.wait_error

        with mock.patch.object(self, "fake_step", side_effect=truncate):
            launch = self.run_flow(app_pid=os.getpid())["launch"]
        self.assertEqual(launch["logs"]["native"], ["new 1", "new 2"])

    def test_a_session_without_one_folder_keeps_the_other_mark(self) -> None:
        frames = self.session.pop("frames")

        def launch_step(s: object, st: dict, out_dir: object, state: dict) -> dict:
            if st["cmd"] == "launchApp":
                self.session["frames"] = frames
                self.log("stderr.log", "this launch\n")
                return {"relaunched": "native"}
            raise self.wait_error

        with mock.patch.object(self, "fake_step", side_effect=launch_step):
            launch = self.run_flow(app_pid=os.getpid())["launch"]
        self.assertEqual(launch["logs"]["native"], ["this launch"])

    def test_one_long_line_keeps_its_end(self) -> None:
        self.on_launch = [
            ("stderr.log", "z" * (200 << 10) + "END")
        ]  # no newline: one cut line
        native = self.run_flow(app_pid=os.getpid())["launch"]["logs"]["native"]
        self.assertEqual(native, ["…" + "z" * 4093 + "END"])

    def test_a_cut_line_never_shows_part_of_a_flow_secret(self) -> None:
        planted = "flow-cut-S3cret-0123456789"  # the 4 KiB cut falls in its middle
        tail = planted[len(planted) // 2 :]
        line = "z" * (200 << 10) + planted + "q" * (4096 - len(tail))
        self.on_launch = [("stderr.log", line)]
        result = self.run_flow(env=("TOKEN=" + planted,), app_pid=os.getpid())
        self.assertTrue(result["launch"]["logs"]["native"][0].endswith("q" * 100))
        self.assertNotIn(tail, json.dumps(result))

    def test_c1_and_bidi_controls_are_escaped(self) -> None:
        self.on_launch = [
            (
                "stderr.log",
                "csi \u009b2J rlo \u202eevil isolate \u2066x\u2069 nel\u0085same line\n",
            )
        ]
        result = self.run_flow(app_pid=os.getpid())
        self.assertEqual(
            result["launch"]["logs"]["native"],
            [
                "csi \\u009b2J rlo \\u202eevil isolate \\u2066x\\u2069 nel\\u0085same line"
            ],
        )
        raw = json.dumps(result, ensure_ascii=False)
        for c in ("\u009b", "\u202e", "\u2066", "\u0085"):
            self.assertNotIn(c, raw)

    def test_a_failed_launch_keeps_its_own_next(self) -> None:
        """REV-2514 #2: the launch block is not on-screen evidence, so the step's own next stands (base behaviour)"""

        def fail_launch(s: object, st: dict, out_dir: object, state: dict) -> dict:
            raise F.Fail(
                "launch-failed",
                "the app did not start",
                next=F.ERR.Step("doctor", hint="SPECIFIC NEXT"),
            )

        with (
            mock.patch.object(self, "fake_step", side_effect=fail_launch),
            mock.patch.object(F, "live_session", side_effect=F.Fail("no-session", "x")),
        ):
            result = self.run_flow(app_pid=None)
        self.assertEqual(
            (result["next"], result["hint"]), ("frostline doctor", "SPECIFIC NEXT")
        )
        self.assertIn("launch", result)

    def test_a_passing_flow_report_is_unchanged(self) -> None:
        with mock.patch.object(self, "fake_step", return_value={}):
            result = self.run_flow(app_pid=os.getpid())
        self.assertEqual(set(result["report_file"]), PASSING_REPORT_KEYS)
        self.assertNotIn("launch", result)

    def evidence(
        self, ago: float, cmd: str = "tapOn", ms: int = 0, alive: bool = True
    ) -> dict[str, Any] | None:
        """the evidence for a CMD row that ran MS and failed AGO s after the launch began"""
        mark = {"t": time.monotonic() - ago, "sizes": {}}
        with mock.patch.object(
            F, "app_pid", return_value=os.getpid() if alive else None
        ):
            return F.flow_launch_evidence(
                self.session, mark, {"cmd": cmd, "ms": ms}, []
            )

    def test_the_window_runs_180_s_from_the_launch_to_the_step_start(self) -> None:
        self.assertIsNone(self.evidence(300))  # alive, observer answering, long after
        self.assertIsNotNone(self.evidence(179))
        self.assertIsNotNone(self.evidence(300, cmd="launchApp"))
        self.assertIsNotNone(
            self.evidence(300, ms=200_000)
        )  # a 200 s wait begun at 100 s
        self.assertIsNone(self.evidence(300, ms=100_000))  # begun at 200 s

    def test_a_dead_app_or_an_idle_observer_keeps_it_any_time(self) -> None:
        self.assertIsNotNone(self.evidence(300, alive=False))
        F.counter_set(self.session, "text", 3)
        (self.frames / "frostline-text-cmd-2.txt").write_text("tree\n")
        late = self.evidence(300)
        assert late is not None
        self.assertEqual(late["observer"]["state"], "no-pickup")


if __name__ == "__main__":
    unittest.main()
