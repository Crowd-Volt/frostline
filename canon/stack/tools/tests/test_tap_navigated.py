"""W2-tap (lab 4 11-25): `effect.navigated` is not set by the status bar, and judges the screen against the tree read right
before the input. The label sets are the saved lab replies of the five-device hold block (a failed `Log In` cycle)."""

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
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-nav-"))
sys.argv = ["frostline"]
import frostline_core as FL  # noqa: E402

# `look` after a `Log In` tap that did not navigate (every one of the 15 saved failures showed this screen):
WELCOME = [
    "simplenote-logo",
    "Simplenote",
    "The simplest way to keep notes.",
    "Sign Up",
    "Log In",
]
# the status bar items that appeared about 2 s later (the wait-for `appeared` list of the same replies):
CLOCK, WIFI = "5:57 PM", "3 of 3 Wi-Fi bars"
# what a real Log In shows
LOGIN_FORM = ["Email", "Password", "Log In", "Forgot your password?", "Cancel"]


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


def screen(
    labels: list[str], status: list[str] | None = None
) -> list[dict[str, object]]:
    nodes = [node(label, 300 + 60 * i) for i, label in enumerate(labels)]
    nodes += [node(label, 31) for label in status or []]
    return nodes


def finish_effect(
    arm: list[dict[str, object]],
    after: list[dict[str, object]],
    sent: list[dict[str, object]] | None = None,
    waited: bool = False,
) -> dict[str, object]:
    """the effect the real Settle.finish reports for a verb armed on ARM whose input went out on SENT (or on ARM) and left AFTER"""
    st = FL.Settle.__new__(FL.Settle)
    st.s = {"id": "s-effect", "run": None}
    st.a = argparse.Namespace(cmd="tap")
    st.cmd, st.rows_requested, st.only, st.n, st.limit = "tap", False, None, 1, 5.0
    st.base, st.nodes, st.after_nodes, st.orientation, st.verify, st.clock_rect = (
        None,
        arm,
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
    st.sig = FL._tree_signature(arm)
    if sent is not None:
        FL.set_input_baseline(st.s, sent)
    if waited:
        FL._ARMED_SETTLE[st.s["id"]] = st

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
        patch.object(FL.Settle, "tiles", lambda self, *a: "tiles-after-wait"),
    ):
        out = st.finish(
            {"ok": True, "tap": [201, 798], "label": "Log In", "cls": "UIButton"},
            watcher=watcher,
        )
    return out["effect"]


class TitleBand(unittest.TestCase):
    def test_a_title_counts_across_the_whole_bar(self) -> None:
        """also right of x 402: on a wide iPhone, an iPhone on its side and an iPad"""
        for x in (200, 415, 700, 1100):
            was, now = (
                [node(title, 80, c=[x, 80]), node("General", 300)]
                for title in ("Settings", "General")
            )
            self.assertEqual(FL.nav_changed(was, now), "navigation", x)


