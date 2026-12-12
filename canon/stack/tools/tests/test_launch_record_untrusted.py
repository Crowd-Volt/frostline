"""SEC-2632 F1, the rest of the readers: nothing about a session's own launch is taken from RUN/run/launch.stdout.

launch.py prints its controller and unit there, but the run folder is not where the truth lives: the supervisor named the unit
(the session record's `unit`) before anything was spawned, and launch.py made the controller STATE/controller-runs/app-h85-I-
<unit suffix> from it (launch_names). Before this, a launch.stdout naming another folder and unit steered every reader below
(MEASURED on main + #2663, 79449df12): the runner's end and exit status, the app run, the stop record, the unit asked of systemd
and the unit the forward agent joined. Each answer here must be the session's own, whatever launch.stdout says."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import frostline_bgbuild as BB  # noqa: E402
import frostline_runs as FRU  # noqa: E402
from test_wait import F  # noqa: E402  (frostline_core with a scratch state)

UNIT = "ios-linux-app-h85-I-20261211T120000Z-0a0a0a"
OWN = "app-h85-I-20261211T120000Z-0a0a0a"
DECOY_UNIT = "ios-linux-app-h85-I-20261211T120000Z-0d0d0d"


class ForgedLaunchRecord(unittest.TestCase):
    def setUp(self) -> None:
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(F, "R", self.state))
        self.enterContext(
            mock.patch.dict(os.environ, {"FROSTLINE_STATE": str(self.state)})
        )
        self.own = self.state / "controller-runs" / OWN
        self.own.mkdir(parents=True, mode=0o700)
        (self.state / "controller-runs").chmod(0o700)  # as launch.py makes it
        # a decoy that answers every question: ended with status 9, an app run, an out-of-memory stop record
        self.decoy = (
            self.state
            / "controller-runs"
            / ("app-h85-I-" + DECOY_UNIT.rsplit("-I-", 1)[1])
        )
        self.decoy.mkdir()
        self.decoy_app = self.state / "r" / "20261211T120000Z-dead"
        self.decoy_app.mkdir(parents=True)
        (self.decoy / "completion.json").write_text(
            json.dumps({"actual_native_exit": 9, "app_run": str(self.decoy_app)})
        )
        (self.decoy_app / "dns-sd.stderr").write_text(
            "serve.py: error: not this launch's\n"
        )
        (self.decoy / "app.stdout").write_text(f"{self.decoy_app}\n")
        (self.decoy / "unit-cgroup.json").write_text(
            json.dumps(
                {"service_result": "oom-kill", "cgroup": {"memory": {"oom_kill": 1}}}
            )
        )
        run = self.state / "runs" / "s1"
        (run / "run").mkdir(parents=True)
        (run / "run" / "launch.stdout").write_text(
            json.dumps({"controller": str(self.decoy), "unit": DECOY_UNIT}) + "\n"
        )
        self.s: dict[str, Any] = {
            "id": "s1",
            "run": str(run),
            "unit": UNIT,
            "state": "ready",
            "supervisor_pid": None,
        }

    def test_the_controller_and_what_it_says_are_the_sessions_own(self) -> None:
        self.assertEqual(F.launch_controller(self.s), self.own)
        self.assertIsNone(
            F.launch_controller_done(self.s)
        )  # its own worker has not ended
        self.assertIsNone(F.own_app_run(self.s))  # its own worker named no app run yet
        self.assertEqual(F._keep_launch_helper_logs(self.s, Path(self.s["run"])), [])
        self.assertEqual(FRU.unit_record(self.s), str(self.own / "unit-cgroup.json"))
        self.assertIsNone(
            FRU.controller_cgroup(self.s)
        )  # no stop record of its own yet
        self.assertIsNone(BB.oom_kill(self.s, None))
        (self.own / "unit-cgroup.json").write_text(
            json.dumps({"cgroup": {"memory": {"oom_kill": 3}}})
        )  # its own stop record is the one read
        self.assertEqual((BB.oom_kill(self.s, None) or {}).get("kills"), 3)
        (self.own / "completion.json").write_text(json.dumps({"actual_native_exit": 2}))
        self.assertIn(
            "runner exited with status 2", F.launch_controller_done(self.s) or ""
        )

    def test_a_stop_record_in_the_run_folder_is_not_the_sessions(self) -> None:
        # SEC-2668 LOW-2: nothing writes RUNS/<sid>/unit-cgroup.json (the stop hook writes the controller's), so one there was
        # planted: it must neither end the background build as killed for memory nor add a run show row
        (Path(self.s["run"]) / "unit-cgroup.json").write_text(
            json.dumps(
                {
                    "service_result": "oom-kill",
                    "cgroup": {"memory": {"oom_kill": 5, "max": 1, "peak": 2}},
                }
            )
        )
        self.assertIsNone(BB.oom_kill(self.s, None))
        self.assertEqual(FRU.run_limits(self.s["run"], s=self.s), [])
        self.assertIsNone(FRU.controller_cgroup(self.s))

    def test_the_unit_asked_of_systemd_and_joined_by_the_forward_agent_is_the_sessions_own(
        self,
    ) -> None:
        asked: list[str] = []

        def show(argv: list[str], **_: object) -> mock.Mock:
            asked.append(argv[3])
            return mock.Mock(stdout="", returncode=0)

        with mock.patch.object(F.subprocess, "run", side_effect=show):
            self.assertIsNone(F._unit_cgroup_dir(self.s))
            F._device_pids(self.s)
        self.assertEqual(asked, [UNIT, UNIT])
        with (
            mock.patch.object(F, "read_session", return_value=self.s),
            mock.patch.object(F, "supervisor_alive", return_value=True),
        ):
            self.assertEqual(
                F._forward_session(), {"id": "s1", "unit": UNIT, "prefix": None}
            )
        with (
            mock.patch.object(F.SS, "read", return_value=self.s),
            mock.patch.object(F, "supervisor_alive", return_value=True),
        ):
            self.assertEqual(F._bg_unit(), UNIT)

    def test_before_launch_py_made_the_controller_the_launch_is_still_starting(
        self,
    ) -> None:
        # SEC-2668 LOW-3: `starting` ends when launch.py makes the controller, which is before systemd-run (the launch.stdout line
        # came after it): for that moment the unit is named before systemd has it, and every reader finds no cgroup and retries
        self.own.rmdir()
        with (
            mock.patch.object(F, "read_session", return_value=self.s),
            mock.patch.object(F, "supervisor_alive", return_value=True),
        ):
            self.assertEqual(F._forward_session(), {"id": "s1", "starting": True})
        self.assertIsNone(F.launch_unit(self.s))
        self.assertEqual(F._device_pids(self.s)[0], [])
        self.assertEqual(FRU.unit_record(self.s), "")

    def test_a_session_without_a_launch_unit_name_has_no_launch(self) -> None:
        for bad in (None, "", DECOY_UNIT + "\n", "ios-linux-app-h85-I-1", "../" + UNIT):
            s = dict(self.s, unit=bad)
            self.assertIsNone(F.launch_controller(s), repr(bad))
            self.assertIsNone(F.launch_unit(s), repr(bad))
            self.assertEqual(FRU.unit_record(s), "", repr(bad))

    def test_the_monitor_follows_its_own_unit_and_reads_its_own_controller(
        self,
    ) -> None:
        import ast

        # monitor.py is a script (argv at import): take its functions out of it
        tree = ast.parse((HERE / "monitor.py").read_text())
        names = {"_open_guest_stderr", "launch_units", "own_stderr"}
        fns: list[ast.stmt] = [
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names
        ]
        out = Path(self.s["run"]) / "run"
        ns: dict[str, Any] = {
            "os": os,
            "Path": Path,
            "OUT": out,
        }
        exec(compile(ast.Module(body=fns, type_ignores=[]), "monitor.py", "exec"), ns)  # noqa: S102
        own_app = self.state / "r" / "own"
        own_app.mkdir()
        (own_app / "stderr.log").write_text("")
        (self.own / "app.stdout").write_text(f"{own_app}\n")
        (self.decoy_app / "stderr.log").write_text("")
        with mock.patch.dict(os.environ, {"FROSTLINE_LAUNCH_UNIT": UNIT}):
            self.assertEqual(
                ns["launch_units"](), {UNIT}
            )  # not the decoy unit launch.stdout names
            self.assertEqual(ns["own_stderr"](), own_app / "stderr.log")
            stdout = out / "launch.stdout"
            stdout.unlink()
            os.mkfifo(stdout)  # never waited on
            self.assertEqual(ns["launch_units"](), set())
        stdout.unlink()
        stdout.write_text(json.dumps({"unit": DECOY_UNIT}) + "\n")
        with mock.patch.dict(os.environ, {"FROSTLINE_LAUNCH_UNIT": ""}):
            self.assertIsNone(ns["own_stderr"]())
            self.assertEqual(
                ns["launch_units"](), set()
            )  # SEC-2703 N-6: never the unit launch.stdout names
        run_sh = (HERE.parent / "runner" / "run.sh").read_text()
        self.assertLess(  # run.sh names the unit before it starts the monitor
            run_sh.index("export FROSTLINE_LAUNCH_UNIT"),
            run_sh.index('"$STACK/tools/monitor.py"'),
        )


class ControllerSwappedForALink(unittest.TestCase):
    """SEC-2668 NIT-4: the readers took the controller's path once its check passed and opened files by that path later, so a
    process of the account swapping the controller for a link in between made them read a decoy (49 of 4477 accepted lookups,
    MEASURED). They read through the controller's own descriptor now: under the same swap they read their own file or nothing."""

    def setUp(self) -> None:
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(F, "R", self.state))
        self.enterContext(
            mock.patch.dict(os.environ, {"FROSTLINE_STATE": str(self.state)})
        )
        self.own = self.state / "controller-runs" / OWN
        self.own.mkdir(parents=True, mode=0o700)
        (self.state / "controller-runs").chmod(0o700)
        own_app = self.state / "r" / "own"
        own_app.mkdir(parents=True)
        (self.own / "completion.json").write_text(json.dumps({"actual_native_exit": 2}))
        (self.own / "app.stdout").write_text(f"{own_app}\n")
        decoy = self.state / "decoy"
        decoy.mkdir()
        decoy_app = self.state / "r" / "decoy"
        decoy_app.mkdir()
        (decoy / "completion.json").write_text(json.dumps({"actual_native_exit": 9}))
        (decoy / "app.stdout").write_text(f"{decoy_app}\n")
        self.decoy_app = decoy_app
        self.link_target = decoy
        self.s: dict[str, Any] = {"id": "s1", "unit": UNIT, "state": "ready"}

    def test_a_swap_right_after_the_check_never_reads_the_decoy(self) -> None:
        import frostline_launch as FLA

        ctl, real = str(self.own), str(self.own) + ".real"
        swaps: list[str] = []

        def swap(
            where: str,
        ) -> None:  # the real folder steps aside and a link to the decoy takes its name
            if not os.path.islink(ctl):
                os.rename(ctl, real)
                os.symlink(self.link_target, ctl)
                swaps.append(where)

        def unswap() -> None:
            if os.path.islink(ctl):
                os.unlink(ctl)
                os.rename(real, ctl)

        check, open_fd = F.launch_controller, getattr(FLA, "_controller_fd", None)

        def checked_then_swapped(s: object) -> object:
            found = check(
                s
            )  # the check passes on the real folder, then the link takes its place
            swap("check")
            return found

        def opened_then_swapped(
            state: object, unit: object
        ) -> object:  # SEC-2703 N-2: the descriptor's own reads
            fd = open_fd(state, unit) if open_fd else None
            swap("descriptor")
            return fd

        with (
            mock.patch.object(F, "launch_controller", checked_then_swapped),
            mock.patch.object(FLA, "_controller_fd", opened_then_swapped, create=True),
        ):
            for read in (F.launch_controller_done, F.own_app_run):
                with self.subTest(read.__name__):
                    self.addCleanup(unswap)
                    swaps.clear()
                    got = read(self.s)
                    unswap()
                    self.assertTrue(
                        swaps,
                        "the read never reached a point where the folder was swapped",
                    )
                    self.assertNotIn("status 9", str(got))
                    self.assertNotEqual(got, self.decoy_app)
                    if (
                        read is F.own_app_run
                    ):  # swapped after its descriptor was open: it reads its own folder
                        self.assertEqual(got, self.state / "r" / "own")
        self.assertIn(
            "status 2", F.launch_controller_done(self.s) or ""
        )  # unswapped, its own
        self.assertEqual(F.own_app_run(self.s), self.state / "r" / "own")

    def test_the_folders_must_be_private_and_the_writer_keeps_to_them(self) -> None:
        import frostline_launch as FLA

        state = str(self.state)
        for folder, mode in (
            (self.state / "controller-runs", 0o750),
            (self.own, 0o770),
        ):  # SEC-2703 N-1
            with self.subTest(f"{folder.name} {mode:o}"):
                folder.chmod(mode)
                self.assertIsNone(FLA.read_controller(state, UNIT, "completion.json"))
                folder.chmod(0o700)
        self.assertIsNotNone(FLA.read_controller(state, UNIT, "completion.json"))
        FLA.write_controller(
            str(self.own), "spawn-queued.json", {"n": 1}
        )  # SEC-2703 N-3
        self.assertEqual(
            json.loads((self.own / "spawn-queued.json").read_text()), {"n": 1}
        )
        os.rename(self.own, str(self.own) + ".real")
        os.symlink(self.link_target, self.own)
        for controller in (
            str(self.own),
            str(self.link_target),
            str(self.state / "r" / "own"),
        ):
            with self.subTest(controller), self.assertRaises(FLA.Refused):
                FLA.write_controller(controller, "spawn-queued.json", {"n": 2})
        self.assertFalse((self.link_target / "spawn-queued.json").exists())

    def test_a_file_in_the_controller_is_read_only_as_a_regular_file_and_made_only_new(
        self,
    ) -> None:
        import frostline_launch as FLA

        state = str(self.state)
        (self.own / "big").write_bytes(b"a" * 10 + b"TAIL")
        self.assertEqual(FLA.read_controller(state, UNIT, "big", 4, tail=True), b"TAIL")
        self.assertEqual(FLA.read_controller(state, UNIT, "big", 4), b"aaaa")
        (self.own / "linked").symlink_to(self.link_target / "completion.json")
        os.mkfifo(self.own / "fifo")
        for name in ("linked", "fifo", "missing", "../decoy/completion.json"):
            with self.subTest(name):
                self.assertIsNone(
                    FLA.read_controller(state, UNIT, name)
                )  # a FIFO is not waited on
        self.assertTrue(FLA.controller_has(state, UNIT, ("missing", "linked")))
        self.assertFalse(FLA.controller_has(state, UNIT, ("missing",)))
        self.assertTrue(FLA.create_controller_file(state, UNIT, "new.json", b"{}"))
        self.assertFalse(
            FLA.create_controller_file(state, UNIT, "new.json", b"[]")
        )  # never over one
        self.assertFalse(
            FLA.create_controller_file(state, UNIT, "linked", b"[]")
        )  # never through a link
        self.assertEqual((self.own / "new.json").read_bytes(), b"{}")
        self.assertEqual(
            json.loads((self.link_target / "completion.json").read_text()),
            {"actual_native_exit": 9},
        )
        self.assertIsNone(FLA.read_controller("relative/state", UNIT, "new.json"))
        self.assertIsNone(FLA.read_controller(state, "not-a-unit", "new.json"))


if __name__ == "__main__":
    unittest.main()
