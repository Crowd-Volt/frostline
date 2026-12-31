"""lab 7, 12-07 (all kits): a launch refused at the unit's `spawn supervise` is failed at once, in the refusal's words.

8 concurrent `up`s on a team box at its cap: the arbiter refused the extra units' spawns within 1-4 s, but the words reached only
those units' journals, nothing marked the sessions failed, and every refused `up` waited its whole 300 s ("the session keeps
booting", autopsy: timeout). The unit's launcher now leaves the refusal in the launch's controller (test_launch.py), the
supervisor's wait for the first UI fails the session with it (here), and `up` answers with the class its own slot check gives."""

import ast
import contextlib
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

UNIT = "ios-linux-app-h85-I-20261207T135500Z-0a1b2c"
CONTROLLER = "app-h85-I-20261207T135500Z-0a1b2c"  # the controller folder is not named as the unit is (launch.py)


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


def answer(message: str, code: str | None = "slots") -> dict[str, Any]:
    return FLA.refusal_answer(message, code)


class Run(unittest.TestCase):
    def setUp(self) -> None:
        # self.rundir is the state root: launch.py makes each launch's controller in its controller-runs
        self.rundir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctl = self.rundir / "controller-runs" / CONTROLLER
        self.ctl.mkdir(parents=True, mode=0o700)
        self.ctl.parent.chmod(0o700)  # as launch.py makes them (SEC-2703 N-1)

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
        got = FLA.launch_refused(self.rundir, UNIT)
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
        self.assertIsNone(FLA.launch_refused(self.rundir, UNIT))
        self.assertIsNone(FLA.launch_refused(self.rundir / "nothing", UNIT))
        self.assertIsNone(FLA.launch_refused(None, UNIT))
        self.assertIsNone(FLA.launch_refused(self.rundir, None))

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

    def test_a_worker_that_completed_is_the_waits_to_judge(self) -> None:
        # REV-2297 #2: a worker that wrote completion.json (an app that died in dyld) is reported by the first-UI wait (app exited
        # before first UI, with the loader's line), not this check
        self.unit_ended()
        (self.ctl / "worker.stderr").write_text("")
        (self.ctl / "completion.json").write_text("{}")
        self.assertIsNone(FLA.launch_refused(self.rundir, UNIT))

    def test_a_unit_that_ended_before_its_worker_finished_is_a_failed_launch(
        self,
    ) -> None:
        # #3053: the unit's supervise ran (the service opened worker.stdout and worker.stderr) and the unit ended at once with
        # status 2 (its tree was refused, #3052): no completion.json comes, so nothing but the bound ended the wait
        self.unit_ended()
        for started in ("worker.stderr", "worker.stdout"):
            (self.ctl / started).write_text("")
            self.assertIn(
                "the launch unit ended (service result exit-code, exit status 2) before its worker finished",
                self.refused()["reason"],
                started,
            )
            (self.ctl / started).unlink()

    def test_a_worker_cannot_write_a_refusal_of_its_own(self) -> None:
        # REV-2297 r2 N1: the controller is the account's: a process of the launch that wrote spawn-refused.json is not the
        # service refusing the spawn (no worker file exists when the spawn was refused)
        (self.ctl / "worker.stderr").write_text("")
        self.refuse(BOX)
        self.assertIsNone(FLA.launch_refused(self.rundir, UNIT))

    def test_a_record_without_words_is_ignored(self) -> None:
        for doc in ("not json", json.dumps({"code": "slots"}), json.dumps(["x"])):
            (self.ctl / FLA.REFUSAL_FILE).write_text(doc)
            self.assertIsNone(FLA.launch_refused(self.rundir, UNIT), doc)