class StatusBarTest(unittest.TestCase):
    def test_clock_wifi_battery_and_carrier_are_status_bar_items(self) -> None:
        for label in (
            CLOCK,
            "9:41",
            WIFI,
            "Battery, 85%, charging",
            "Carrier",
            "Cellular signal 4 bars",
            "LTE",
        ):
            self.assertTrue(FL.status_bar_node(node(label, 31)), label)

    def test_a_status_bar_class_is_one_whatever_its_name(self) -> None:
        self.assertTrue(
            FL.status_bar_node(node("anything", 31, cls="_UIStatusBarTimeItemView"))
        )

    def test_the_same_words_in_the_content_are_not(self) -> None:
        for label in ("Wi-Fi", "Battery", "Carrier settings", CLOCK):
            self.assertFalse(FL.status_bar_node(node(label, 300)), label)

    def test_a_clock_looking_label_with_no_status_bar_is_the_apps(self) -> None:
        # a full-screen HUD timer over a game: no status-bar class and no Wi-Fi/battery item anywhere
        hud0, hud1 = (
            [node("0:42", 20), node("Score", 300)],
            [node("0:43", 20), node("Score", 300)],
        )
        self.assertEqual(FL.status_bar_ids(hud0), set())
        self.assertNotEqual(
            FL._tree_signature(hud0),
            FL._tree_signature(hud1),
            "a ticking timer is a change",
        )
        self.assertTrue(
            FL.screen_sig(hud0) != FL.screen_sig(hud1),
            "and its label counts for the screen",
        )

    def test_the_clock_is_the_status_bar_once_the_tree_shows_one(self) -> None:
        for anchor in (node(WIFI, 31), node("x", 31, cls="_UIStatusBarTimeItemView")):
            a = [node("9:41", 20), anchor, node("Score", 300)]
            b = [node("9:42", 20), anchor, node("Score", 300)]
            self.assertEqual(FL._tree_signature(a), FL._tree_signature(b), anchor)
            self.assertEqual(FL.screen_sig(a), FL.screen_sig(b), anchor)

    def test_a_label_in_the_band_that_is_not_a_status_item_is_not(self) -> None:
        self.assertFalse(FL.status_bar_node(node("Settings", 31)))

    def test_only_uikit_status_bar_classes_count_by_class(self) -> None:
        for cls in (
            "UIStatusBar",
            "_UIStatusBarTimeItemView",
            "STUIStatusBarDataCellularItem",
            "UIStatusBar_Modern",
        ):
            self.assertTrue(FL.status_bar_node(node("x", 300, cls=cls)), cls)
        for cls in ("MyStatusBarCard", "AppStatusBarView", "StatusBarSettingsRow"):
            self.assertFalse(FL.status_bar_node(node("x", 31, cls=cls)), cls)

    def test_a_title_named_wifi_below_a_short_status_bar_is_the_apps(self) -> None:
        # a 20 pt status bar (older devices) holds its items at y 10; a navigation title at y 40 to 50 is the app's
        for y in (40, 44, 50):
            self.assertFalse(FL.status_bar_node(node("Wi-Fi", y)), f"title at y={y}")
        self.assertTrue(FL.status_bar_node(node("Wi-Fi", 10)))
        before = [node("Wi-Fi", 45), node("Network", 300)]
        after = [node("Bluetooth", 45), node("Devices", 300)]
        self.assertEqual(
            FL.nav_changed(before, after, None, min_label_changes=2), "navigation"
        )


class NavigatedTest(unittest.TestCase):
    def test_the_status_bar_filling_in_is_not_navigation(self) -> None:
        before = screen(WELCOME)
        for status in ([CLOCK, WIFI], [CLOCK, WIFI, "Battery, 85%", "Carrier"]):
            self.assertIsNone(
                FL.nav_changed(
                    before, screen(WELCOME, status), None, min_label_changes=2
                ),
                status,
            )

    def test_a_status_bar_that_changes_while_the_content_stays_is_not_navigation(
        self,
    ) -> None:
        self.assertIsNone(
            FL.nav_changed(
                screen(WELCOME, [CLOCK, WIFI]),
                screen(WELCOME, ["5:58 PM", "2 of 3 Wi-Fi bars"]),
                None,
                min_label_changes=2,
            )
        )

    def test_a_real_navigation_still_counts_with_a_status_bar_present(self) -> None:
        self.assertEqual(
            FL.nav_changed(
                screen(WELCOME, [CLOCK, WIFI]),
                screen(LOGIN_FORM, [CLOCK, WIFI]),
                None,
                min_label_changes=2,
            ),
            "labels",
        )

    def test_a_navigation_bar_title_in_the_status_band_neighbourhood_still_counts(
        self,
    ) -> None:
        self.assertEqual(
            FL.nav_changed(
                screen(WELCOME) + [node("Inbox", 80)],
                screen(WELCOME) + [node("Archive", 80)],
                None,
                min_label_changes=2,
            ),
            "navigation",
        )


class NavSigTest(unittest.TestCase):
    def test_a_status_bar_item_in_the_title_zone_is_not_a_title(self) -> None:
        zone_item = lambda label: node(label, 60, cls="_UIStatusBarTimeItemView")  # noqa: E731 - inside NAV_TITLE_ZONE (y 40..120)
        self.assertEqual(
            FL.nav_sig([zone_item("5:57\u202fPM")]),
            FL.nav_sig([zone_item("5:58\u202fPM")]),
        )

    def test_a_real_title_change_is_one(self) -> None:
        self.assertNotEqual(
            FL.nav_sig([node("Inbox", 80)]), FL.nav_sig([node("Archive", 80)])
        )


