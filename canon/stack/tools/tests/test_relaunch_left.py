"""A relaunch whose command is gone before it is done: stopped with its caller, or killed outright. The runner carries out the
request that it took all the same, so the new app comes up; the record, `status` and `device list` have to say so, whichever
moment it was. The command settles what it can on its way out, the device's supervisor the rest (lifecycle.relaunch_left).
Run: python3 -m unittest canon/stack/tools/tests/test_relaunch_left.py"""

import json
import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from _scratch import scratch_dir  # noqa: E402

os.environ.setdefault("FROSTLINE_HOME", str(HERE.parents[1]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-relaunch-left-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
import frostline_runs as FRU  # noqa: E402
import session_store_fake as SSF  # noqa: E402
import test_relaunch_interrupted as TRI  # noqa: E402

OLD, NEW = 4242, 5555  # the fixture's first app, and the one the runner starts
WAS = {"app_name": "Was.app", "bundle_id": "a.b", "dir": "/slot-was", "display": "Was"}
RECEIPT = {
    "app": "/builds/Now.app",
    "app_name": "Now.app",
    "bundle_id": "a.b",
    "executable": "Now",
    "embedded_js_bundle": None,
    "version": "2",
    "entries": [],
}
NO_BUILD = "F._relaunch_stage = lambda s, a, **k: None\n"
A_BUILD = """
F._relaunch_stage = lambda s, a, **k: json.loads((d / 'staged.json').read_text())
F._relaunch_after = lambda s, staged: (d / 'after').write_text('.') and time.sleep(60)
"""


class RelaunchLeft(TRI.RelaunchCase):
    def setUp(self) -> None:
        super().setUp()
        SSF.put(self.d, dict(self.record(), context="ctx-1"))

    def number(self, name: str, default: int) -> int:
        at = self.d / name
        return int(at.read_text()) if at.exists() else default

    def supervisor_asks(self) -> bool:
        """the step that the parked supervisor starts while the record says `relaunching`"""
        app, control = self.d / "app", self.d / "control"

        def control_dir(_run: Path) -> tuple[int, Path]:
            return os.open(control, os.O_RDONLY), control

        parts: dict[str, Any] = {
            "frames": lambda _s: app / "frames",
            "counter_path": lambda _s, name: self.d / ("counter-" + name),
            "control_dir": control_dir,
            "context_id": lambda _fr: None,
            "supervisor_alive": lambda _s: True,
            "app_pid": lambda _s: self.number("app-pid", OLD) or None,
            "_generation": lambda _fr: self.number("gen", 1),
        }
        with mock.patch.multiple(F, **parts):
            return F._relaunch_left({"id": "s1"})

    def killed(self, child: subprocess.Popen[str]) -> None:
        child.kill()
        child.communicate(timeout=10)
        self.assertEqual(self.record()["state"], "relaunching")

    def new_app(self) -> None:
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text(str(NEW))

    def says_the_new_app_runs(self) -> None:
        rec = self.record()
        self.assertEqual((rec["state"], rec["generation"]), ("ready", 2))
        self.assertIsNone(rec["relaunch_abandoned"])
        self.assertIsNone(rec["context"], "input would go to the app that is gone")
        [row] = rec["relaunches"]
        self.assertEqual(
            (row["from_pid"], row["pid"], row["t0"], row["cut_short"]),
            (OLD, NEW, rec["relaunch_t0"], True),
        )
        self.assertEqual(self.ends_written_for(OLD), [], "the list says app-exited")
        self.assertEqual(len(self.ends_written_for(NEW)), 1)

    def ends_written_for(self, pid: int) -> list[dict[str, Any]]:
        """what the supervisor writes when it finds out now that app PID has ended"""
        written: list[dict[str, Any]] = []
        with (
            mock.patch.object(F, "read_session_raw", side_effect=self.record),
            mock.patch.object(F, "app_exit_scrubber", return_value=None),
            mock.patch.object(FRU, "app_exit", side_effect=lambda s, n, *a: {"pid": n}),
        ):
            F._record_dead_app(
                self.record(),
                lambda expect=None, **kw: written.append(kw),
                known_pid=pid,
            )
        return written

    def with_a_build(self, *more: str) -> subprocess.Popen[str]:
        """`relaunch --app` with a build that is staged: what the device was started with is WAS"""
        SSF.put(self.d, dict(self.record(), app=WAS))
        staged = {
            "app": "/slot-now/expanded/Now.app",
            "dir": "/slot-now",
            "receipt_sha256": "two",
            "stats": {"seconds": 0.1},
            "receipt": RECEIPT,
            "up_decisions": {"webkit": None},
        }
        (self.d / "staged.json").write_text(json.dumps(staged))
        self.assertIn(NO_BUILD, TRI.CHILD)
        with mock.patch.object(TRI, "CHILD", TRI.CHILD.replace(NO_BUILD, A_BUILD)):
            return self.start("--app", "/builds/Now.app", *more)

    def names_the_build_that_runs(self) -> None:
        rec = self.record()
        self.assertEqual(rec["state"], "ready")
        app = rec["app"]
        self.assertEqual(
            (app["app_name"], app["dir"], app["receipt_sha256"], app["version"]),
            ("Now.app", "/slot-now", "two", "2"),
        )
        self.assertEqual(app["display"], "Was", "the name on the glass is the app's")
        self.assertEqual(rec["up_decisions"], {"webkit": None})

    def test_a_new_build_is_named_when_its_relaunch_was_stopped(self) -> None:
        child = self.with_a_build()
        self.take(child)
        self.new_app()
        self.wait_for(
            child,
            lambda: not (self.d / "counter-plan").exists(),
            "never reached the spawn wait",
        )
        self.stop(child, signal.SIGINT)
        self.names_the_build_that_runs()

    def test_a_new_build_is_named_when_its_relaunch_was_killed(self) -> None:
        child = self.with_a_build()
        self.take(child)
        (self.d / "app-pid").write_text("0")
        self.killed(child)
        self.assertFalse(self.supervisor_asks())
        self.assertEqual(self.record()["app"], WAS, "it does not run yet")
        self.new_app()
        self.assertTrue(self.supervisor_asks())
        self.names_the_build_that_runs()

    def test_a_new_build_is_named_by_the_word_that_it_is_ready(self) -> None:
        """the command is killed right after it, before it has looked through the build"""
        for up, more in (("home", ()), ("first-ui", ("--until", "first-ui"))):
            with self.subTest(waits_for=up):
                self.setUp()
                child = self.with_a_build(*more)
                self.take(child)
                self.new_app()
                (self.d / up).write_text("")
                self.wait_for(child, (self.d / "after").exists, "never finished")
                child.kill()
                child.communicate(timeout=10)
                self.names_the_build_that_runs()

    def test_a_build_that_never_ran_is_not_named(self) -> None:
        child = self.with_a_build()
        self.wait_for(child, lambda: self.request() is not None, "no request written")
        self.killed(child)
        self.assertTrue(self.supervisor_asks())
        self.assertEqual(self.record()["app"], WAS)

    def test_the_next_relaunch_does_not_name_an_earlier_build(self) -> None:
        self.test_a_new_build_is_named_when_its_relaunch_was_stopped()
        other = dict(self.record(), app=WAS)  # as a later `up` or claim names its app
        SSF.put(self.d, other)
        for name in ("gen", "app-pid"):
            (self.d / name).unlink()
        (self.d / "app" / "frames.g1").rmdir()
        for left in (self.d / "control").iterdir():
            left.unlink()
        for name in ("plan", "text", "context"):
            (self.d / ("counter-" + name)).write_text("7")
        child = self.start()
        self.take(child)
        self.new_app()
        self.wait_for(
            child,
            lambda: not (self.d / "counter-plan").exists(),
            "never reached the spawn wait",
        )
        self.stop(child, signal.SIGINT)
        self.assertEqual(self.record()["app"], WAS)

    def test_stopped_with_the_new_app_up(self) -> None:
        """MEASURED: stopped 0.8 s after it began, the list said app-exited for as long as the new app ran"""
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum):
                self.setUp()
                child = self.start()
                self.take(child)
                self.new_app()
                self.wait_for(
                    child,
                    lambda: not (self.d / "counter-plan").exists(),
                    "never reached the spawn wait",
                )
                self.stop(child, signum)
                self.says_the_new_app_runs()

    def test_stopped_before_the_new_app_is_up(self) -> None:
        """MEASURED: stopped 0.4 s after it began, the record said `relaunching` until the next relaunch, and every look was refused"""
        child = self.start()
        self.take(child)
        (self.d / "app-pid").write_text("0")
        self.stop(child, signal.SIGINT)
        left = self.record()
        self.assertEqual(left["state"], "relaunching")
        self.assertFalse(self.supervisor_asks(), "no app is there")
        self.assertEqual(self.record(), left, "it has said all that is known")
        self.new_app()
        self.assertTrue(self.supervisor_asks())
        self.says_the_new_app_runs()

    def test_killed_outright(self) -> None:
        child = self.start()
        self.take(child)
        self.assertFalse(self.supervisor_asks(), "its command still works on it")
        self.assertIsNone(self.record()["relaunch_abandoned"])
        (self.d / "app-pid").write_text("0")
        self.killed(child)
        self.assertFalse(self.supervisor_asks())
        rec = self.record()
        # what `wait` and a refused look go by: nobody works on it any more
        self.assertEqual(rec["relaunch_abandoned"]["t0"], rec["relaunch_t0"])
        self.new_app()
        self.assertTrue(self.supervisor_asks())
        self.says_the_new_app_runs()
        self.assertTrue((self.d / "control" / "relaunch-over.g2").exists())
        self.assertTrue(self.supervisor_asks(), "there is nothing more to settle")
        self.assertEqual(len(self.record()["relaunches"]), 1)

    def test_killed_before_the_runner_took_the_request(self) -> None:
        child = self.start()
        self.wait_for(child, lambda: self.request() is not None, "no request written")
        self.killed(child)
        self.assertTrue(self.supervisor_asks())
        self.assertEqual(self.record()["state"], "ready")
        self.assertNotIn("relaunches", self.record())
        self.assertIsNone(self.request(), "the runner could still carry it out")

    def begun_by_one_that_is_gone(self) -> None:
        gone = subprocess.Popen(["sleep", "30"])
        ino = F.SS.pidfs_inode(gone.pid)
        gone.kill()
        gone.wait()
        if ino is None:
            self.skipTest("this kernel cannot tell two processes of one number apart")
        (self.d / "control").mkdir()
        by = {"t0": 1.5, "pid": gone.pid, "ino": ino, "from_pid": OLD}
        left = dict(self.record(), state="relaunching", relaunch_t0=1.5, relaunch_by=by)
        SSF.put(self.d, left)

    def test_killed_before_the_request_was_written(self) -> None:
        self.begun_by_one_that_is_gone()
        self.assertTrue(self.supervisor_asks())
        self.assertEqual(self.record()["state"], "ready")

    def test_killed_while_the_app_alone_was_replaced(self) -> None:
        """the display goes on and counts the inputs further: from 1 again, it would take none of the next ones"""
        self.begun_by_one_that_is_gone()
        asked = {"t": 1.5, "from_pid": OLD, "generation": 1, "app_only": True}
        taken = self.d / "control" / "frostline-relaunch-1-ao0001.taken"
        taken.write_text(json.dumps(asked))
        (self.d / "app-pid").write_text(str(NEW))
        self.assertTrue(self.supervisor_asks())
        rec = self.record()
        self.assertEqual((rec["state"], rec["generation"]), ("ready", 1))
        self.assertEqual([row["pid"] for row in rec["relaunches"]], [NEW])
        counters = sorted(at.name for at in self.d.glob("counter-*"))
        self.assertEqual(counters, ["counter-plan"])

    def test_a_relaunch_by_an_older_version_after_one_of_this_one(self) -> None:
        """after a way back to it: its command names nobody, and the record still has who began the relaunch before it, and the build.
        It works on its request, so that is not withdrawn, and the build before is not named"""
        self.test_a_new_build_is_named_when_its_relaunch_was_killed()
        t0, gone = 9e9, self.record()["relaunch_by"]
        self.assertFalse(F.SS.runs(gone["pid"], gone["ino"]))
        SSF.put(
            self.d, dict(self.record(), state="relaunching", relaunch_t0=t0, app=WAS)
        )
        request = self.d / "control" / "frostline-relaunch-3.req"
        request.write_text(json.dumps({"t": t0, "from_pid": NEW, "generation": 3}))
        self.assertFalse(self.supervisor_asks())
        self.assertTrue(request.exists(), "taken from a command that is at work")
        request.rename(request.with_suffix(".taken"))
        SSF.put(self.d, dict(self.record(), relaunch_abandoned={"t0": t0}))
        (self.d / "app-pid").write_text("6666")
        self.assertTrue(self.supervisor_asks())
        self.assertEqual((self.record()["state"], self.record()["app"]), ("ready", WAS))

    def test_a_record_that_does_not_say_who_works_on_it_is_left_alone(self) -> None:
        (self.d / "control").mkdir()
        left = dict(self.record(), state="relaunching", relaunch_t0=1.5)
        SSF.put(self.d, left)
        self.assertFalse(self.supervisor_asks())
        self.assertEqual(self.record(), left)

    def test_a_supervisor_that_did_not_park_asks_too(self) -> None:
        """and what the question ends with never ends the loop that keeps the device"""
        run, frames, stop_file = self.d / "run", self.d / "frames", self.d / "stop-s1"
        frames.mkdir()
        app, launch = (subprocess.Popen(["sleep", "60"]) for _ in range(2))
        for started in (app, launch):
            self.addCleanup(started.wait)
            self.addCleanup(started.kill)
        (frames / "client-pid.txt").write_text(f"{app.pid}\n")
        s = dict(
            id="s1", state="ready", t_up=0.0, run=str(run), app_run=str(run), boot={}
        )
        s["frames"] = str(frames)
        asked: list[str] = []

        def ask(session: dict[str, Any]) -> bool:
            asked.append(session["id"])
            stop_file.write_text("1")
            raise OSError("no control folder")

        parts: dict[str, Any] = {
            "stop_run": lambda _s, p: p.terminate(),
            "reap_leftovers": lambda _s: ([], []),
            "_frame_logs_finish": lambda: {},
            "_relaunch_left": ask,
        }
        with (
            mock.patch.multiple(F, **parts),
            mock.patch.object(FRU, "below_session", return_value=True),
        ):
            F.supervise_tail(
                s, launch, stop_file, lambda **kw: s.update(kw), run, None, park=False
            )
        self.assertEqual(asked, ["s1"])

    def test_the_record_keeps_every_app_that_a_relaunch_ended(self) -> None:
        from frostline_commands import lifecycle

        cur: dict[str, Any] = {}
        for pid in range(1, 41):
            row: dict[str, Any] = {"from_pid": pid, "pid": pid + 1}
            if pid == 3:  # gone before the runner took the request
                row["phases"] = {"app_exit": 0.0, "request_taken": 0.05}
            if pid == 4:  # nothing ran when it began
                row["from_pid"] = None
            cur.update(lifecycle.relaunch_rows(cur, row))
        self.assertEqual([r["pid"] for r in cur["relaunches"]], [*range(22, 42)])
        self.assertEqual(cur["relaunched_pids"], [1, 2, *range(5, 21)])

    def test_a_relaunch_that_begins_meanwhile_is_its_own(self) -> None:
        """the one before it was left, and the supervisor's step has read that: it writes nothing over the new one's record"""
        child = self.start()
        self.take(child)
        (self.d / "app-pid").write_text("0")
        self.stop(child, signal.SIGINT)
        was = self.record()
        self.new_app()
        now = dict(was, relaunch_t0=was["relaunch_t0"] + 9, relaunch_abandoned=None)
        SSF.put(self.d, now)
        with mock.patch.object(F, "read_session_raw", side_effect=[was, now]):
            self.supervisor_asks()
        self.assertEqual(self.record(), now)


if __name__ == "__main__":
    unittest.main()
