"""A start that ends without a first picture leaves the app's first-touch record alone.

The supervisor makes the tracer's STOP at the first picture. When none came, only a `down` told the tracer to quit: without one it
polled on to its deadline (240 s) and wrote the failed start's pages over the app's record, and the next starts read those ahead."""

import marshal
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import run_folder_tmp, scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-failed-trace-"))
import frostline_core as core  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_runs as runs  # noqa: E402
import frostline_shutdown as shutdown  # noqa: E402
import readahead  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

REFUSED = {"reason": "the box is full", "failure_kind": "slots"}


class ASupervisedStart(unittest.TestCase):
    """cmd_supervise itself, with a runner that is a few words in its log"""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "run").mkdir()
        self.stop = self.root / ".trace-1-ab.stop"
        self.abort = Path(f"{self.stop}.abort")
        self.session: dict[str, Any] = {
            "id": "s1",
            "run": str(self.root),
            "recipe_sha256": "0" * 64,
            "variant": "",
            "app_seconds": 600,
            "t_up": 1.0,
            "readahead_trace_stop": str(self.stop),
            "app": {
                "dir": "/app",
                "receipt_sha256": "1" * 64,
                "app_name": "A.app",
                "executable": "A",
            },
        }
        self.told_before_the_stop: bool | None = None
        self.told: list[dict[str, Any]] = []

    def stopped(self, *_: object) -> None:
        self.told_before_the_stop = self.abort.exists()

    def supervise(
        self,
        log: str = "prefix=/p build_sha=1\n",
        runner: int | None = 0,
        **patches: Any,  # noqa: ANN401 - what core's functions answer
    ) -> object:
        proc = mock.Mock(pid=42)
        proc.poll.return_value = runner

        def spawn(*_: object, **__: object) -> mock.Mock:
            (self.root / "run-sh.log").write_text(log)
            return proc

        def merge(
            _sid: str, s: dict[str, Any], fields: dict[str, Any], *_: object
        ) -> None:
            s.update(fields)
            self.told.append(fields)

        answers: dict[str, Any] = {
            "STATE": self.root / "agent",
            "DEVICE": None,
            "SUPERVISED": [None, None],
            "read_session": lambda: self.session,
            "supervisor_merge": merge,
            "LaunchBoost": mock.Mock(),
            "timeline": lambda _run: {},
            "launch_controller_done": lambda _s: None,
            "launcher_last_line": lambda _run: "",
            "counter_path": lambda _s, name: self.root / name,
            "reap_leftovers": lambda *_: ([], []),
            "stop_run": self.stopped,
            "_frame_logs_start": mock.Mock(),
            "_claim_bound_check": mock.Mock(),
            **patches,
        }
        with (
            mock.patch.multiple(core, **answers),
            mock.patch.object(core.SS, "hold"),
            mock.patch.object(core.SS, "drain"),
            mock.patch.object(core.SS, "boot_write"),
            mock.patch.object(core.subprocess, "Popen", side_effect=spawn),
            mock.patch("atexit.register"),
        ):
            return core.cmd_supervise("s1")

    def test_a_runner_that_ended_before_a_picture(self) -> None:
        self.assertEqual(self.supervise(), 8)
        self.assertEqual(self.session["state"], "failed")
        self.assertTrue(
            self.told_before_the_stop
        )  # the stop can take longer than the tracer has left
        self.assertFalse(self.stop.exists())

    def test_a_launch_the_box_refused(self) -> None:
        import frostline_launch as FLA

        with mock.patch.object(FLA, "launch_refused", return_value=REFUSED):
            self.assertEqual(self.supervise(runner=None), 8)
        self.assertEqual(self.session["reason"], REFUSED["reason"])
        self.assertTrue(self.told_before_the_stop)

    def test_a_runner_that_ended_before_it_named_its_folder(self) -> None:
        def wait(*_: object) -> bool:
            self.stopped()
            return False

        with mock.patch.object(shutdown, "wait_for_launch_stop", side_effect=wait):
            self.assertEqual(self.supervise(log="no such file\n"), 8)
        self.assertEqual(self.session["failure_kind"], "launch-prefix-exit")
        self.assertTrue(self.told_before_the_stop)

    def test_a_port_that_expo_holds_is_said_with_the_way_on(self) -> None:
        held = (
            "prefix=/p\nUDP/5353 still held by this user:\n"
            'UNCONN 0 0 0.0.0.0:5353 0.0.0.0:* users:(("node",pid=4242,fd=59))\n'
        )
        with mock.patch.object(shutdown, "wait_for_launch_stop", return_value=False):
            self.assertEqual(self.supervise(log=held, runner=6), 8)
        self.assertEqual(
            self.session["reason"],
            "UDP/5353 still held by this user: node (pid 4242) has Bonjour's port, and a device without a name needs it for itself",
        )
        self.assertIsNone(self.session.get("failure_next"))
        self.assertIn("with --device NAME", self.session["failure_hint"])
        self.assertIn("without Bonjour", self.session["failure_hint"])

    def test_an_app_that_ended_before_a_picture_while_its_device_stays_up(self) -> None:
        tail = mock.Mock(return_value=0)
        self.supervise(
            runner=None,
            launch_controller_done=lambda _s: "the app ended",
            _keep_launch_helper_logs=mock.Mock(),
            boot_breakdown=lambda *_: {},
            early_exit_loader_line=lambda _s: (None, None),
            _session_bound_end=lambda *_: 1.0,
            readahead_dir=lambda: None,
            supervise_tail=tail,
        )
        tail.assert_called_once()
        self.assertEqual((self.session["state"], self.session["ui"]), ("ready", False))
        self.assertTrue(self.abort.exists())

    def failed_up(self) -> core.Fail:
        """what `up` answers of the session as the supervisor left it"""
        host = mock.Mock(DEVICE=None, HUMAN=False, ERR=ERR, Fail=core.Fail)
        host.RUNS, host.read_session.return_value = self.root.parent, self.session
        carry: dict[str, Any] = dict.fromkeys(("cache_warning", "recipe_app"))
        carry |= dict.fromkeys(("lifetime", "given", "replayed"), {})
        carry |= dict.fromkeys(("budget", "app_seconds", "free_gb", "t_start"), 100)
        carry |= {"session": "s1", "run": str(self.root)}
        with self.assertRaises(core.Fail) as failed:
            up_effects.finish_launch(
                Namespace(no_wait=False), host, carry, running=True, transient={}
            )
        return failed.exception

    def test_a_start_that_the_kits_own_check_refused(self) -> None:
        """Of its line in the log to what `up` answers: the record has the line, what to do, and that the server that answers a look is
        still to come; the answer blames the kit and not the loader."""
        app_run = Path(scratch_dir(self.addCleanup, dir=run_folder_tmp()))
        (app_run / "stderr.log").write_text(ERR.KIT_ROW + "iOS build T1: a row\n")
        self.session |= {"app_run": str(app_run), "ui_timeout": 60}
        mine, cores = (
            socket.socketpair()
        )  # open to its end: a start asks whether its core is still there (channel_lost)
        self.addCleanup(mine.close)
        self.addCleanup(cores.close)
        with mock.patch.object(core.G, "channel_fd", return_value=mine.fileno()):
            self.supervise(
                runner=None,
                timeline=lambda _run: {"marker:kit-row": 5.0},
                INSTALLED=True,
                boot_breakdown=lambda *_: {},
                _session_bound_end=lambda *_: 1.0,
                readahead_dir=lambda: None,
                supervise_tail=mock.Mock(return_value=0),
            )
        said = (
            "no first UI: this kit has a wrong entry for this iOS, so it stopped before it drew"
            " anything: iOS build T1: a row"
        )
        self.assertEqual(self.session["reason_ui"], said)
        self.assertIs(self.session.get("control_due"), True)
        answer = self.failed_up()
        self.assertTrue(answer.message.startswith(said), answer.message)
        self.assertEqual(answer.extra["why"], "kit")
        self.assertNotIn("loader", answer.extra)
        self.assertEqual(answer.extra["next"], "frostline down")
        self.assertEqual(answer.extra["hint"], self.session["loader_next"])

    def pictured(self, refused: str | None, app_pid: str = "42") -> mock.Mock:
        """a start whose app APP_PID drew its first picture; REFUSED: the process the device wrote down as refused its touches"""
        prefix = Path(scratch_dir(self.addCleanup, dir=run_folder_tmp()))
        (prefix / "frames").mkdir()
        (prefix / "frames" / "client-pid.txt").write_text(f"{app_pid}\n")
        if refused:
            (prefix / "frames" / "touch-refused.txt").write_text(refused)
        ready = mock.Mock(return_value=0)
        self.supervise(
            log=f"prefix={prefix} build_sha=1\n",
            runner=None,
            timeline=lambda _run: {"first-ui-frame": 2.0},
            _supervise_app_ready=ready,
            boot_breakdown=lambda *_: {},
            _session_bound_end=lambda *_: 1.0,
            supervise_tail=mock.Mock(return_value=0),
        )
        return ready

    def test_an_app_that_shows_its_picture_and_hears_no_touch_is_a_failed_start(
        self,
    ) -> None:
        self.pictured("42\n").assert_not_called()
        self.assertEqual((self.session["state"], self.session["ui"]), ("ready", False))
        # `wait --for first-ui` ends at the time of the first picture: it comes with the failed start, never before it
        self.assertNotIn("first-ui", [fields.get("state") for fields in self.told])
        self.assertEqual([f["state"] for f in self.told if "first_ui" in f], ["ready"])
        self.assertTrue(self.stop.exists())  # its first picture came all the same
        answer = self.failed_up()
        self.assertEqual(
            (answer.kind, answer.extra["why"]), ("launch-failed", "no-touch")
        )
        self.assertIn("(pid 42) shows its picture and hears no touch", answer.message)
        self.assertEqual(answer.extra["next"], "frostline relaunch")
        self.assertEqual(answer.extra["state"], "no-ui")

    def test_a_refusal_of_another_process_is_not_the_apps(self) -> None:
        for refused in (None, "41\n", "no number"):
            with self.subTest(refused):
                self.pictured(refused).assert_called_once()
                self.assertEqual(self.session["state"], "first-ui")

    def test_a_first_refusal_that_the_second_answer_takes_away_is_no_failed_start(
        self,
    ) -> None:
        """iOS asks twice: the note of the first no may still stand when the picture comes, and goes with the second question's yes."""
        looks: list[Path] = []
        read = runs.read_guest_file

        def looked(path: Path, limit: int, **how: object) -> bytes:
            if path.name == "touch-refused.txt":
                looks.append(path)
                if len(looks) == 3:
                    path.unlink()
            return read(path, limit, **how)

        with mock.patch.object(runs, "read_guest_file", looked):
            self.pictured("42\n").assert_called_once()
        self.assertEqual(self.session["state"], "first-ui")
        self.assertEqual(len(looks), 3)

    def test_a_picture_ends_the_recording_with_its_record(self) -> None:
        ready = mock.Mock(return_value=0)
        self.supervise(
            runner=None,
            timeline=lambda _run: {"first-ui-frame": 2.0},
            _supervise_app_ready=ready,
        )
        ready.assert_called_once()
        self.assertTrue(self.stop.exists())
        self.assertFalse(self.abort.exists())

    def test_a_start_that_records_nothing_makes_no_file(self) -> None:
        del self.session["readahead_trace_stop"]
        self.assertEqual(self.supervise(), 8)
        self.assertEqual(list(self.root.glob(".trace*")), [])

    def test_a_link_in_the_markers_place_is_not_followed(self) -> None:
        self.abort.symlink_to(self.root / "elsewhere")
        self.assertEqual(self.supervise(), 8)
        self.assertFalse((self.root / "elsewhere").exists())


