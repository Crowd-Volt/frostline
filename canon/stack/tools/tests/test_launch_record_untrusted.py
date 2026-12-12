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
        self.own.mkdir(parents=True)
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
            FRU.controller_cgroup_path(self.s)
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
        self.assertIsNone(FRU.controller_cgroup_path(self.s))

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


if __name__ == "__main__":
    unittest.main()
