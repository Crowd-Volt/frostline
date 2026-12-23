"""An input that no window on the screen could take fails: it is never answered with "ok". The injector says so with the status
"no-window" (iohid_touch_injector.m). Many callers of send_plan (a flow's steps) do not look at the status, so send_plan itself
fails. The result is written before the plan here, so nothing has to play the phone."""

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
TOOLS = HERE.parent
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_STATE", _state.name)
spec = importlib.util.spec_from_file_location(
    "fl_input_no_window", TOOLS / "frostline_core.py"
)
assert spec is not None and spec.loader is not None
fl = importlib.util.module_from_spec(spec)
sys.argv = ["frostline"]
spec.loader.exec_module(fl)
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class InputNoWindowTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fr = Path(tmp.name) / "p" / "frames"
        self.fr.mkdir(parents=True)
        self.s = {"id": f"no-window-{id(self)}", "context": 7}
        fl.STATE.mkdir(parents=True, exist_ok=True)

    def send(self, *statuses: str, retry: bool = True) -> tuple[int, dict]:
        """one input; the phone answers its first, second ... plan with STATUSES"""
        for n, status in enumerate(statuses, 1):
            (self.fr / f"frostline-plan-result-{n}.json").write_text(
                json.dumps({"plan": n, "status": status, "errno": 0})
            )
        return fl._send_plan(
            self.s,
            fl.plan_tap(10, 20),
            5,
            retry,
            False,
            pinned_frames=self.fr,
            deadline=time.monotonic() + 30,
        )

    def test_it_fails_after_the_second_try(self) -> None:
        with self.assertRaises(fl.Fail) as e:
            self.send("no-window", "no-window")
        self.assertEqual(e.exception.kind, "device-failed")
        self.assertIn("nothing took the input", str(e.exception))
        self.assertTrue((self.fr / "frostline-input-plan-2.bin").exists())

    def test_it_fails_at_once_where_nothing_is_tried_again(self) -> None:
        with self.assertRaises(fl.Fail):
            self.send("no-window", retry=False)
        self.assertFalse((self.fr / "frostline-input-plan-2.bin").exists())

    def test_a_window_that_came_meanwhile_takes_the_second_try(self) -> None:
        self.assertEqual(self.send("no-window", "done")[1]["status"], "done")

    def test_the_other_answers_stay_as_they_were(self) -> None:
        self.assertEqual(self.send("abort", "abort")[1]["status"], "abort")

    def test_done_is_done(self) -> None:
        self.assertEqual(self.send("done")[1]["status"], "done")


if __name__ == "__main__":
    unittest.main()