class TheTracersOwnDeadline(unittest.TestCase):
    """nobody told the tracer anything: a start that hangs without a picture outlives the tracer (300 s against 240)"""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.root / "a.order.marshal"
        # the tracer follows only this child and what it starts, never what else runs on the machine
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.enterContext(
            mock.patch.dict(
                os.environ, {"FROSTLINE_READAHEAD_TRACE_PID": str(child.pid)}
            )
        )

    def trace(self, picture: bool = False) -> dict[str, Any]:
        stop = self.root / ".trace-1-ab.stop"
        if picture:
            stop.touch()
        with (
            mock.patch.object(readahead, "TRACE_DEADLINE", 0.2),
            mock.patch.object(readahead, "TAIL", 0.0),
        ):
            return readahead.trace(str(self.out), str(stop), [])

    def good(self) -> bytes:
        self.out.write_bytes(
            marshal.dumps(
                {
                    "version": 2,
                    "recorded": 1.0,
                    "stats": {},
                    "order": [],
                    "dirs": [],
                }
            )
        )
        return self.out.read_bytes()

    def test_the_record_that_is_there_stays(self) -> None:
        good = self.good()
        self.assertIn("no first UI", self.trace()["aborted"])
        self.assertEqual(self.out.read_bytes(), good)

    def test_an_app_without_a_record_gets_what_there_is(self) -> None:
        self.trace()
        self.assertGreater(marshal.loads(self.out.read_bytes())["recorded"], 1.0)

    def test_a_start_with_a_picture_replaces_it(self) -> None:
        good = self.good()
        self.assertNotIn("aborted", self.trace(picture=True))
        self.assertNotEqual(self.out.read_bytes(), good)


if __name__ == "__main__":
    unittest.main()
