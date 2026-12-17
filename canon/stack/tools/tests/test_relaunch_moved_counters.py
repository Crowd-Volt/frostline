"""A session a take (up --state) or a bet2 swap moved to another device name keeps its channel counters in the folder it started
in, where its resident numbers the in-app reads. A relaunch under the new name reset a counter in that name's folder; the
resident went on at its old number and the new app, which counts from 1, never picked a read up (MEASURED lab 6, 12-17: `look`
after `relaunch` on a taken device, "the in-app observer did not pick the read up in 10.0 s").
Run: python3 -m unittest canon/stack/tools/tests/test_relaunch_moved_counters.py"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-relaunch-moved-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class MovedSessionCounters(unittest.TestCase):
    def setUp(self) -> None:
        for name in (
            "DEVICE",
            "STATE",
            "LAUNCH_LOCK",
        ):  # set_device moves these: each test puts them back
            patcher = mock.patch.object(F, name, getattr(F, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.started = F.AGENT_ROOT / "devices" / "ub-c1"
        F.set_device("ub-live")  # the name the take moved the session to
        self.s = {"id": "s1", "stop_dir": str(self.started)}

    def test_counters_stay_in_the_folder_the_session_started_in(self) -> None:
        self.assertEqual(F.counter_path(self.s, "text"), self.started / "text-s1.n")
        self.started.mkdir(parents=True, exist_ok=True)
        F.counter_set(self.s, "text", 19)  # the resident's number before the relaunch
        self.assertEqual(F.counter_get(self.s, "text"), 19)
        F.counter_path(
            self.s, "text"
        ).unlink()  # what the relaunch does for the new generation
        self.assertFalse((self.started / "text-s1.n").exists())

    def test_a_session_that_never_moved_and_odd_folders_use_the_device_folder(
        self,
    ) -> None:
        self.assertEqual(F.counter_path({"id": "s2"}, "plan"), F.STATE / "plan-s2.n")
        for odd in ("/tmp/elsewhere", str(F.AGENT_ROOT / "devices" / "a" / "b"), ""):
            self.assertEqual(
                F.session_folder({"id": "s3", "stop_dir": odd}), F.STATE, odd
            )
        self.assertEqual(
            F.session_folder({"id": "s4", "stop_dir": str(F.AGENT_ROOT)}), F.AGENT_ROOT
        )  # the solo session


if __name__ == "__main__":
    unittest.main()
