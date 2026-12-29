"""lab 5 r5: a drive step states what it expects; when that does not happen the run stops with a named failure, a
screenshot and the tree (lab 3 ft2: a search result came later than a fixed wait and the take recorded nothing)."""

import importlib.util
import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_STATE", _state.name)
spec = importlib.util.spec_from_file_location("fl_expect", HERE / "frostline_core.py")
fl = importlib.util.module_from_spec(spec)
sys.argv = ["frostline"]
spec.loader.exec_module(fl)


def node(i, label):
    return {
        "i": i,
        "label": label,
        "vis": True,
        "c": [10, 10 + i],
        "f": [0, i, 20, 20],
        "cls": "V",
    }


class Device:
    """a fake screen: labels and the screen (r7: its activity count, one more prepared update per new look) that change at
    a set (host) time. Expectations never read pixels, except --expect-change's and the failure screenshot."""

    def __init__(self, scale=1):
        self.t, self.scale = 1000.0, scale
        self.labels, self.pixels = ["Home", "Search"], b"A"
        self.events = []  # (at host time, labels or None, pixels or None)
        self.run = scratch_dir(prefix="fl-expect-")

    def activity(self) -> dict[str, object]:
        if self.pixels != getattr(self, "_shown", None):
            self._shown, self._count = self.pixels, getattr(self, "_count", 0) + 1
        return {
            "count": self._count,
            "ns": 0,
            "box": (0, 200, 402, 400),
            "served": 0,
            "rasterized": 0,
        }

    def tick(self, d):
        self.t += d
        for ev in [e for e in self.events if e[0] <= self.t]:
            self.events.remove(ev)
            if ev[1] is not None:
                self.labels = ev[1]
            if ev[2] is not None:
                self.pixels = ev[2]

    def patches(self):
        return [
            mock.patch.object(fl, "live_session", return_value={"run": self.run}),
            mock.patch.object(fl, "session_time_scale", return_value=self.scale),
            mock.patch.object(fl.time, "time", lambda: self.t),
            mock.patch.object(fl.time, "sleep", self.tick),
            mock.patch.object(
                fl, "settle_frame", side_effect=lambda s: self.pixels * (402 * 874 * 4)
            ),
            mock.patch.object(
                fl,
                "get_tree",
                side_effect=lambda s, *a, **k: {
                    "nodes": [node(i, l) for i, l in enumerate(self.labels)]
                },
            ),
            mock.patch.object(
                fl, "screen_activity", side_effect=lambda s: self.activity()
            ),
            mock.patch.object(
                fl, "frame_bytes", side_effect=lambda s: self.pixels * 16
            ),
            mock.patch.object(fl, "content_sha", side_effect=lambda raw: raw[:1]),
            mock.patch.object(
                fl, "png_bytes", side_effect=lambda raw, **k: b"PNG" + raw[:1]
            ),
            mock.patch.object(fl, "fixture", return_value=None),
        ]