class ControllerOfTheUnit(Run):
    """SEC-2632 F1, as run.sh's control_dir: the controller is STATE/controller-runs/app-h85-I-<suffix> of the unit the supervisor
    named, never what a record in the run folder says (main before this read RUN/run/launch.stdout, MEASURED: a record naming
    another launch's controller, or any folder, made its refusal this launch's, and a started worker there made it `granted`)"""

    def other(self, path: Path) -> Path:
        """a folder that is not this launch's controller, holding a refusal and a started worker"""
        path.mkdir(parents=True)
        (path / FLA.REFUSAL_FILE).write_text(
            json.dumps({"code": "slots", "message": BOX, "t": 1.0})
        )
        (path / FLA.QUEUED_FILE).write_text(json.dumps({"position": 1, "t": 1.0}))
        return path

    def test_a_record_in_the_run_folder_cannot_steer_the_supervisor(self) -> None:
        sibling = self.other(
            self.rundir / "controller-runs" / "app-h85-I-20261207T135500Z-ffffff"
        )
        run = self.rundir / "runs" / "s1"
        (run / "run").mkdir(parents=True)
        updates: list[dict[str, Any]] = []

        def update(**kw: object) -> None:
            updates.append(kw)

        for ctl, unit in (
            (sibling, "ios-linux-app-h85-I-20261207T135500Z-ffffff"),
            (self.other(self.rundir / "anywhere"), UNIT),
        ):
            (run / "run" / "launch.stdout").write_text(
                json.dumps({"controller": str(ctl), "unit": unit}) + "\n"
            )
            updates.clear()
            with (
                mock.patch.object(core, "stop_run"),
                mock.patch.object(core, "R", self.rundir),
                mock.patch.dict(os.environ, {"FROSTLINE_STATE": str(self.rundir)}),
            ):
                s: dict[str, object] = {
                    "id": "s1",
                    "unit": UNIT,
                    "run": str(run),
                    "queue_s": 600,
                }
                self.assertFalse(core.end_refused_launch(s, mock.Mock(), update))
                (sibling / "worker.stdout").write_text("")
                FLA.queue_turn(s, self.rundir, update, 1.0)
                (sibling / "worker.stdout").unlink()
            self.assertEqual(
                updates, [], ctl
            )  # neither refused nor in line nor granted
        self.refuse(MEMBER)  # its own controller's refusal is still read
        self.assertEqual(self.refused()["reason"], MEMBER)

    def test_a_unit_that_is_not_a_launch_unit_names_no_controller(self) -> None:
        runs = self.rundir / "controller-runs"
        for bad, planted in (
            (UNIT + ".service", runs / (CONTROLLER + ".service")),
            (UNIT + "\n", runs / (CONTROLLER + "\n")),
            (UNIT[:-1] + "C", runs / (CONTROLLER[:-1] + "C")),
            ("ios-linux-app-h85-I-../anywhere", self.rundir / "anywhere"),
            ("ios-linux-app-h85-I-x/../../anywhere", self.rundir / "anywhere"),
            ("ios-linux-app-h85-I-", runs / "app-h85-I-"),
        ):
            if not planted.exists():
                self.other(planted)
            self.assertIsNone(FLA.launch_controller(self.rundir, bad), repr(bad))
            self.assertIsNone(FLA.launch_refused(self.rundir, bad), repr(bad))
            self.assertIsNone(FLA.launch_queued(self.rundir, bad), repr(bad))
        for bad in (None, 7, b"x", ""):
            self.assertIsNone(FLA.launch_controller(self.rundir, bad))

    def test_no_link_on_the_way_is_followed(self) -> None:
        elsewhere = self.other(self.rundir / "elsewhere" / CONTROLLER)
        self.ctl.rmdir()
        self.ctl.symlink_to(elsewhere)  # the controller a link
        self.assertIsNone(FLA.launch_refused(self.rundir, UNIT))
        self.assertIsNone(FLA.launch_queued(self.rundir, UNIT))
        state = self.rundir / "state2"
        state.mkdir()
        (state / "controller-runs").symlink_to(elsewhere.parent)  # its folder a link
        self.assertIsNone(FLA.launch_refused(state, UNIT))
        self.assertIsNone(FLA.launch_queued(state, UNIT))

    def test_the_state_root_is_read_as_a_path(self) -> None:
        # SEC-2632 P2/P3: a FROSTLINE_STATE with a trailing / or a // is the same folder (run.sh's string compare refused it)
        self.refuse(BOX)
        for state in (str(self.rundir) + "/", str(self.rundir).replace("/", "//", 1)):
            got = FLA.launch_refused(state, UNIT)
            assert got is not None, state
            self.assertEqual(got["reason"], BOX, state)

    def test_launch_py_names_the_controller_this_reads(self) -> None:
        launch = TOOLS.parent / "runner" / "launch.py"
        tree = ast.parse(launch.read_text())
        names = next(
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "launch_names"
        )
        scope: dict[str, Any] = {"os": os}
        exec(
            compile(ast.Module(body=[names], type_ignores=[]), str(launch), "exec"),
            scope,
        )
        with mock.patch.dict(os.environ, {"FROSTLINE_LAUNCH_UNIT": UNIT}):
            unit, name = scope["launch_names"]()
        found = FLA.launch_controller(self.rundir, unit)
        self.assertEqual(found, (str(self.rundir / "controller-runs" / name), UNIT))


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
        self.assertEqual(f["failure_next"], "frostline team ls --devices")
        self.assertIn("team box --slots", f["failure_hint"])

    def test_the_accounts_cap_is_busy_and_names_how_to_raise_it(self) -> None:
        f = answer(MEMBER)
        self.assertEqual((f["failure_kind"], f["failure_class"]), ("slots", "busy"))
        # which of the account's devices can go is not known here: none is named to be ended
        self.assertEqual(f["failure_next"], "frostline device list")
        self.assertIn("team set --slots", f["failure_hint"])

    def test_the_memory_share_is_full_with_its_own_reason(self) -> None:
        f = answer(SHARE)
        self.assertEqual(
            (f["failure_class"], f["failure_reason"]), ("full", "memory-share")
        )
        self.assertEqual(f["failure_next"], "frostline limits")

    def test_any_other_refusal_fails_the_launch_with_autopsy_next(self) -> None:
        f = answer("the launch unit ended before its worker started", None)
        self.assertEqual(
            f, {"failure_kind": "launch-refused", "failure_next": "frostline autopsy"}
        )

    def test_the_next_step_names_the_launchs_own_device(self) -> None:
        self.assertEqual(
            FLA.refusal_answer("boom", None, "d1")["failure_next"],
            "frostline --device d1 autopsy",
        )


