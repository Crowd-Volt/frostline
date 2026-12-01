"""canary r14: contract check 5c found `rotate portrait --deadline 8` and `tap --text General` answering ok:false with no error class
while a frame-step take held the device clock: the injector answered `queued` (the input goes out at the next step), which is a done
input there (frostline_frame.plan_done), and these two verbs judged `done` only. Two guards: a queued input is ok, and an answer that
says ok:false always names its class. Run: python3 -m unittest canon/stack/tools/tests/test_ok_false_has_class.py"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-okclass-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_frame as FRAME  # noqa: E402
from frostline_commands import input as commands_input  # noqa: E402


class ClassedAnswers(unittest.TestCase):
    def test_an_ok_false_answer_without_a_class_is_a_device_failure(self) -> None:
        for out in (
            {"ok": False, "message": "x"},
            {"ok": False, "error": ""},
            {"ok": False, "error": None},
            {"ok": False, "error": 3},
        ):
            got = ERR.classed(out)
            self.assertEqual(got["error"], "device-failed", out)
            self.assertEqual(F.EXIT[got["error"]], 20)

    def test_an_answer_that_names_its_class_or_succeeded_is_left_alone(self) -> None:
        for out in (
            {"ok": False, "error": "not-found", "message": "m"},
            {"ok": True},
            {"ok": True, "injector": "queued"},
            {"note": "no ok key"},
        ):
            self.assertIs(ERR.classed(out), out)

    def test_every_class_a_python_answer_can_get_is_in_the_exit_table(self) -> None:
        self.assertIn("device-failed", F.EXIT)


class QueuedInputIsDone(unittest.TestCase):
    def host(self, status: str) -> mock.MagicMock:
        host = mock.MagicMock()
        host.FRAME = FRAME
        host.DEVICE_ORIENTATIONS = {
            "portrait": 1,
            "upside-down": 2,
            "landscape-left": 3,
            "landscape-right": 4,
        }
        host.send_plan.return_value = (5, {"status": status})
        host.scene_orientation.return_value = 1
        host.session_time_scale.return_value = 1
        host.dur.return_value = 0.01
        return host

    def test_rotate_on_a_frozen_device_is_ok(self) -> None:
        args = mock.MagicMock(orientation="portrait", wait=None)
        for status, ok in (("done", True), ("queued", True), ("failed", False)):
            out = commands_input.rotate(args, self.host(status))
            self.assertEqual(out["ok"], ok, status)
            self.assertEqual(out["injector"], status)


if __name__ == "__main__":
    unittest.main()


class EmptyMotionExport(unittest.TestCase):
    def test_a_stop_with_no_frames_is_still_not_an_internal_error(self) -> None:
        # the held clock of a frame-step take draws nothing, so the export of `record --slowmo` has no frames
        import tempfile

        import frostline_motion as M

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(F, "text_cmd", return_value={"status": "ok"}),
            mock.patch.object(F, "frames", return_value=Path(tmp)),
            mock.patch.object(F, "_motion_state", return_value=Path(tmp) / "live.json"),
            mock.patch.object(F, "get_tree", side_effect=F.Fail("no-session", "x")),
            mock.patch.object(M, "collect", return_value=(Path(tmp), 0)),
            mock.patch.object(M, "segment_files", return_value=[]),
            mock.patch.object(
                M,
                "Motion",
                side_effect=M.MotionError("the export in x has no frames yet"),
            ),
        ):
            with self.assertRaises(F.Fail) as caught:
                F.motion_stop({"id": "s"}, Path(tmp) / "out")
        self.assertEqual(caught.exception.kind, "still")
        self.assertIn("no frames", caught.exception.message)
