"""What is read off a screen goes by that device's own size. The helpers used to take an iPhone 17's 402 x 874 points when nobody said
a size: a call without one lost, on a wider or taller device, every row right of 402 or below 874 (MEASURED on an iPad (A16): a flow's record of
a settings screen had no version numbers, and the pull request preview said "unchanged" of a build with other ones)."""

import inspect
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-size-"))
import frostline_core as F  # noqa: E402

WIDE, FAR = (440, 956), {"c": [420.0, 930.0], "f": [400.0, 910.0, 40.0, 40.0]}


def label(text: str, **more: object) -> dict[str, object]:
    return {
        "i": 1,
        "p": -1,
        "cls": "UILabel",
        "label": text,
        "vis": True,
        **FAR,
        **more,
    }


class Read(unittest.TestCase):
    def setUp(self) -> None:
        size = mock.patch.object(F, "screen_size", return_value=WIDE)
        size.start()
        self.addCleanup(size.stop)

    def test_a_flows_record_holds_what_lies_in_the_far_corner(self) -> None:
        for turned, size, at in (
            (1, [440, 956], [420.0, 930.0]),
            (3, [956, 440], [930.0, 20.0]),
        ):
            runner = mock.Mock(out_dir_fn=lambda _: tempfile.mkdtemp(dir=scratch))
            with (
                self.subTest(orientation=turned),
                tempfile.TemporaryDirectory() as scratch,
                mock.patch.object(F, "live_session", return_value={"id": "s"}),
                mock.patch.object(
                    F, "get_tree", return_value={"nodes": [label("Total")]}
                ),
                mock.patch.object(F, "scene_orientation", return_value=turned),
                mock.patch.object(F, "frame_bytes", return_value=bytes(440 * 956 * 4)),
            ):
                row: dict[str, object] = {}
                F._FlowRun.observe(runner, {"n": 1, "cmd": "tapOn"}, row)
                self.assertEqual(row, {"observed": "001"})
                saved = json.loads(next(Path(scratch).rglob("001.json")).read_text())
                self.assertEqual([saved["w"], saved["h"]], size)
                self.assertEqual(
                    [(r["label"], r["c"]) for r in saved["rows"]], [("Total", at)]
                )

    def test_a_key_low_on_a_tall_screen_covers_as_on_a_short_one(self) -> None:
        """a keyboard's view is told from the whole screen by its height, against the screen's own"""
        keys = label(
            "",
            cls="UIKeyboardLayoutStar",
            f=[0.0, 200.0, 440.0, 756.0],
            c=[220.0, 578.0],
            i=2,
        )
        app = label("Total")
        with (
            mock.patch.object(F, "FLOW_UNCOVER_S", 0.0),
            mock.patch.object(F, "session_time_scale", return_value=1),
            mock.patch.object(
                F,
                "TreeWait",
                return_value=mock.Mock(last=lambda: {"nodes": [app, keys]}),
            ),
            self.assertRaisesRegex(F.StepFailed, "under the keyboard"),
        ):
            F.flow_uncovered({"id": "s"}, {"text": "Total"}, app, [app, keys], {})


class Helpers(unittest.TestCase):
    def test_none_of_them_takes_a_size_for_granted(self) -> None:
        """a call that leaves it out is an error of the type check, and of the first run"""
        watch = inspect.signature(F.ScreenWatch).parameters["size"]
        self.assertIs(watch.default, inspect.Parameter.empty)
        for name in (
            "interface_size to_display to_interface rect_to_interface nodes_to_interface plan_multitouch plan_multitouch_fit plan_pinch "
            "_tiles_rect tiles_in pixel_spec occluders back_edge flow_point"
        ).split():
            with self.subTest(name):
                size = inspect.signature(getattr(F, name)).parameters["size"]
                self.assertIs(size.default, inspect.Parameter.empty)


if __name__ == "__main__":
    unittest.main()
