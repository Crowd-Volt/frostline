"""lab 4 t87: a tap waits for the screen only when the display presented a frame in the last 250 ms, and never for
transient targets (edit menu, keyboard). Mocked device."""

import unittest
from pathlib import Path
from unittest.mock import patch
from test_flow_maestro import F


def node(label, i=1, f=(209, 556, 177, 56), cls="RCTViewComponentView", p=-1):
    return dict(
        i=i,
        p=p,
        label=label,
        cls=cls,
        f=list(f),
        c=[f[0] + f[2] / 2, f[1] + f[3] / 2],
        vis=True,
    )


class Ready(unittest.TestCase):
    def tap(self, target, nodes, age, later=None):
        settles, taps = [], []
        with (
            patch.object(
                F, "flow_find", side_effect=lambda s, sel, t, *top: (target, nodes)
            ),
            patch.object(F, "_last_present_age", return_value=age),
            patch.object(
                F, "get_tree", side_effect=lambda s: {"nodes": later or nodes}
            ),
            patch.object(F, "flow_frame", side_effect=lambda s: (None, {})),
            patch.object(
                F, "send_plan", side_effect=lambda s, plan, **k: taps.append(plan)
            ),
            patch.object(
                F,
                "flow_settle",
                side_effect=lambda s, ms=500, timeout=3.0, **k: (
                    settles.append(ms) or True
                ),
            ),
            patch.object(F, "plan_tap", side_effect=lambda x, y, **k: (x, y)),
        ):
            out = F.flow_step(
                {},
                {"cmd": "tapOn", "arg": {"text": target["label"]}},
                Path("/tmp"),
                {"session": {"device": "t"}},
            )
        return out, settles, taps

    def test_a_flow_tap_holds_40_ms(self) -> None:
        # perf r1: a flow tapOn holds 40 ms (was 80); back and the other plan_tap callers keep the 80 ms default
        sell, holds = node("Sell"), []
        with patch.object(
            F,
            "plan_tap",
            side_effect=lambda x, y, **k: holds.append(k.get("hold_ms")) or (x, y),
        ):
            with (
                patch.object(
                    F, "flow_find", side_effect=lambda s, sel, t, *top: (sell, [sell])
                ),
                patch.object(F, "_last_present_age", return_value=1.5),
                patch.object(F, "get_tree", side_effect=lambda s: {"nodes": [sell]}),
                patch.object(F, "flow_frame", side_effect=lambda s: (None, {})),
                patch.object(F, "send_plan", side_effect=lambda s, plan, **k: None),
                patch.object(
                    F,
                    "flow_settle",
                    side_effect=lambda s, ms=500, timeout=3.0, **k: True,
                ),
            ):
                F.flow_step(
                    {},
                    {"cmd": "tapOn", "arg": {"text": "Sell"}},
                    Path("/tmp"),
                    {"session": {"device": "t"}},
                )
        self.assertEqual(holds, [40])
        self.assertEqual(F.struct.unpack("<IIddII", F.plan_tap(10, 20)[0])[1], 80)

    def test_quiet_display_taps_at_once(self):
        sell = node("Sell")
        out, settles, taps = self.tap(sell, [sell], age=1.5)
        self.assertEqual(
            settles, [F.FLOW_TAP_QUIET_MS]
        )  # only the usual settle after the tap (density-5 R3: the Go window)
        self.assertNotIn("ready", out)

    def test_recent_present_waits_then_taps_where_the_target_is_now(self):
        sell, moved = node("Sell"), node("Sell", f=(209, 600, 177, 56))
        out, settles, taps = self.tap(sell, [sell], age=0.05, later=[moved])
        self.assertEqual(settles[0], 250)  # the wait before the tap
        self.assertEqual(taps[0], (297.5, 628.0))
        self.assertTrue(out["ready"]["waited"])

    def test_unknown_present_record_waits(self):
        sell = node("Sell")
        out, settles, taps = self.tap(sell, [sell], age=None)
        self.assertEqual(settles[0], 250)

    def test_edit_menu_and_keyboard_never_wait(self):
        menu = node("Select All", cls="UILabel")
        out, settles, _ = self.tap(menu, [menu], age=0.01)
        self.assertEqual(settles, [F.FLOW_TAP_QUIET_MS])
        kb = node("5", i=3, cls="UIView", p=2)
        tree = [dict(node("", i=2, cls="UIKBKeyView"), vis=False), kb]
        out, settles, _ = self.tap(kb, tree, age=0.01)
        self.assertEqual(settles, [F.FLOW_TAP_QUIET_MS])


if __name__ == "__main__":
    unittest.main()
