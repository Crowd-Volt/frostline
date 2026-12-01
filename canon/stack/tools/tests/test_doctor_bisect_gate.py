"""`doctor --bisect RUN` opens a run's record and launches that record's app: on a team box the run is read-gated first."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import session_store_fake as SSF

SSF.install()  # the run copy of a session record is the core's: a fake of its _session verb answers

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))


class BisectReadsOnlyReadableRuns(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        self.runs = self.state / "runs"
        for run, app in (("agent-alice", "alice"), ("agent-bob", "bob")):
            (self.runs / run).mkdir(parents=True)
            (self.state / app).mkdir()
            record = {
                "id": run,
                "run": str(self.runs / run),
                "device": app,
                "state": "failed",
                "ui": False,
                "app": {"source": str(self.state / app)},
            }
            SSF.put_run(
                self.runs / run, record
            )  # the core keeps each run's copy of its session record in its store
        with (
            mock.patch.dict(
                os.environ,
                {"FROSTLINE_STATE": str(self.state), "FROSTLINE_HOME": str(self.state)},
            ),
            mock.patch.object(sys, "argv", ["frostline.py"]),
        ):
            import frostline_core as core
        self.core = core

    def bisect(
        self, run: str | None, *, owner_only: bool = False
    ) -> tuple[str, list[str]]:
        """Bob's bisect on a team box: (the refusal's kind, the apps it tried to launch)"""
        core, launched = self.core, []

        def owner(path: object) -> str | None:
            return {"agent-alice": "alice", "agent-bob": "bob"}.get(
                Path(str(path)).name
            )

        def launch(failed: dict, *_a: object, **_k: object) -> dict:
            launched.append(Path(failed["app"]).name)
            return {"tried": []}

        with (
            mock.patch.multiple(
                core,
                RUNS=self.runs,
                DEVICE="bob",
                RUN_OWNER_ONLY=owner_only,
                read_session=mock.Mock(return_value=None),
                stored_sessions=mock.Mock(return_value={}),
            ),
            mock.patch.object(core.USERS, "multi_user", return_value=True),
            mock.patch.object(core.USERS, "read_actor", return_value=("bob", False)),
            mock.patch.object(core.USERS, "read_owner", side_effect=owner),
            mock.patch.object(core.ERR, "bisect_launch", side_effect=launch),
        ):
            try:
                core._doctor_bisect(SimpleNamespace(run=run, max_launches=3))
            except core.Fail as failure:
                return failure.kind, launched
        return "", launched

    def test_another_members_run_is_not_found_and_nothing_launches(self) -> None:
        for name in ("agent-alice", str(self.runs / "agent-alice")):
            for owner_only in (False, True):
                with self.subTest(name=name, owner_only=owner_only):
                    kind, launched = self.bisect(name, owner_only=owner_only)
                    self.assertIn(kind, ("not-found", "permission"))
                    self.assertEqual(launched, [])

    def test_a_folder_outside_the_runs_is_refused(self) -> None:
        outside = self.state / "elsewhere"
        outside.mkdir()
        SSF.put_run(outside, SSF.STORE.runs["agent-alice"])
        kind, launched = self.bisect(str(outside))
        self.assertIn(kind, ("not-found", "permission"))
        self.assertEqual(launched, [])

    def test_the_callers_own_run_is_bisected(self) -> None:
        for name in ("agent-bob", None):
            with self.subTest(name=name):
                self.assertEqual(self.bisect(name), ("", ["bob"]))


if __name__ == "__main__":
    unittest.main()