class Supervisor(Run):
    def end(self) -> tuple[bool, list[dict[str, Any]], mock.Mock]:
        updates: list[dict[str, Any]] = []
        proc = mock.Mock()
        with mock.patch.object(core, "stop_run") as stop:
            with (
                mock.patch.object(core, "R", self.rundir),
                mock.patch.dict(os.environ, {"FROSTLINE_STATE": str(self.rundir)}),
            ):
                ended = core.end_refused_launch(
                    {"id": "s1", "unit": UNIT}, proc, lambda **kw: updates.append(kw)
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

    TREE_REFUSED = "frostline-launch: refused: Refused: bind /var/lib/frostline/machine.json: No such file or directory"

    def exit_at_once(self) -> None:
        """#3053 as lab 2 saw it (12-14, #3052): the supervise ran, its tree was refused, the unit ended with status 2"""
        (self.ctl / "worker.stdout").write_text("")
        (self.ctl / "worker.stderr").write_text(self.TREE_REFUSED + "\n")
        self.unit_ended()

    def test_a_unit_that_exits_at_once_fails_with_its_status_and_stderr(
        self,
    ) -> None:
        self.exit_at_once()
        ended, updates, stop = self.end()
        self.assertTrue(ended)
        self.assertEqual([u["state"] for u in updates], ["failing", "failed"])
        self.assertIn("exit status 2", updates[0]["reason"])
        self.assertIn(
            "bind /var/lib/frostline/machine.json: No such file or directory",
            updates[0]["reason"],
        )
        stop.assert_called_once()

    def test_an_early_unit_exit_surfaces_in_well_under_five_seconds(self) -> None:
        # the unit ends 0.3 s in; the first-UI wait looks at every turn (0.25 s), so the bound (1380 s) never ends it
        later = threading.Timer(0.3, self.exit_at_once)
        later.start()
        self.addCleanup(later.cancel)
        start = time.monotonic()
        ended = False
        while time.monotonic() - start < 5 and not ended:
            ended = self.end()[0]
            time.sleep(0.25)
        self.assertTrue(ended)

    def test_a_standby_sees_the_early_unit_exit_as_its_launchs_end(self) -> None:
        # the standby wait and `up --warm`'s claim ask launch_controller_done whether the launch ended
        self.exit_at_once()
        with mock.patch.dict(os.environ, {"FROSTLINE_STATE": str(self.rundir)}):
            done = core.launch_controller_done({"id": "s1", "unit": UNIT})
        assert done is not None
        self.assertIn("exit status 2", done)
        self.assertIn("No such file or directory", done)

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
        host = mock.Mock(ERR=core.ERR)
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
        self.assertEqual(f.extra["next"], "frostline team ls --devices")
        self.assertIn("team box --slots", f.extra["hint"])

    def test_an_account_cap_refusal_is_busy(self) -> None:
        f = self.finish(
            {"id": "s1", "state": "failed", "reason": MEMBER, **answer(MEMBER)}
        )
        self.assertEqual((f.kind, f.extra["reason"]), ("busy", "slots"))
        self.assertEqual(f.extra["next"], "frostline device list")
        self.assertIn("team set --slots", f.extra["hint"])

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


class Queued(Run):
    """`up --queue` (ARBITER.md "The queue"): while the unit's supervise waits in line, the launcher leaves its place in the
    controller (spawn-queued.json) and the supervisor shows it in the record, with the first-UI clock stopped until the grant"""

    def place(self, **counts: object) -> None:
        (self.ctl / FLA.QUEUED_FILE).write_text(
            json.dumps({**counts, "t": time.time()})
        )

    def test_the_place_in_line_is_read_with_its_counts_only(self) -> None:
        self.assertIsNone(FLA.launch_queued(self.rundir, UNIT))  # not queued
        self.place(
            position=2,
            ahead=1,
            waiting=3,
            box_held=4,
            box_slots=4,
            waited_s=7,
            note="x",
            held=True,
        )
        got = FLA.launch_queued(self.rundir, UNIT)
        assert got is not None
        self.assertEqual(
            {k: v for k, v in got.items() if k != "t"},
            {
                "position": 2,
                "ahead": 1,
                "waiting": 3,
                "box_held": 4,
                "box_slots": 4,
                "waited_s": 7,
            },
        )

    def test_a_refused_or_started_launch_is_not_in_line(self) -> None:
        self.place(position=1)
        self.refuse(BOX)  # the wait ran out: the refusal is the answer
        self.assertIsNone(FLA.launch_queued(self.rundir, UNIT))
        (self.ctl / FLA.REFUSAL_FILE).unlink()
        (self.ctl / "worker.stderr").write_text("")  # granted: the worker started
        self.assertIsNone(FLA.launch_queued(self.rundir, UNIT))

    def test_the_namespace_side_writes_only_the_counts(self) -> None:
        FLA.op_queued(
            [
                str(self.ctl),
                json.dumps(
                    {"position": 1, "ahead": 0, "message": "x" * 50, "box_slots": "4"}
                ),
            ]
        )
        doc = json.loads((self.ctl / FLA.QUEUED_FILE).read_text())
        self.assertEqual(set(doc), {"position", "ahead", "t"})
        for bad in (
            [str(self.ctl)],
            ["rel", "{}"],
            [str(self.ctl), "[1]"],
            [str(self.ctl), "not json"],
            [str(self.ctl), "{" + " " * FLA.REFUSAL_MAX + "}"],
        ):
            with self.assertRaises(FLA.Refused, msg=bad):
                FLA.op_queued(bad)
        for link in (self.rundir / "link", self.ctl.parent / "app-h85-I-link"):
            link.symlink_to(self.ctl)
            with self.assertRaises(FLA.Refused):  # never through a link
                FLA.op_queued([str(link), "{}"])

    def test_the_launcher_writes_every_change_of_place_and_no_repeat(self) -> None:
        # lab 10, 12-11: two grants a second apart; a change dropped by a rate limit left the place shown 10 s stale
        entered: list[list[str]] = []
        with mock.patch.object(
            FLA,
            "run_through_service",
            lambda kind, argv, **f: entered.append(argv) or 0,
        ):
            write = FLA.queued_writer(str(self.ctl))
            for waited, position, held in (
                (1, 3, 2),
                (2, 3, 2),
                (2, 2, 1),
                (2, 2, 2),
                (3, 1, 2),
                (13, 1, 2),
            ):
                write(
                    {
                        "position": position,
                        "waited_s": waited,
                        "box_held": held,
                        "box_slots": 2,
                    }
                )
        self.assertEqual(
            [
                (json.loads(a[-1])["position"], json.loads(a[-1])["box_held"])
                for a in entered
            ],
            [(3, 2), (2, 1), (2, 2), (1, 2)],
        )
        self.assertEqual({a[-3] for a in entered}, {"_queued"})

    def test_a_service_call_puts_back_the_signals_and_descriptors_it_took(self) -> None:
        # REV-2646 #3: queued_writer calls the service from inside a waiting supervise; a stop while it waits must still end it
        import signal
        import socket

        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)

        def service() -> None:
            FLA.proto.recv_frame(theirs)
            FLA.proto.send_frame(theirs, {"ok": True})
            FLA.proto.send_frame(theirs, {"exit": 0})

        before = {sig: signal.getsignal(sig) for sig in FLA.FORWARD}
        fds = os.listdir("/proc/self/fd")
        worker = threading.Thread(target=service, daemon=True)
        worker.start()
        with (
            mock.patch.object(FLA.proto, "connect", lambda timeout: ours),
            mock.patch.object(FLA.ctypes, "CDLL"),
        ):
            self.assertEqual(FLA.run_through_service("enter", ["/bin/true"]), 0)
        worker.join(10)
        self.assertEqual({sig: signal.getsignal(sig) for sig in FLA.FORWARD}, before)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")), len(fds) - 1
        )  # its own socket closed, and no pipe left

    def test_a_service_that_goes_without_an_answer_is_a_refusal_up_can_say(
        self,
    ) -> None:
        import socket

        for said in ([], [{"queued": {"position": 1}}]):
            ours, theirs = socket.socketpair()
            for frame in said:
                FLA.proto.send_frame(theirs, frame)
            theirs.shutdown(socket.SHUT_WR)
            self.addCleanup(theirs.close)
            with (
                mock.patch.object(FLA.proto, "connect", lambda timeout, s=ours: s),
                mock.patch.object(FLA.ctypes, "CDLL"),
                mock.patch.object(FLA, "queued_writer", lambda _: None),
                mock.patch.object(FLA, "record_refusal") as record,
                self.assertRaisesRegex(FLA.ServiceRefused, "without an answer"),
            ):
                FLA.op_supervise(["--cwd", "/x", "--", "y"])
            record.assert_called_once()

    def test_a_side_call_holds_a_stop_signal_for_this_process_not_the_side_tool(
        self,
    ) -> None:
        # REV-2646-delta LOW-1: a SIGTERM while a progress write runs must still end the waiting supervise, and the side tool's
        # own end (here a signal) is never raised on it
        import signal
        import socket

        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        main = threading.get_ident()
        got: list[int] = []
        during: list[int] = []
        frames: list[dict[str, Any]] = []

        def service() -> None:
            frames.append(FLA.proto.recv_frame(theirs)[0])
            signal.pthread_kill(
                main, signal.SIGUSR1
            )  # to the waiting process, during the side call
            time.sleep(0.2)
            during.extend(got)  # SEC-2646 N3: held while the side call runs
            FLA.proto.send_frame(theirs, {"ok": True})
            FLA.proto.send_frame(
                theirs, {"signal": int(signal.SIGTERM)}
            )  # the side tool died of a signal
            theirs.settimeout(2)
            with contextlib.suppress(OSError, EOFError, FLA.proto.ProtocolError):
                frames.append(
                    FLA.proto.recv_frame(theirs)[0]
                )  # a forwarded signal would come here

        old = signal.signal(signal.SIGUSR1, lambda n, _f: got.append(n))
        self.addCleanup(signal.signal, signal.SIGUSR1, old)
        worker = threading.Thread(target=service, daemon=True)
        worker.start()
        with (
            mock.patch.object(FLA.proto, "connect", lambda timeout: ours),
            mock.patch.object(FLA.ctypes, "CDLL"),
            mock.patch.object(FLA, "finish") as finish,
        ):
            code = FLA.run_beside("enter", ["/bin/true"])
        worker.join(10)
        self.assertEqual(code, 2)  # no exit code: not this process's end
        finish.assert_not_called()
        self.assertEqual(during, [])  # held for the call
        self.assertEqual(
            got, [signal.SIGUSR1]
        )  # delivered once the call ended, to this process's own handler
        self.assertEqual(len(frames), 1)  # the spawn request only: nothing forwarded
        self.assertFalse(
            signal.pthread_sigmask(signal.SIG_BLOCK, []) & set(FLA.FORWARD)
        )

    def test_supervise_passes_its_wait_to_the_service(self) -> None:
        sent: list[dict[str, Any]] = []
        with mock.patch.object(
            FLA, "run_through_service", lambda kind, argv, **f: sent.append(f) or 0
        ):
            for q in ("600", "1", "0", "-5", "x", "99999999"):
                FLA.op_supervise(["--queue", q, "--", "x"])
            FLA.op_supervise(["--", "x"])
        self.assertEqual(
            [f["queue"] for f in sent], [600, 1, None, None, None, None, None]
        )
        self.assertIsNone(
            sent[-1]["on_queued"]
        )  # no controller (--cwd): nothing to write the place to

    def turn(
        self, s: dict[str, Any], deadline: float
    ) -> tuple[float, list[dict[str, Any]]]:
        updates: list[dict[str, Any]] = []

        # the supervisor's update merges into its record, as supervisor_merge does
        def update(**kw: object) -> None:
            s.update(kw)
            updates.append(kw)

        s.setdefault("unit", UNIT)  # the supervisor records its unit before it spawns
        return FLA.queue_turn(s, self.rundir, update, deadline), updates

    def test_the_first_ui_clock_waits_while_in_line_and_the_record_keeps_the_wait(
        self,
    ) -> None:
        s: dict[str, Any] = {"ui_timeout": 300, "queue_s": 600}
        old = time.time() + 5  # the first-UI wait had 5 s left
        self.place(position=2, ahead=1, waiting=2, box_held=4, box_slots=4, waited_s=40)
        deadline, updates = self.turn(s, old)
        self.assertGreaterEqual(
            deadline, time.time() + 299
        )  # the clock starts again from now
        self.assertEqual(updates[0]["queue"]["position"], 2)
        self.assertGreaterEqual(updates[0]["queue"]["waited_s"], 40)
        deadline2, updates = self.turn(s, deadline)
        self.assertEqual(updates, [])  # the same place: no write
        self.place(position=1, ahead=0, waiting=1, box_held=4, box_slots=4, waited_s=55)
        _, updates = self.turn(s, deadline2)
        self.assertEqual(updates[0]["queue"]["position"], 1)
        (self.ctl / "worker.stderr").write_text("")  # granted
        deadline3, updates = self.turn(s, deadline2)
        self.assertEqual(deadline3, deadline2)  # from the grant the first-UI clock runs
        self.assertEqual((s["queue"]["granted"], s["queue"]["position"]), (True, None))
        self.assertGreaterEqual(
            s["queue"]["waited_s"], 55
        )  # the session's bound adds it (frostline_core bound_end)
        _, updates = self.turn(s, deadline3)
        self.assertEqual(updates, [])  # granted once

    def test_a_spawn_granted_at_once_says_granted_with_no_wait(self) -> None:
        # lifecycle leaveLine reads `granted`: a launch that never queued must still say it, or a gone caller stops a device
        s: dict[str, Any] = {"ui_timeout": 300, "queue_s": 600}
        (self.ctl / "worker.stdout").write_text("")
        deadline, updates = self.turn(s, 77.0)
        self.assertEqual(deadline, 77.0)
        self.assertEqual(
            (s["queue"]["granted"], s["queue"]["waited_s"], s["queue"]["position"]),
            (True, 0, None),
        )
        self.assertEqual(self.turn(s, 77.0), (77.0, []))  # once

    def test_a_place_left_past_its_bound_does_not_hold_the_clock(self) -> None:
        # REV-2646 #5: a launcher that died leaves its last place; past until+60 the first-UI clock runs again
        s: dict[str, Any] = {"ui_timeout": 300, "queue_s": 600}
        self.place(
            position=1, waiting=1, box_held=2, box_slots=2, until=int(time.time()) - 61
        )
        self.assertEqual(self.turn(s, 55.0), (55.0, []))
        self.place(
            position=1, waiting=1, box_held=2, box_slots=2, until=int(time.time()) + 30
        )
        deadline, updates = self.turn(s, 55.0)
        self.assertGreater(deadline, time.time() + 200)
        self.assertEqual(updates[0]["queue"]["position"], 1)

    def test_the_wait_counts_from_when_it_entered_the_line(self) -> None:
        # REV-2646 #9: the record's waited_s grows with the clock between writes, and the grant keeps it to the grant
        s: dict[str, Any] = {"ui_timeout": 300, "queue_s": 600}
        (self.ctl / FLA.QUEUED_FILE).write_text(
            json.dumps({"position": 2, "waited_s": 10, "t": time.time() - 20})
        )
        _, updates = self.turn(s, 1.0)
        self.assertIn(updates[0]["queue"]["waited_s"], (30, 31))
        since = s["queue"]["since"]
        self.assertAlmostEqual(since, time.time() - 30, delta=2)
        (self.ctl / "worker.stderr").write_text("")
        self.turn(s, 1.0)
        self.assertTrue(s["queue"]["granted"])
        self.assertIn(s["queue"]["waited_s"], (30, 31))

    def test_a_launch_never_in_line_changes_nothing(self) -> None:
        s: dict[str, Any] = {"ui_timeout": 300, "queue_s": 600}
        self.assertEqual(self.turn(s, 123.0), (123.0, []))
        self.assertNotIn("queue", s)

    def test_the_bound_counts_from_the_grant(self) -> None:
        # the five places the supervisor sets bound_end add the record's waited_s (absent: nothing)
        src = (TOOLS / "frostline_core.py").read_text()
        self.assertEqual(
            src.count(
                "+ s['app_seconds'] + int((s.get('queue') or {}).get('waited_s') or 0)"
            ),
            5,
        )
        self.assertNotIn("+ s['app_seconds'])", src)
