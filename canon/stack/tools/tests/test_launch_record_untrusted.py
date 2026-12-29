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
                F._forward_session(),
                {"id": "s1", "unit": UNIT, "prefix": None, "variant": None},
            )
        # a warm phone that no `up` has taken is nobody's yet: a forward that is armed for the next app outlives it
        free = dict(self.s, state="standby", standby={"profile_app": "a"})
        taken = dict(self.s, standby={"profile_app": "a", "claimed_at": 1.0})
        for record, unit in ((free, None), (taken, UNIT)):
            with (
                mock.patch.object(F, "read_session", return_value=record),
                mock.patch.object(F, "supervisor_alive", return_value=True),
            ):
                self.assertEqual((F._forward_session() or {}).get("unit"), unit)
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
            # launch.stdout names the decoy's controller: the monitor takes nothing (never the decoy's, never a guess)
            self.assertIsNone(ns["own_stderr"]())
            stdout = out / "launch.stdout"
            stdout.write_text(
                json.dumps({"controller": str(self.own), "unit": UNIT}) + "\n"
            )
            self.assertEqual(ns["own_stderr"](), own_app / "stderr.log")
            stdout.write_text(
                ""
            )  # no controller line yet: the derived controller alone
            self.assertEqual(ns["own_stderr"](), own_app / "stderr.log")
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


