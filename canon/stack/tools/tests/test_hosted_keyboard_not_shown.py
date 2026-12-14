"""#3029: a custom keyboard is drawn only through the app's remote keyboard view. When the app shows no remote view (the system
keyboard is up), the extension's window can still be screen-sized at (0,0) and unplaced; its keys must not be listed visible,
or a tap by label lands at the top of the screen and types nothing. A sheet another process presents stays as it is."""

import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-hosted-kb-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402

Node = dict[str, Any]


def hosted(
    i: int,
    pid: int,
    wi: int,
    cls: str,
    label: str = "",
    f: tuple[float, ...] = (0, 0, 402, 874),
    vis: bool = True,
) -> Node:
    n = {
        "i": i,
        "p": i - 1,
        "cls": cls,
        "f": list(f),
        "c": [f[0] + f[2] / 2, f[1] + f[3] / 2],
        "vis": vis,
        "synthetic": "hosted",
        "process": f"Proc{pid}",
        "pid": pid,
        "wi": wi,
    }
    if label:
        n["label"] = label
    return n


def keyboard(pid: int) -> list[Node]:
    return [
        hosted(10, pid, 0, "_UIHostedWindow"),
        hosted(11, pid, 0, "UIInputView"),
        hosted(12, pid, 0, "UIButton", "kb-h", (225.3, 58.7, 40.3, 46.3)),
        hosted(13, pid, 0, "UIButton", "kb-space", (103, 163.7, 96, 46.3)),
    ]


def sheet(pid: int) -> list[Node]:
    return [
        hosted(20, pid, 0, "UIWindow"),
        hosted(21, pid, 0, "UIButton", "Done", (330, 62, 60, 34)),
    ]


def occlude(nodes: list[Node], remote_views: int) -> Node:
    def text_cmd(s: Node, verb: str, argument: str = "", **kw: object) -> Node:
        assert verb == "hitremote", verb
        return {
            "status": "ok",
            "answers": [1] * len(argument.split(";")),
            "remote_views": remote_views,
        }

    r: Node = {"nodes": nodes}
    with (
        mock.patch.object(F, "text_cmd", text_cmd),
        mock.patch.object(F, "scene_orientation", lambda s: 1),
    ):
        F.hosted_occlusion({"id": "t"}, r)
    return r


class HostedKeyboardNotShownTest(unittest.TestCase):
    def test_a_keyboard_the_app_does_not_show_is_not_visible_and_a_sheet_is(
        self,
    ) -> None:
        r = occlude(keyboard(4000) + sheet(4001), 0)
        vis = {n.get("label") or n["cls"]: n["vis"] for n in r["nodes"]}
        self.assertEqual(
            vis,
            {
                "_UIHostedWindow": False,
                "UIInputView": False,
                "kb-h": False,
                "kb-space": False,
                "UIWindow": True,
                "Done": True,
            },
        )
        self.assertEqual(
            r["hosted_occlusion"],
            {"skipped": "the app shows no remote view", "not_shown": 4},
        )
        self.assertNotIn("occluded", r["nodes"][2])

    def test_a_keyboard_the_app_shows_stays_visible(self) -> None:
        r = occlude(keyboard(4000), 1)
        self.assertTrue(all(n["vis"] for n in r["nodes"]))
        self.assertEqual(r["hosted_occlusion"]["occluded"], 0)

    def test_without_a_keyboard_the_skip_reads_as_before(self) -> None:
        r = occlude(sheet(4001), 0)
        self.assertTrue(all(n["vis"] for n in r["nodes"]))
        self.assertEqual(
            r["hosted_occlusion"], {"skipped": "the app shows no remote view"}
        )


if __name__ == "__main__":
    unittest.main()