class Expectations(unittest.TestCase):
    def device(self, scale=1):
        d = Device(scale)
        for p in d.patches():
            p.start()
            self.addCleanup(p.stop)
        fl.DUR_ECHO.clear()
        return d

    def test_label_that_appears_late_is_waited_for_not_assumed(self):
        d = self.device()
        d.events.append(
            (d.t + 7.0, ["Home", "Factory Town"], b"B")
        )  # later than a "sleep 5" would have allowed
        r = (
            fl.Expect(
                {"run": d.run}, visible=["Factory Town"], timeout=20, step="search"
            )
            .arm()
            .check()
        )
        self.assertEqual(r["step"], "search")
        self.assertGreaterEqual(r["waited_app_ms"], 6900)
        self.assertLess(r["waited_app_ms"], 7700)

    def test_unmet_expectation_stops_with_name_screenshot_tree_and_what_is_on_screen(
        self,
    ):
        d = self.device()
        with self.assertRaises(fl.Fail) as e:
            fl.Expect(
                {"run": d.run}, visible=["Factory Town"], timeout=3, step="search"
            ).arm().check()
        f = e.exception
        self.assertEqual(f.kind, "expectation")
        self.assertEqual(fl.EXIT["expectation"], 16)
        self.assertEqual(
            fl.EXIT["not-navigated"], 15
        )  # canon4.37.5: two kinds never share an exit code
        self.assertIn("step 'search'", f.message)
        self.assertIn("expected 'Factory Town'", f.message)
        self.assertEqual(f.extra["unmet"], ["visible 'Factory Town'"])
        self.assertEqual(f.extra["visible"], ["Home", "Search"])
        self.assertTrue(Path(f.extra["screenshot"]).read_bytes().startswith(b"PNG"))
        self.assertEqual(
            [n["label"] for n in json.loads(Path(f.extra["tree"]).read_text())],
            ["Home", "Search"],
        )
        self.assertIn("search", Path(f.extra["screenshot"]).name)
        self.assertIn("expectation", fl.NEXT_BY_KIND)

    def test_an_unmet_expectation_says_what_it_wanted_the_closest_label_seen_and_the_screen(
        self,
    ) -> None:
        """friction 5: the message alone tells an agent what was expected, what was nearest to it, and what was on screen"""
        d = self.device()
        d.labels = ["Home", "Submit", "Cancel", "Spinner"]
        with self.assertRaises(fl.Fail) as failure:
            fl.Expect(
                {"run": d.run},
                visible=["Submit order", "Checkout"],
                gone=["Spinner"],
                timeout=2,
                step="save",
            ).arm().check()
        self.assertEqual(
            failure.exception.message,
            (
                "step 'save': expected 'Submit order' and 'Checkout' and 'Spinner' to go: 'Submit order' is not there, the screen says 'Submit'; "
                "the screen has nothing like 'Checkout'; 'Spinner' is still there. Waited 2 s. Screen shows: Home | Submit | Cancel | Spinner"
            ),
        )

    def test_the_closest_label_catches_a_near_spelling_and_the_screen_is_bounded(
        self,
    ) -> None:
        d = self.device()
        d.labels = ["Sign in", *(f"Row {i}" for i in range(12))]
        with self.assertRaises(fl.Fail) as failure:
            fl.Expect({"run": d.run}, visible=["Sign In!"], timeout=1).arm().check()
        message = failure.exception.message
        self.assertIn(
            "expected 'Sign In!', the screen says 'Sign in'. Waited 1 s.", message
        )
        self.assertIn(
            "Screen shows: Sign in | Row 0 | Row 1 | Row 2 | Row 3 | Row 4 | Row 5 | Row 6 (+5 more)",
            message,
        )

    def test_the_screen_line_caps_each_label_like_the_closest_labels(self) -> None:
        """#1624 review 5: one long label cannot flood the message"""
        d = self.device()
        d.labels = ["Home", "L" * 300]
        with self.assertRaises(fl.Fail) as failure:
            fl.Expect({"run": d.run}, visible=["Done"], timeout=1).arm().check()
        self.assertTrue(
            failure.exception.message.endswith("Screen shows: Home | " + "L" * 60)
        )

    def test_failure_includes_named_forward_down(self) -> None:
        d = self.device()
        with (
            mock.patch.object(
                fl,
                "forward_failure_indicators",
                return_value=["forward-down: metro.test"],
            ),
            self.assertRaises(fl.Fail) as failure,
        ):
            fl.Expect(
                {"run": d.run, "id": "s1"}, visible=["Done"], timeout=2
            ).arm().check()
        self.assertEqual(
            failure.exception.extra["forward_down"], ["forward-down: metro.test"]
        )
        self.assertIn("forward-down: metro.test", failure.exception.message)

    def test_failure_names_first_unmet_and_summarizes_last_tree(self) -> None:
        d = self.device()
        d.events.append((d.t + 1, ["Home", "Loading"], b"B"))
        with self.assertRaises(fl.Fail) as failure:
            fl.Expect(
                {"run": d.run}, visible=["Done", "Continue"], timeout=2
            ).arm().check()
        result = failure.exception.extra
        self.assertEqual(result["first_unmet"], "visible 'Done'")
        self.assertEqual(result["screen"]["labels"], ["Home", "Loading"])
        self.assertEqual(
            result["screen"]["diff"],
            {
                "added": ["Loading"],
                "removed": ["Search"],
                "changed": [],
            },
        )

    def test_failure_screen_uses_bounded_public_look_labels(self) -> None:
        d = self.device()
        screen = [
            dict(node(0, "secret value"), secure=True),
            dict(node(1, "offscreen text"), c=[5000, 5000]),
            node(2, "X" * 250),
            *(node(i, f"Label {i}") for i in range(3, 60)),
        ]
        with mock.patch.object(fl, "get_tree", return_value={"nodes": screen}):
            with self.assertRaises(fl.Fail) as failure:
                fl.Expect({"run": d.run}, visible=["Done"], timeout=0).arm().check()
        result = failure.exception.extra["screen"]
        self.assertIn("<secure field>", result["labels"])
        self.assertIn("X" * 120, result["labels"])
        self.assertNotIn("secret value", str(result))
        self.assertNotIn("offscreen text", str(result))
        self.assertEqual(len(result["labels"]), 40)

    def test_change_is_measured_from_before_the_action(self):
        d = self.device()
        e = fl.Expect({"run": d.run}, change=True, timeout=2, step="tap").arm()
        d.pixels = b"B"  # the action changed the screen at once, before check() starts
        self.assertEqual(e.check()["met"], ["the screen changes"])
        still = fl.Expect({"run": d.run}, change=True, timeout=2, step="dead-tap").arm()
        with self.assertRaises(fl.Fail) as x:
            still.check()
        self.assertEqual(x.exception.extra["unmet"], ["the screen changes"])

    def test_change_on_a_screen_that_was_already_moving_is_flagged(self):
        """the record's last damage is 10 ms old: moving. 200 ms old: no note. A screen that was still for a second is not watched
        before the action; one that moved since then is, for what moves in it (a caret's blink has pauses of half a second)."""
        for age, flagged, watched in (
            (0.01, True, True),
            (0.2, False, True),
            (None, False, True),
            (1.5, False, False),
        ):
            d = self.device()
            with (
                mock.patch.object(fl, "_last_present_age", return_value=age),
                mock.patch.object(fl.time, "monotonic", lambda d=d: d.t),
                mock.patch.object(fl.time, "sleep", side_effect=d.tick) as sleep,
            ):
                e = fl.Expect({"run": d.run}, change=True, timeout=2, step="tap").arm()
                self.assertEqual(sleep.called, watched, age)
            d.pixels = b"B"
            self.assertEqual(
                "already changing" in e.check().get("note", ""), flagged, age
            )

    def test_the_step_after_gone_is_read_as_it_stands(self) -> None:
        """a label may begin with a hyphen: the printed command says it so that the command line does not take it for an option"""
        for label in ("Total", "-5%", "--json", "- item", "it's"):
            step = fl.unread_next(label).said()
            for line in (step["next"], *step["or"]):
                read = fl.parser().parse_args(shlex.split(line)[1:])
                self.assertEqual(read.gone, [label], line)

    def test_gone_needs_the_whole_screen(self) -> None:
        """a label that was not seen may be in the part that was not read: not sure must not pass"""
        d = self.device()
        marks: dict[str, object] = {"ax_skipped": 1, "ax_slow": ["Shop.List"]}
        tree = {"nodes": [node(0, "Home")], **marks}
        part = "part of the app was not read: Shop.List answered too slowly"
        with mock.patch.object(fl, "get_tree", side_effect=lambda *a, **k: dict(tree)):
            with self.assertRaises(fl.Fail) as x:
                fl.Expect({"run": d.run}, gone=["Loading"], timeout=2).arm().check()
            self.assertEqual(
                x.exception.extra["unmet"], [f"gone 'Loading' (not proven: {part})"]
            )
            self.assertNotIn("still on screen", x.exception.message)
            self.assertIn("--gone Loading --timeout 40", x.exception.extra["next"])
            self.assertEqual(
                x.exception.extra["or"],
                ["frostline expect --gone Loading --allow-unread"],
            )
            with self.assertRaises(fl.Fail) as x:
                fl.Expect({"run": d.run}, gone=["Pay `id`"], timeout=1).arm().check()
            self.assertIn("--gone 'Pay `id`' --timeout", x.exception.extra["next"])
            with self.assertRaises(fl.Fail) as x:
                fl.Expect({"run": d.run}, visible=["Buy"], timeout=1).arm().check()
            self.assertIn(
                f"expected 'Buy', it was not found, and {part}.", x.exception.message
            )
            for mark in marks:
                tree.pop(mark)
            fl.Expect({"run": d.run}, gone=["Loading"], timeout=1).arm().check()

    def test_gone_and_navigated(self):
        d = self.device()
        d.events.append((d.t + 1.0, ["Event", "Buy", "Sell", "Tickets"], b"B"))
        r = (
            fl.Expect(
                {"run": d.run}, gone=["Search"], navigated=True, timeout=5, step="open"
            )
            .arm()
            .check()
        )
        self.assertEqual(len(r["met"]), 2)
        with self.assertRaises(fl.Fail) as x:  # the same labels: not another screen
            fl.Expect(
                {"run": d.run}, navigated=True, timeout=1, step="stay"
            ).arm().check()
        self.assertEqual(x.exception.extra["unmet"], ["another screen (navigated)"])

    def test_timeout_is_app_time_under_a_time_scale(self):
        d = self.device(scale=16)
        d.events.append(
            (d.t + 40.0, ["Done"], b"B")
        )  # 40 s on the host = 2.5 s for the app
        r = (
            fl.Expect({"run": d.run}, visible=["Done"], timeout=3, step="slow")
            .arm()
            .check()
        )
        self.assertAlmostEqual(r["waited_app_ms"], 2500, delta=60)
        self.assertAlmostEqual(r["waited_wall_ms"], 40000, delta=900)
        d2 = self.device(scale=16)
        with self.assertRaises(fl.Fail) as x:
            fl.Expect(
                {"run": d2.run}, visible=["Done"], timeout="wall:16s", step="short"
            ).arm().check()
        self.assertEqual(x.exception.extra["waited_app_ms"], 1000)
        self.assertEqual(x.exception.extra["time_scale"], 16)


if __name__ == "__main__":
    unittest.main()
