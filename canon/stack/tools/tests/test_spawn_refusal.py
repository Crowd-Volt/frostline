"""lab 7, 12-07 (all kits): a launch refused at the unit's `spawn supervise` is failed at once, in the refusal's words.

8 concurrent `up`s on a team box at its cap: the arbiter refused the extra units' spawns within 1-4 s, but the words reached only
those units' journals, nothing marked the sessions failed, and every refused `up` waited its whole 300 s ("the session keeps
booting", autopsy: timeout). The unit's launcher now leaves the refusal in the launch's controller (test_launch.py), the
supervisor's wait for the first UI fails the session with it (here), and `up` answers with the class its own slot check gives."""

import ast
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-spawn-refusal-"))
import frostline_arbiter as ARB  # noqa: E402
import frostline_core as core  # noqa: E402
import frostline_launch as FLA  # noqa: E402
import frostline_nsd as N  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

UNIT = "ios-linux-app-h85-I-20261207T1355"
CONTROLLER = "app-h85-I-20261207T1355"  # the controller folder is not named as the unit is (launch.py)


def arbiter_says(
    held: int, box: int, slots: int, box_slots: int, fits: int = 99
) -> str:
    """the arbiter's own refusal (check_room) for these counts, so a change of its words is a change these tests see"""
    team = {"box_slots": box_slots}
    entry = {"slots": slots}
    share = {
        "memory_devices": fits,
        "memory_share": 5 << 30,
        "memory_cap": 27 << 30,
        "members": 5,
        "total_slots": 30,
        "box_memory": 31 << 30,
    }
    with (
        mock.patch.object(ARB, "counts", return_value=(held, box)),
        mock.patch.object(ARB, "share_of", return_value=share),
        mock.patch.object(ARB, "unbounded", return_value=None),  # the team bounds hold
        mock.patch.object(
            ARB, "borrow_terms", return_value=(1 << 30, 1 << 30, 1 << 30)
        ),  # the box is short too (check_room reads the three terms, not their minimum)
    ):
        try:
            ARB.check_room(N.Peer(os.getpid(), 1001, 1001, -1), team, "rowan", entry)
        except N.Refused as e:
            assert e.code == "slots", e.code
            return str(e)
    raise AssertionError("the arbiter gave the slot")


BOX = arbiter_says(held=2, box=4, slots=6, box_slots=4)
MEMBER = arbiter_says(held=6, box=6, slots=6, box_slots=24)
SHARE = arbiter_says(held=3, box=3, slots=6, box_slots=24, fits=3)


def answer(message: str, code: str | None = "slots") -> dict[str, str]:
    return FLA.refusal_answer(message, code)


class Run(unittest.TestCase):
    def setUp(self) -> None:
        self.rundir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctl = self.rundir / "controller-runs" / CONTROLLER
        self.ctl.mkdir(parents=True)
        (self.rundir / "run").mkdir()
        (self.rundir / "run" / "launch.stdout").write_text(
            "build_sha=x\n"
            + json.dumps({"controller": str(self.ctl), "unit": UNIT, "installed": True})
            + "\n"
        )

    def refuse(self, message: str, code: str | None = "slots") -> None:
        (self.ctl / FLA.REFUSAL_FILE).write_text(
            json.dumps({"code": code, "message": message, "t": 1.0})
        )

    def unit_ended(self) -> None:
        (self.ctl / "unit-cgroup.json").write_text(
            json.dumps(
                {
                    "service_result": "exit-code",
                    "exit_code": "exited",
                    "exit_status": "2",
                }
            )
        )

    def refused(self) -> dict[str, Any]:
        got = FLA.launch_refused(self.rundir)
        assert got is not None
        return got


class SuperviseReserve(unittest.TestCase):
    def test_the_cores_memory_figure_reaches_the_service(self) -> None:
        # SEC-2510-12 MED-1 / REV-2510-12 N1: supervise --reserve BYTES[:uncached] -> the spawn's reserve and uncached fields
        sent: list[dict[str, Any]] = []
        with mock.patch.object(
            FLA, "run_through_service", lambda kind, argv, **f: sent.append(f) or 0
        ):
            FLA.op_supervise(["--reserve", "3758096384:uncached", "--", "x"])
            FLA.op_supervise(["--reserve", "2684354560", "--", "x"])
            FLA.op_supervise(["--reserve", "-1", "--", "x"])
            FLA.op_supervise(["--", "x"])
        self.assertEqual(
            [(f["reserve"], f["uncached"]) for f in sent],
            [(3758096384, True), (2684354560, None), (None, None), (None, None)],
        )