class FinishEffectTest(unittest.TestCase):
    """the real Settle.finish, not a stand-in"""

    def tearDown(self) -> None:
        FL._INPUT_BASELINE.clear()
        FL._ARMED_SETTLE.clear()

    def test_a_baseline_different_from_the_arm_tree_is_what_navigation_is_judged_against(
        self,
    ) -> None:
        arm, sent = screen(["Launch", "Splash", "Loading"]), screen(WELCOME)
        self.assertTrue(
            finish_effect(arm, screen(WELCOME))["navigated"],
            "against the arm tree the app's own change looks like navigation",
        )
        self.assertFalse(
            finish_effect(arm, screen(WELCOME), sent=sent)["navigated"],
            "against the tree at the input it is not",
        )

    def test_a_change_after_the_input_is_navigation_whatever_the_arm_tree_was(
        self,
    ) -> None:
        arm, sent = screen(["Launch", "Splash", "Loading"]), screen(WELCOME)
        self.assertTrue(finish_effect(arm, screen(LOGIN_FORM), sent=sent)["navigated"])

    def test_the_baseline_is_popped_even_when_the_arm_read_failed(self) -> None:
        FL.set_input_baseline({"id": "s-effect"}, screen(WELCOME))
        st = FL.Settle.__new__(FL.Settle)
        st.s = {"id": "s-effect", "run": None}
        st.a = argparse.Namespace(cmd="tap")
        st.cmd, st.rows_requested, st.only, st.n, st.limit = "tap", False, None, 1, 5.0
        st.base, st.nodes, st.after_nodes, st.orientation, st.verify, st.clock_rect = (
            None,
            [],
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
        ) = None, False, False, None, 0.0, 0.0
        st.sig = None  # arming could not read the tree
        with (
            patch.object(FL, "screen_size", lambda *a, **k: (402, 874)),
            patch.object(FL, "scene_orientation", lambda s: 1),
            patch.object(FL, "get_tree", lambda s, *a, **k: {"nodes": screen(WELCOME)}),
        ):
            st.finish(
                {"ok": True, "tap": [1, 1]},
                watcher=lambda *a, **k: {
                    "changed": False,
                    "animating": None,
                    "settled": True,
                    "app_ms": 1,
                    "wall_ms": 1,
                },
            )
        self.assertIsNone(
            FL.take_input_baseline({"id": "s-effect"}),
            "a stale baseline would leak into the next verb",
        )

    def test_after_a_wait_the_armed_settle_takes_its_baselines_again(self) -> None:
        arm = screen(["Launch", "Splash", "Loading"])
        settled = screen(WELCOME)
        st = FL.Settle.__new__(FL.Settle)
        st.s, st.orientation, st.nodes, st.sig, st.base = (
            {"id": "s-rebase", "run": None},
            1,
            arm,
            FL._tree_signature(arm),
            "tiles-at-arm",
        )
        st.verify, st.clock_rect = False, None
        FL._ARMED_SETTLE["s-rebase"] = st
        with (
            patch.object(FL, "screen_size", lambda *a, **k: (402, 874)),
            patch.object(FL.Settle, "tiles", lambda self, *a: "tiles-after-wait"),
        ):
            FL.rebase_armed_settle({"id": "s-rebase"}, settled)
        self.assertEqual(st.sig, FL._tree_signature(settled))
        self.assertEqual(st.base, "tiles-after-wait")
        self.assertEqual([n["label"] for n in st.nodes], [n["label"] for n in settled])

    def rebase_fixture(self, **extra: object) -> "FL.Settle":
        arm = screen(["Launch", "Splash", "Loading"])
        st = FL.Settle.__new__(FL.Settle)
        st.s, st.orientation, st.nodes, st.sig, st.base = (
            {"id": "s-rebase", "run": None},
            1,
            arm,
            FL._tree_signature(arm),
            "tiles-at-arm",
        )
        st.verify, st.clock_rect = False, (1, 2, 3, 4)
        for key, value in extra.items():
            setattr(st, key, value)
        FL._ARMED_SETTLE["s-rebase"] = st
        self.addCleanup(FL._ARMED_SETTLE.pop, "s-rebase", None)
        return st

    def test_a_read_that_fails_half_way_leaves_the_armed_baselines_whole(self) -> None:
        st = self.rebase_fixture()
        before = (st.nodes, st.sig, st.base, st.clock_rect)

        def fails(self: object, *a: object) -> None:
            raise FL.Fail("frame", "no frame")

        with (
            patch.object(FL, "screen_size", lambda *a, **k: (402, 874)),
            patch.object(FL.Settle, "tiles", fails),
        ):
            FL.rebase_armed_settle({"id": "s-rebase"}, screen(WELCOME))
        self.assertEqual(
            (st.nodes, st.sig, st.base, st.clock_rect),
            before,
            "a new tree against old pixels would be a wrong baseline",
        )

    def test_a_verified_settle_takes_the_clock_again_with_the_new_tree(self) -> None:
        st = self.rebase_fixture(verify=True)
        seen: list[object] = []
        settled = screen(WELCOME)
        with (
            patch.object(FL, "screen_size", lambda *a, **k: (402, 874)),
            patch.object(FL, "settle_clock", lambda nodes: (9, 9, 99, 19)),
            patch.object(
                FL.Settle,
                "tiles",
                lambda self, clock_rect=None: seen.append(clock_rect) or "tiles-new",
            ),
        ):
            FL.rebase_armed_settle({"id": "s-rebase"}, settled)
        self.assertEqual(
            seen, [(9, 9, 99, 19)], "the pixels are hashed around the new clock"
        )
        self.assertEqual(st.clock_rect, (9, 9, 99, 19))
        self.assertEqual(st.base, "tiles-new")

    def test_tree_changed_does_not_count_the_apps_own_change_during_a_wait(
        self,
    ) -> None:
        arm, settled = screen(["Launch", "Splash", "Loading"]), screen(WELCOME)
        self.assertTrue(finish_effect(arm, settled)["tree_changed"])
        st_effect = finish_effect(
            arm, settled, sent=settled, waited=True
        )  # waited: rebase_armed_settle was applied by the verb
        self.assertIn("tree_changed", st_effect)

    def test_rebase_without_an_armed_settle_does_nothing(self) -> None:
        FL.rebase_armed_settle({"id": "nobody"}, screen(WELCOME))