class LabRouteController(unittest.TestCase):
    """Canary 12-12 (lab 3, bbad3bf71 RED): the lab route hands the launch to the lab's frozen root launcher, which makes its
    controllers at LAB_STATE/launch/.local/controller-runs/app-h85-I-<unit suffix> under umask 002 (MEASURED:
    launch 700, .local 775, controller-runs 775, the controller 700, app.stdout 664, the account's private group).
    SEC-2703's readers looked under FROSTLINE_STATE alone, found nothing there and no lab-route launch reached a first UI. The
    lab route's chain is derived the same way, and taken only when every folder and file is this uid's and writable by no
    other account: group-write only through this uid's own private group, checked at run time."""

    def setUp(self) -> None:
        import types

        import frostline_config as FC

        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(FC, "LAB_STATE", self.lab))
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("FROSTLINE_STATE", "FROSTLINE_HOME")
        }
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))
        top = self.lab / "launch"
        top.mkdir(mode=0o700)
        top.chmod(0o700)
        (top / ".local").mkdir()
        (top / ".local").chmod(0o775)
        self.runs = top / ".local" / "controller-runs"
        self.runs.mkdir()
        self.runs.chmod(0o775)
        self.own = self.runs / OWN
        self.own.mkdir()
        self.own.chmod(0o700)
        (self.own / "app.stdout").write_text("/lab/run\n")
        (self.own / "app.stdout").chmod(0o664)
        uid, gid = os.getuid(), os.stat(self.own).st_gid
        self.me = types.SimpleNamespace(pw_uid=uid, pw_gid=gid, pw_name="me")
        self.accounts = [self.me]
        self.members: list[str] = []
        self.enterContext(mock.patch("pwd.getpwuid", lambda u: self.me))
        self.enterContext(mock.patch("pwd.getpwall", lambda: list(self.accounts)))
        self.enterContext(
            mock.patch(
                "grp.getgrgid",
                lambda g: types.SimpleNamespace(gr_mem=list(self.members)),
            )
        )

    def read(self) -> bytes | None:
        import frostline_launch as FLA

        return FLA.read_controller(FLA.state_root(), UNIT, "app.stdout")

    def test_the_lab_routes_controller_is_derived_and_read(self) -> None:
        import frostline_launch as FLA

        self.assertEqual(FLA.state_root(), "")
        self.assertEqual(FLA.launch_controller("", UNIT), (str(self.own), UNIT))
        self.assertEqual(self.read(), b"/lab/run\n")
        # launch.py's FL_STATE there is LAB_STATE when FROSTLINE_STATE is set to it: the same chain
        self.assertEqual(
            FLA.read_controller(str(self.lab), UNIT, "app.stdout"), b"/lab/run\n"
        )

    def test_a_shared_group_is_refused_at_every_level_and_for_the_files(self) -> None:
        import types

        self.members.append("someone")  # a listed member
        self.assertIsNone(self.read())
        self.members.clear()
        self.accounts.append(
            types.SimpleNamespace(
                pw_uid=os.getuid() + 1, pw_gid=self.me.pw_gid, pw_name="other"
            )
        )
        self.assertIsNone(self.read())  # another account's primary group
        self.accounts.pop()
        self.me.pw_gid += 1  # not this uid's primary group
        self.assertIsNone(self.read())
        self.me.pw_gid -= 1
        self.assertEqual(self.read(), b"/lab/run\n")
        # the controller and .local private again: only the 664 file is group-writable, and the shared group still refuses it
        self.runs.chmod(0o755)
        (self.runs.parent).chmod(0o755)
        self.members.append("someone")
        self.assertIsNone(self.read())
        (self.own / "app.stdout").chmod(0o644)
        self.assertEqual(self.read(), b"/lab/run\n")

    def test_other_write_a_link_or_another_owner_is_refused(self) -> None:
        self.runs.chmod(0o777)
        self.assertIsNone(self.read())
        self.runs.chmod(0o775)
        (self.own / "app.stdout").chmod(0o666)
        self.assertIsNone(self.read())
        (self.own / "app.stdout").chmod(0o664)
        # SEC-2729 fold 2: a link planted at any level of the chain, the file included, is never followed
        top = self.lab / "launch"
        for level in (
            top,
            top / ".local",
            self.runs,
            self.own,
            self.own / "app.stdout",
        ):
            real = level.with_name(level.name + ".real")
            level.rename(real)
            level.symlink_to(real)
            self.assertIsNone(self.read(), level.relative_to(self.lab))
            level.unlink()
            real.rename(level)
        self.assertEqual(self.read(), b"/lab/run\n")
        with mock.patch("os.getuid", return_value=os.getuid() + 1):
            self.assertIsNone(self.read())

    def test_the_chain_top_must_be_owner_only(self) -> None:
        """SEC-2729 L-1/L-2: launch exactly 0700 (MEASURED on lab 3), so neither an ACL that shows as group-write
        nor a group the account enumeration cannot see reaches below it; the private-group rule is for the levels below"""
        top = self.lab / "launch"
        for mode in (0o750, 0o770, 0o710, 0o701):
            top.chmod(mode)
            self.assertIsNone(self.read(), oct(mode))
        top.chmod(0o700)
        self.assertEqual(self.read(), b"/lab/run\n")

    def test_an_installed_kit_never_takes_the_lab_chain_and_stays_0700(self) -> None:
        import frostline_launch as FLA

        with mock.patch.dict(os.environ, {"FROSTLINE_HOME": "/opt/kit"}):
            self.assertIsNone(
                self.read()
            )  # FROSTLINE_HOME: installed, and '' is no state root
            self.assertIsNone(FLA.read_controller(str(self.lab), UNIT, "app.stdout"))
        state = self.lab / "state"
        (state / "controller-runs" / OWN).mkdir(parents=True)
        (state / "controller-runs").chmod(
            0o775
        )  # group-writable with a private group: still refused when installed
        (state / "controller-runs" / OWN).chmod(0o700)
        (state / "controller-runs" / OWN / "app.stdout").write_text("x\n")
        with mock.patch.dict(
            os.environ, {"FROSTLINE_HOME": "/opt/kit", "FROSTLINE_STATE": str(state)}
        ):
            self.assertIsNone(FLA.read_controller(FLA.state_root(), UNIT, "app.stdout"))
            (state / "controller-runs").chmod(0o700)
            self.assertEqual(
                FLA.read_controller(FLA.state_root(), UNIT, "app.stdout"), b"x\n"
            )

    def test_launch_stdout_is_only_checked_against_the_derived_controller(self) -> None:
        import frostline_launch as FLA

        own = json.dumps({"controller": str(self.own), "unit": UNIT})
        decoy = json.dumps(
            {
                "controller": str(
                    self.runs / ("app-h85-I-" + DECOY_UNIT.rsplit("-I-", 1)[1])
                ),
                "unit": UNIT,
            }
        )
        self.assertTrue(FLA.stdout_names_controller(own + "\n", "", UNIT))
        self.assertTrue(
            FLA.stdout_names_controller("prefix=/p\n", "", UNIT)
        )  # no controller line yet
        self.assertFalse(FLA.stdout_names_controller(decoy + "\n", "", UNIT))
        self.assertFalse(
            FLA.stdout_names_controller(own + "\n" + decoy + "\n", "", UNIT)
        )
