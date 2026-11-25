"""W2-tap (soak write-up row 5): a tap's effect ignores the status bar. The real Settle.finish runs over a before and an after
tree: only the clock label differs (nothing changed, nothing navigated), then a real screen change (both)."""

import argparse
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-effect-"))
sys.argv = ["frostline"]
import frostline_core as FL  # noqa: E402

LANDING = [
    "simplenote-logo",
    "Simplenote",
    "The simplest way to keep notes.",
    "Sign Up",
    "Log In",
]
LOGIN_FORM = ["Email", "Password", "Log In", "Forgot your password?", "Cancel"]
STATUS = ["3 of 3 Wi-Fi bars", "Battery, 85%"]


def node(label: str, y: float, **extra: object) -> dict[str, object]:
    return {
        "i": 1,
        "p": -1,
        "label": label,
        "cls": "UIView",
        "c": [200, y],
        "f": [0, y - 10, 100, 20],
        "vis": True,
        **extra,
    }


def tree(labels: list[str], clock: str) -> list[dict[str, object]]:
    nodes = [node(label, 300 + 60 * i) for i, label in enumerate(labels)]
    return nodes + [node(clock, 31)] + [node(label, 31) for label in STATUS]


def effect_of(
    before: list[dict[str, object]], after: list[dict[str, object]]
) -> dict[str, object]:
    st = FL.Settle.__new__(FL.Settle)
    st.s = {"id": "s1", "run": None}
    st.a = argparse.Namespace(cmd="tap")
    st.cmd, st.rows_requested, st.only, st.n, st.limit = "tap", False, None, 1, 5.0
    st.base, st.nodes, st.after_nodes, st.orientation, st.verify, st.clock_rect = (
        None,
        before,
        [],
        1,
        False,
        None,
    )
    (
        st.surprise_config,
        st.before_complete,
        st.after_complete,
        st.burst,
        st.t_arm,
        st.t_armed,
    ) = None, True, False, None, 0.0, 0.0
    st.sig = FL._tree_signature(before)

    def watcher(*args: object, **kwargs: object) -> dict[str, object]:
        return {
            "changed": False,
            "animating": None,
            "settled": True,
            "app_ms": 300,
            "wall_ms": 300,
        }

    with (
        patch.object(FL, "screen_size", lambda *a, **k: (402, 874)),
        patch.object(FL, "scene_orientation", lambda s: 1),
        patch.object(FL, "get_tree", lambda s, *a, **k: {"nodes": after}),
    ):
        out = st.finish(
            {"ok": True, "tap": [201, 798], "label": "Log In", "cls": "UIButton"},
            watcher=watcher,
        )
    return out["effect"]


class TapEffectStatusBarTest(unittest.TestCase):
    def test_a_clock_that_only_ticked_is_no_change_and_no_navigation(self) -> None:
        effect = effect_of(tree(LANDING, "5:57 PM"), tree(LANDING, "5:58 PM"))
        self.assertFalse(effect["navigated"])
        self.assertFalse(effect["tree_changed"])

    def test_a_clock_that_appeared_late_is_no_change_and_no_navigation(self) -> None:
        # the soak's case: the clock label (5:24 PM) was not there when the tap armed and appeared 3 s later
        before = [
            n
            for n in tree(LANDING, "5:24 PM")
            if n["label"] not in ("5:24 PM", *STATUS)
        ]
        effect = effect_of(before, tree(LANDING, "5:24 PM"))
        self.assertFalse(effect["navigated"])
        self.assertFalse(effect["tree_changed"])

    def test_a_real_screen_change_is_both(self) -> None:
        effect = effect_of(tree(LANDING, "5:57 PM"), tree(LOGIN_FORM, "5:57 PM"))
        self.assertTrue(effect["navigated"])
        self.assertTrue(effect["tree_changed"])

    def test_a_real_screen_change_with_a_ticking_clock_is_still_both(self) -> None:
        effect = effect_of(tree(LANDING, "5:57 PM"), tree(LOGIN_FORM, "5:58 PM"))
        self.assertTrue(effect["navigated"])
        self.assertTrue(effect["tree_changed"])

    def test_a_content_label_that_looks_like_a_clock_is_a_change(self) -> None:
        # a countdown in the content (y 300) is the app's, not the status bar's
        before, after = tree(LANDING, "5:57 PM"), tree(LANDING, "5:57 PM")
        before.append(node("0:59", 700))
        after.append(node("0:58", 700))
        self.assertTrue(effect_of(before, after)["tree_changed"])


if __name__ == "__main__":
    unittest.main()