class LaunchRefused(Run):
    def test_a_launch_still_starting_is_not_refused(self) -> None:
        self.assertIsNone(FLA.launch_refused(self.rundir))
        self.assertIsNone(FLA.launch_refused(self.rundir / "nothing"))
        self.assertIsNone(FLA.launch_refused(None))

    def test_the_arbiters_words_name_each_cap(self) -> None:
        self.assertTrue(
            BOX.startswith("this box already runs 4 devices, its limit"), BOX
        )
        self.assertIn("already runs 6 devices, the limit for this account", MEMBER)
        self.assertIn("memory share", SHARE)

    def test_the_spawns_refusal_is_read_with_its_code(self) -> None:
        self.refuse(BOX)
        self.assertEqual(
            self.refused(), {"reason": BOX, "refusal_code": "slots", **answer(BOX)}
        )

    def test_a_unit_whose_supervise_never_ran_is_a_refused_launch_even_with_no_words(
        self,
    ) -> None:
        # the launcher could not record the refusal: the unit's ExecStopPost still says it ended, and no worker file exists
        self.unit_ended()
        got = self.refused()
        self.assertEqual(
            (got["refusal_code"], got["failure_kind"]), (None, "launch-refused")
        )
        self.assertIn(
            "the launch unit ended (service result exit-code, exit status 2) before its worker started",
            got["reason"],
        )
        self.assertIn(
            f"journalctl --user -u {UNIT} says why", got["reason"]
        )  # the unit's name, not the controller's

    def test_a_worker_that_ran_is_the_waits_to_judge(self) -> None:
        # REV-2297 #2: a worker that ran can end without completion.json (an exception, an app that died in dyld): the existing
        # first-UI wait reports it (app exited before first UI, with the loader's line), not this check
        self.unit_ended()
        for started in ("worker.stderr", "worker.stdout", "completion.json"):
            (self.ctl / started).write_text("")
            self.assertIsNone(FLA.launch_refused(self.rundir), started)
            (self.ctl / started).unlink()

    def test_a_worker_cannot_write_a_refusal_of_its_own(self) -> None:
        # REV-2297 r2 N1: the controller is the account's: a process of the launch that wrote spawn-refused.json is not the
        # service refusing the spawn (no worker file exists when the spawn was refused)
        (self.ctl / "worker.stderr").write_text("")
        self.refuse(BOX)
        self.assertIsNone(FLA.launch_refused(self.rundir))

    def test_a_record_without_words_is_ignored(self) -> None:
        for doc in ("not json", json.dumps({"code": "slots"}), json.dumps(["x"])):
            (self.ctl / FLA.REFUSAL_FILE).write_text(doc)
            self.assertIsNone(FLA.launch_refused(self.rundir), doc)


class Classes(unittest.TestCase):
    """the class and next step are those `up`'s own slot check gives (go/service/verbs/lifecycle/slots.go)"""

    def test_the_box_cap_is_full_and_names_who_holds_it_and_how_to_raise_it(
        self,
    ) -> None:
        f = answer(BOX)
        self.assertEqual(
            (f["failure_kind"], f["failure_class"], f["failure_reason"]),
            ("slots", "full", "slots"),
        )
        self.assertIn("frostline team ls --devices", f["failure_next"])
        self.assertIn("sudo frostline team box --slots N", f["failure_next"])

    def test_the_accounts_cap_is_busy_and_names_how_to_raise_it(self) -> None:
        f = answer(MEMBER)
        self.assertEqual((f["failure_kind"], f["failure_class"]), ("slots", "busy"))
        self.assertIn("sudo frostline team set NAME --slots N", f["failure_next"])

    def test_the_memory_share_is_full_with_its_own_reason(self) -> None:
        f = answer(SHARE)
        self.assertEqual(
            (f["failure_class"], f["failure_reason"]), ("full", "memory-share")
        )
        self.assertIn("frostline limits", f["failure_next"])

    def test_any_other_refusal_fails_the_launch_with_autopsy_next(self) -> None:
        f = answer("the launch unit ended before its worker started", None)
        self.assertEqual(
            f, {"failure_kind": "launch-refused", "failure_next": "frostline autopsy"}
        )


