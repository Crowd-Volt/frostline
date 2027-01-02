"""tooling lane round 6: lab 4's two CLI bugs (screenshot argument order, up --app NAME) and lab 3 v141's server death.
Run: python3 -m unittest canon/stack/tools/tests/test_wishlist_r6.py"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
import frostline_runs as R  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402
from frostline_commands import status as STATUS_STEP  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class UpApp(unittest.TestCase):
    def test_a_bare_word_after_app_is_a_name(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(
                {k: v for k, v in os.environ.items() if not k.startswith("FROSTLINE_")},
                FROSTLINE_HOME=str(HERE.parent.parent),
                FROSTLINE_STATE=d,
                FROSTLINE_OUTPUT="json",
                FROSTLINE_CORE_STEP="1",
            )  # as the core starts its own step
            out = []
            for spec in (
                {"words": ["--app=nosuchapp"]},
                {"words": ["--", "nosuchapp"]},
            ):  # the launch of `up`, as the core hands it to the runtime
                request = {"v": 1, "method": "boot.launch", "spec": spec}
                p = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(HERE / "frostline.py"),
                        "_runtime",
                        "up",
                    ],
                    input=json.dumps(request).encode(),
                    env=env,
                    capture_output=True,
                    timeout=120,
                    cwd="/",
                )
                o = json.loads(p.stdout.decode().strip().splitlines()[-1])
                o.pop("ms", None)
                out.append((p.returncode, o))
            self.assertEqual(out[0], out[1])
            self.assertEqual(out[0][1]["error"], "not-found")
            self.assertNotIn("permission", out[0][1]["message"])


class ServerDeath(unittest.TestCase):
    DEATH = {
        "pid": 4242,
        "exit_status": -9,
        "exit_signal": "SIGKILL",
        "t_run_s": 6.31,
        "generation": 1,
        "kept": False,
        "app_pid": 4300,
        "teardown": False,
        "log": "/x/server.log",
        "log_tail": ["a", "b", "c", "d"],
        "dserver_log_tail": ["w", "x", "y", "z"],
    }

    def run_with(self, death):
        d = scratch_dir()
        app_run = Path(d, "app")
        app_run.mkdir()
        (app_run / "result.json").write_text(
            json.dumps(
                dict({"time_scale": 1}, **({"server_death": death} if death else {}))
            )
        )
        s = {"state": "ready", "app_run": str(app_run), "t_up": 1.0}
        return R.show(
            d, s, "last", None, "lab", "frostline", alive=True, now=10.0
        ), app_run

    def test_a_server_that_wrote_its_stack_is_shown_with_it(self) -> None:
        """DARLINGSERVER_FATAL_BACKTRACE=1: an allocation that failed once in hundreds of flows says where"""
        fatal = "darlingserver: d187-fatal-signal sig=6 code=-6 addr=0x1 sender_pid=7"
        log = ["a", "b", "what():  std::bad_alloc", fatal]
        stack = [f"/kit/darlingserver(+0x{i:x}) [0x{i:x}]" for i in range(48)]
        for tail, want in ((log, log[1:]), (log + stack, log[1:] + stack)):
            with self.subTest(lines=len(tail)):
                out, _ = self.run_with(dict(self.DEATH, log_tail=tail))
                self.assertEqual(out["server_died"]["log_tail"], want)

    def test_run_show_leads_with_a_dead_server(self):
        out, app_run = self.run_with(self.DEATH)
        self.assertEqual(list(out)[:2], ["ok", "server_died"])
        sd = out["server_died"]
        self.assertEqual(
            sd["what"], "darlingserver died (SIGKILL) 6.3 s into generation 1"
        )
        self.assertEqual(
            (sd["log_tail"], sd["dserver_log_tail"]), (["b", "c", "d"], ["x", "y", "z"])
        )
        self.assertIn("frostline-server-died", out["next"].said()["next"])
        self.assertEqual(
            R.server_death_line({"exit_status": 3, "exit_signal": None}),
            "darlingserver died (exit status 3)",
        )

    def test_a_server_that_lived_or_went_down_with_the_session_is_not_news(self):
        for death in (None, dict(self.DEATH, teardown=True), "garbage"):
            out, app_run = self.run_with(death)
            self.assertNotIn("server_died", out)
            self.assertIsNone(R.server_death(app_run))
        self.assertIsNone(R.server_death(None))
        self.assertIsNone(R.server_death("/nonexistent/run"))


class AppGone(unittest.TestCase):
    """DOGFOOD-3 F4: status, run show and doctor ask one function"""

    def session(self, pid, state="ready", death=None):
        d = str(
            Path(scratch_dir(), "run")
        )  # a folder of its own: doctor also reads the run's neighbours
        app_run, frames = Path(d, "app"), Path(d, "frames")
        app_run.mkdir(parents=True)
        frames.mkdir()
        (app_run / "result.json").write_text(
            json.dumps({"server_death": death} if death else {})
        )
        if pid:
            (frames / "client-pid.txt").write_text("%d\n" % pid)
        session = {
            "id": "x",
            "state": state,
            "run": d,
            "app_run": str(app_run),
            "frames": str(frames),
            "t_up": 1.0,
            "ready_at": 2.0,
            "bound_end": 900.0,
            "runsh_pid": os.getppid(),
        }
        if pid in getattr(self, "observed_dead_apps", ()):
            session["app_exit"] = {
                "pid": pid,
                "verified": True,
                "observed_at": "2026-11-22T00:00:00Z",
            }
        return d, session

    def dead_pid(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.observed_dead_apps = getattr(self, "observed_dead_apps", set()) | {p.pid}
        return p.pid

    def test_unknown_missing_process_is_not_an_app_exit(self) -> None:
        pid = self.dead_pid()
        self.observed_dead_apps.remove(pid)
        _, session = self.session(pid)
        self.assertIsNone(R.dead_app_pid(session))

    def test_relaunch_only_reports_a_process_in_the_session(self) -> None:
        import frostline_core as F

        _, session = self.session(os.getppid())
        session["runsh_pid"] = os.getpid()
        self.assertIsNone(F._new_app(session, old=None, timeout=0.1))
        _, session = self.session(os.getpid())
        self.assertEqual(F._new_app(session, old=None, timeout=0.1), os.getpid())

    def test_one_answer(self):
        _, s = self.session(os.getpid())
        self.assertIsNone(R.app_gone(s, True))  # the app runs
        pid = self.dead_pid()
        _, s = self.session(pid)
        g = R.app_gone(s, True)
        self.assertEqual((g["why"], g["pid"]), ("app-exited", pid))
        self.assertIn("frostline relaunch", g["next"].said()["or"])
        self.assertIsNone(
            R.app_gone(dict(s, state="relaunching"), True)
        )  # between two generations: not gone
        self.assertIsNone(
            R.app_gone(dict(s, state="ended"), True)
        )  # went down with its session
        self.assertIsNone(R.app_gone(s, False))  # no supervisor: orphaned says it
        self.assertIsNone(
            R.app_gone(self.session(0)[1], True)
        )  # never had an app process
        self.assertEqual(
            R.app_gone(self.session(os.getpid(), death=ServerDeath.DEATH)[1], True)[
                "why"
            ],
            "server-died",
        )
        self.assertIsNone(R.app_gone(None))

    def test_dead_app_reports_the_matching_waitpid_receipt_and_scrubbed_tail(self):
        pid = self.dead_pid()
        d, s = self.session(pid)
        stderr = Path(s["app_run"]) / "stderr.log"
        stderr.write_text(
            f"last line secret-value\nlinux-display real-child pid={pid} waited={pid} status=9\n"
            "linux-display real-child pid=9999 waited=9999 status=b\n"
        )
        scrub = lambda b: b.replace(b"secret-value", b"[redacted]")
        out = R.show(d, s, "last", None, "lab", "frostline", alive=True, scrub=scrub)
        self.assertEqual(out["app_exit"]["exit_signal"], "SIGKILL")
        self.assertIn("SIGKILL", out["end"]["cause"])
        self.assertTrue(out["app_exit"]["observed_at"])
        self.assertIn("last line [redacted]", out["app_exit"]["log_tail"])

        import frostline_core as F

        with mock.patch.object(F, "app_exit_scrubber", return_value=scrub):
            with self.assertRaises(F.Fail) as refused:
                F.send_plan(s, [])
            self.assertIn("SIGKILL", refused.exception.message)

    def test_the_render_watchdog_names_itself(self) -> None:
        """dj-field B14: a provider image killed by its own watchdog (SIGKILL its launcher did not send) is named, with the
        budget and host stall display.c logged; the step failure (ERR.app_gone) and look (_raise_if_app_exited) say it."""
        import frostline_core as F
        import frostline_errors as ERR

        pid = self.dead_pid()
        d, s = self.session(pid)
        stderr = Path(s["app_run"]) / "stderr.log"
        stderr.write_text(
            "linux-display render-watchdog budget=100s base=25s stall=75%\n"
            "linux-display bootstrap-stage image pid=4242 waited=4242 status=9 killed=0\n"
            f"linux-display real-child pid={pid} waited={pid} status=9\n"
        )
        # SEC-2571 N2: the kill itself is the runner's host record (stage_reap); the stderr lines give its budget and stall
        record = {
            "pid": 4242,
            "waited": 4242,
            "status": "9",
            "killed": 0,
            "apps": [pid],
            "stages": [4242],
        }
        with mock.patch.object(R, "stage_reap", return_value=record):
            g = R.app_gone(s, True)
            self.assertEqual(
                (g["why"], g["killed_by"]), ("app-exited", "render-watchdog")
            )
            self.assertIn("Frostline's render watchdog killed", g["what"])
            self.assertIn("100 s budget (host stall 75%", g["what"])
            self.assertEqual(g["next"].said()["next"], "frostline device list")
            msg, extra = ERR.app_gone(s)
            self.assertIn("render watchdog", msg)
            self.assertEqual(extra["killed_by"], "render-watchdog")
            with mock.patch.object(F, "app_exit_scrubber", return_value=lambda b: b):
                with self.assertRaises(F.Fail) as refused:
                    F._raise_if_app_exited(s)
            self.assertIn("render watchdog", refused.exception.message)
        self.assertNotIn(
            "killed_by", R.app_gone(s, True)
        )  # the same lines with no host record: the app's word only

    def test_the_device_line_with_trailing_fields_is_named(self) -> None:
        """lab 3 device A/B (2026-11-23, 4.37.16 + this PR): the real stage-exit line ends in mono_us=...; the anchored
        pattern missed it, so look and the take never named the kill"""
        raw = (
            b"linux-display render-watchdog budget=31s base=25s stall=19%\n"
            b"linux-display render-watchdog budget=37s base=25s stall=31%\n"
            b"linux-display bootstrap-stage image pid=3295843 waited=3295843 status=9 killed=0 mono_us=1462781531299\n"
        )
        self.assertEqual(
            R.watchdog_kill(raw), {"budget_s": 37, "stall_pct": 31, "pid": 3295843}
        )
        self.assertIsNone(
            R.watchdog_kill(raw.replace(b"killed=0 mono_us", b"killed=1 mono_us"))
        )

    def test_a_stage_kill_we_sent_or_a_calm_budget(self) -> None:
        def record(stage: int, status: str, killed: int) -> dict:
            return {
                "pid": stage,
                "waited": stage,
                "status": status,
                "killed": killed,
                "stages": [stage],
            }

        pid = self.dead_pid()
        _, s = self.session(pid)
        stderr = Path(s["app_run"]) / "stderr.log"
        stderr.write_text(
            "linux-display bootstrap-stage image pid=4242 waited=4242 status=9 killed=1\n"
        )  # the launcher's own kill
        with mock.patch.object(R, "stage_reap", return_value=record(4242, "9", 1)):
            g = R.app_gone(s, True)
        self.assertNotIn("killed_by", g)
        self.assertNotIn("watchdog", g["what"])
        _, s = self.session(self.dead_pid())
        Path(s["app_run"], "stderr.log").write_text(
            "linux-display bootstrap-stage image pid=7 waited=7 status=9 killed=0\n"
        )
        with mock.patch.object(R, "stage_reap", return_value=record(7, "9", 0)):
            g = R.app_gone(s, True)
        self.assertIn(
            "25 s budget. The host", g["what"]
        )  # no budget line: the calm default
        _, s = self.session(self.dead_pid())
        Path(s["app_run"], "stderr.log").write_text(
            ""
        )  # the host record alone names the kill
        with mock.patch.object(R, "stage_reap", return_value=record(7, "9", 0)):
            self.assertIn("25 s budget. The host", R.app_gone(s, True)["what"])
        with mock.patch.object(R, "stage_reap", return_value=record(7, "b00", 0)):
            self.assertNotIn(
                "killed_by", R.app_gone(s, True)
            )  # an exit status, not a signal
        with mock.patch.object(
            R, "stage_reap", return_value=dict(record(7, "9", 0), waited=8)
        ):
            self.assertNotIn("killed_by", R.app_gone(s, True))  # a failed waitpid
        with mock.patch.object(
            R, "stage_reap", return_value=dict(record(7, "9", 0), stages=[8])
        ):
            self.assertNotIn(
                "killed_by", R.app_gone(s, True)
            )  # SEC-2595 F3: a stage the runner never saw as the app's parent
        for killed in (
            False,
            0.0,
        ):  # SEC-2595 F6: a JSON bool or float is not the runner's 0
            with mock.patch.object(
                R, "stage_reap", return_value=dict(record(7, "9", 0), killed=killed)
            ):
                self.assertNotIn("killed_by", R.app_gone(s, True))

    def test_run_show_says_the_app_exited(self):
        d, s = self.session(self.dead_pid())
        out = R.show(d, s, "last", None, "lab", "frostline", alive=True, now=10.0)
        self.assertEqual(out["state"], "app-exited")
        self.assertEqual(
            (out["end"]["why"], out["end"]["session_up"]), ("app-exited", True)
        )
        self.assertIn("exited while the session stayed up", out["end"]["cause"])
        self.assertIn("frostline relaunch", out["next"].said()["or"])
        self.assertIsNone(out["times"]["remaining_s"])
        d, s = self.session(os.getpid())
        out = R.show(d, s, "last", None, "lab", "frostline", alive=True, now=10.0)
        self.assertEqual((out["state"], out["end"]), ("ready", None))
        d, s = self.session(os.getpid(), death=ServerDeath.DEATH)
        out = R.show(d, s, "last", None, "lab", "frostline", alive=True, now=10.0)
        self.assertEqual((out["state"], out["end"]["why"]), ("ended", "server-died"))

    def test_status_and_doctor_agree_with_run_show(self):
        import importlib

        os.environ["FROSTLINE_STATE"] = scratch_dir(self.addCleanup)
        F = importlib.import_module("frostline_core")
        for pid, death, want in (
            (self.dead_pid(), None, ("app-exited", "app-exited")),
            (os.getpid(), None, ("ready", None)),
            (os.getpid(), ServerDeath.DEATH, ("ended", "server-died")),
        ):
            d, s = self.session(pid, death=death)
            with mock_session(F, s):
                # the Go core builds the base answer from the session record; the step overrides what the runtime knows is gone
                st: dict[str, Any] = {
                    "state": s["state"],
                    "reason": None,
                    **STATUS_STEP.extras(F.CommandHost(vars(F))),
                }
                self.assertEqual((st["state"], st["reason"]), want, st)
                self.assertEqual(st["app_alive"], pid == os.getpid())
                show = R.show(d, s, "last", None, "lab", "frostline", alive=True)
                self.assertEqual(show["state"], st["state"])  # one source of truth
                if want[0] == "app-exited":
                    self.assertIn("frostline relaunch", st["next"].said()["or"])
                    self.assertEqual(st["app_gone"], show["end"]["cause"])
                if want[1] == "server-died":
                    self.assertEqual(
                        st["server_died"],
                        "darlingserver died (SIGKILL) 6.3 s into generation 1",
                    )
                    self.assertEqual(st["next"].said()["next"], "frostline run show")


class mock_session:
    """cmd_status on a hand-made session: the session file reader and the supervisor check are the only things replaced"""

    def __init__(self, F, s):
        self.F, self.s = F, s

    def __enter__(self):
        self.old = (self.F.read_session, self.F.supervisor_alive)
        self.F.read_session, self.F.supervisor_alive = (
            (lambda *a, **k: self.s),
            (lambda *a, **k: True),
        )

    def __exit__(self, *a):
        self.F.read_session, self.F.supervisor_alive = self.old


if __name__ == "__main__":
    unittest.main()
