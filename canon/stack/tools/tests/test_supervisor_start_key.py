"""SEC-3252: the core follows a moved session by its id only from the key it started under (its stop_dir), so a supervisor asks
for its session, and merges into it, by that key: after a second move (an up --state copy taken into a device, then a bet2 swap
moves it on) the key it followed to last holds another session and no longer leads to its own.
Run: python3 -m unittest canon/stack/tools/tests/test_supervisor_start_key.py"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-start-key-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class SupervisorStartKey(unittest.TestCase):
    def setUp(self) -> None:
        for name in (
            "DEVICE",
            "STATE",
            "LAUNCH_LOCK",
        ):  # set_device moves these: each test puts them back
            patcher = mock.patch.object(F, name, getattr(F, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        # session s1 started on ub-c1 (a paused copy), was taken into ub-live, then a swap moved it on to ub-live-p1
        self.rows = {
            "ub-c1": None,
            "ub-live": {"id": "fork"},
            "ub-live-p1": {"id": "s1", "stop_dir": "/x/devices/ub-c1"},
        }
        self.asked: list[tuple[str, dict]] = []

    def call(self, action: str, key: str, **args: object) -> dict:
        self.asked.append((key, dict(args)))
        if (
            action == "get" and key == "ub-c1"
        ):  # the core follows s1 from its start key only
            return {"key": "ub-live-p1", "doc": self.rows["ub-live-p1"]}
        return {"doc": None}

    def test_a_supervisor_follows_its_session_from_the_key_it_started_under(
        self,
    ) -> None:
        F.set_device("ub-live")  # where it followed s1 to after the take
        with (
            mock.patch.object(F, "SUPERVISED", ["s1", "ub-c1"]),
            mock.patch.object(F.SS, "read", side_effect=lambda key: self.rows.get(key)),
            mock.patch.object(F.SS, "_call", side_effect=self.call),
        ):
            got = F.read_session_raw()
        self.assertEqual(got, self.rows["ub-live-p1"])
        self.assertEqual(self.asked, [("ub-c1", {"expect": {"id": "s1"}})])
        self.assertEqual(F.DEVICE, "ub-live-p1")

    def test_a_supervisors_merge_names_its_start_key(self) -> None:
        F.set_device("ub-live")
        with (
            mock.patch.object(F, "SUPERVISED", ["s1", "ub-c1"]),
            mock.patch.object(F.SS, "merge", return_value=True) as merge,
        ):
            F.write_session({"id": "s1", "state": "ended"}, fields=["state"])
            F.write_session(
                {"id": "other", "state": "ended"}, fields=["state"]
            )  # not its session: the device it names
        self.assertEqual(
            [c.args[0] for c in merge.call_args_list], ["ub-c1", "ub-live"]
        )

    def test_supervise_records_the_key_it_starts_under(self) -> None:
        F.set_device("ub-c1")
        held = [None, None]
        with (
            mock.patch.object(F, "SUPERVISED", held),
            mock.patch.object(F, "_supervise_step", return_value=0),
        ):
            F.cmd_supervise("s1", step="x")
        self.assertEqual(held, ["s1", "ub-c1"])


if __name__ == "__main__":
    unittest.main()