class Supervisor(Run):
    def end(self) -> tuple[bool, list[dict[str, Any]], mock.Mock]:
        updates: list[dict[str, Any]] = []
        proc = mock.Mock()
        with mock.patch.object(core, "stop_run") as stop:
            ended = core.end_refused_launch(
                {"id": "s1"}, proc, self.rundir, lambda **kw: updates.append(kw)
            )
        return ended, updates, stop

    def test_a_refused_spawn_fails_the_session_with_the_refusals_words(self) -> None:
        self.refuse(BOX)
        ended, updates, stop = self.end()
        self.assertTrue(ended)
        self.assertEqual([u["state"] for u in updates], ["failing", "failed"])
        first = updates[0]
        self.assertEqual(
            (first["reason"], first["refusal_code"], first["failure_class"]),
            (BOX, "slots", "full"),
        )
        stop.assert_called_once()  # run.sh and its monitor are ended: nothing waits for the bound

    def test_a_launch_that_is_starting_is_left_alone(self) -> None:
        ended, updates, stop = self.end()
        self.assertFalse(ended)
        self.assertEqual(updates, [])
        stop.assert_not_called()

    def test_the_refusal_surfaces_in_well_under_five_seconds(self) -> None:
        # the arbiter refuses within 1-4 s of `up`; the supervisor looks at every turn of its first-UI wait (0.25 s)
        later = threading.Timer(0.3, self.refuse, args=(MEMBER,))
        later.start()
        self.addCleanup(later.cancel)
        start = time.monotonic()
        ended, updates = False, []
        while time.monotonic() - start < 10:
            ended, updates, _ = self.end()
            if ended:
                break
            time.sleep(0.25)
        self.assertTrue(ended)
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(updates[-1]["state"], "failed")

    def test_the_first_ui_wait_looks_for_a_refusal_before_anything_else_ends_it(
        self,
    ) -> None:
        tree = ast.parse((TOOLS / "frostline_core.py").read_text())
        sup = next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name == "cmd_supervise"
        )
        loops = [
            n
            for n in ast.walk(sup)
            if isinstance(n, ast.While)
            and any(
                isinstance(c, ast.Name) and c.id == "deadline" for c in ast.walk(n.test)
            )
        ]
        line = {  # the first line each function is called on in the loop, in source order
            c.func.id: c.lineno
            for loop in loops
            for c in sorted(ast.walk(loop), key=lambda n: -getattr(n, "lineno", 0))
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
        }
        self.assertIn("end_refused_launch", line)
        self.assertLess(line["end_refused_launch"], line["launch_controller_done"])


class UpAnswer(unittest.TestCase):
    """`up`'s answer for the failed record: the slot class (exit 4) with the arbiter's words and the next step, not a timeout"""

    def finish(self, session: dict[str, Any]) -> core.Fail:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "s1"
        folder.mkdir()
        host = mock.Mock()
        host.Fail = core.Fail
        host.read_session.return_value = session
        host.DEVICE = "d1"
        host.HUMAN = False
        host.RUNS = folder.parent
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
                Namespace(no_wait=False), host, carry, running=False, transient={}
            )
        return cm.exception

    def test_a_box_cap_refusal_is_full_with_the_arbiters_words(self) -> None:
        f = self.finish({"id": "s1", "state": "failed", "reason": BOX, **answer(BOX)})
        self.assertEqual((f.kind, f.message, f.extra["reason"]), ("full", BOX, "slots"))
        self.assertIn("sudo frostline team box --slots N", f.extra["next"])

    def test_an_account_cap_refusal_is_busy(self) -> None:
        f = self.finish(
            {"id": "s1", "state": "failed", "reason": MEMBER, **answer(MEMBER)}
        )
        self.assertEqual((f.kind, f.extra["reason"]), ("busy", "slots"))
        self.assertIn("sudo frostline team set NAME --slots N", f.extra["next"])

    def test_another_failure_is_still_launch_failed(self) -> None:
        f = self.finish(
            {
                "id": "s1",
                "state": "failed",
                "reason": "boom",
                "failure_kind": "launch-refused",
                "failure_next": "frostline autopsy",
            }
        )
        self.assertEqual(
            (f.kind, f.extra["why"], f.extra["next"]),
            ("launch-failed", "launch-refused", "frostline autopsy"),
        )


if __name__ == "__main__":
    unittest.main()