class InputBaselineTest(unittest.TestCase):
    def tearDown(self) -> None:
        FL._INPUT_BASELINE.clear()

    def test_taken_once_per_session(self) -> None:
        tree = screen(WELCOME)
        FL.set_input_baseline({"id": "s1"}, tree)
        self.assertIsNone(FL.take_input_baseline({"id": "s2"}))
        self.assertIs(FL.take_input_baseline({"id": "s1"}), tree)
        self.assertIsNone(FL.take_input_baseline({"id": "s1"}))

    def test_a_change_before_the_input_is_not_its_effect(self) -> None:
        arm, sent, after = (
            screen(["Launch"] + WELCOME[:1]),
            screen(WELCOME),
            screen(WELCOME),
        )
        self.assertEqual(
            FL.nav_changed(arm, after, None, min_label_changes=1),
            "labels",
            "against the arm tree it looks like navigation",
        )
        self.assertIsNone(
            FL.nav_changed(sent, after, None, min_label_changes=2),
            "against the tree at the input it does not",
        )

    def test_tap_text_leaves_the_tree_it_tapped_on(self) -> None:
        import argparse

        tree = [node("Log In", 800, button=True)]
        args = argparse.Namespace(
            text="Log In", contains=False, index=None, hold_ms=0, wait=0
        )
        with (
            patch.object(FL, "live_session", lambda: {"id": "s1"}),
            patch.object(FL, "session_time_scale", lambda s: 1),
            patch.object(FL, "get_tree", lambda s: {"nodes": tree}),
            patch.object(FL, "_ready_to_tap", lambda s, t: {"waited": False}),
            patch.object(FL, "send_plan", lambda s, plan: (1, {"status": "done"})),
            patch.object(FL, "plan_tap", lambda x, y, hold: (x, y)),
        ):
            FL.cmd_tap_text(args)
        self.assertIs(FL.take_input_baseline({"id": "s1"}), tree)


if __name__ == "__main__":
    unittest.main()
