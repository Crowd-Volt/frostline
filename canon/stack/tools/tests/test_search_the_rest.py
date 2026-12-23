"""Which Python readers of the screen read on where a look had no more time (text_input.m, ax_tour_t): only those that look for something
that is there. Whoever compares two looks, counts in one or wants to know that something is gone gets a look from the top each time."""

import importlib.util
import os
import sys
import tempfile
import unittest
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_STATE", _state.name)
spec = importlib.util.spec_from_file_location("fl_rest", HERE / "frostline_core.py")
assert spec and spec.loader
F = importlib.util.module_from_spec(spec)
sys.argv = ["frostline"]
spec.loader.exec_module(F)


def node(i: int, label: str, lower: int = 0) -> dict[str, object]:
    return {
        "i": i,
        "p": -1,
        "cls": "UILabel",
        "label": label,
        "vis": True,
        "c": [60, 60 + 40 * i + lower],
        "f": [40, 50 + 40 * i + lower, 40, 20],
    }


class Screen:
    """A screen that needs three looks: a reader that searches goes on where its last look stopped, any other sees the top each time."""

    looks: tuple[tuple[str, ...], ...] = (("Home", "Loading"), ("Middle",), ("Save",))
    lower = 0  # how far everything stands below its place
    end = 3  # looks until the end of the screen
    rests = True  # False: an observer that knows no search
    fails = 99  # the read that gets no answer

    def __init__(self) -> None:
        self.extras: list[str] = []
        self.t = 1000.0
        self.at: dict[str, int] = {}

    def tree(
        self, _s: object, all_nodes: bool = False, extra: str = "", **_: object
    ) -> dict[str, object]:
        self.extras.append(extra)
        if len(self.extras) > self.fails:
            raise F.Fail("timeout", "no answer", text_cmd=1)
        self.t += 2.0
        k = self.at.get(extra, 0) if extra and self.rests else 0
        self.at[extra] = (k + 1) % self.end
        marks = {"ax_budget_hit": True} if k < self.end - 1 else {}
        marks |= {"ax_rest": True} if k else {}
        shown = self.looks[k] if k < len(self.looks) else ()
        nodes = [node(i, label, self.lower) for i, label in enumerate(shown)]
        return {"status": "ok", "run_ms": 2000, "nodes": nodes, **marks}

    def sleep(self, seconds: float) -> None:
        self.t += seconds

    def patched(self) -> AbstractContextManager[object]:
        return mock.patch.multiple(
            F,
            get_tree=self.tree,
            present_count=lambda *a, **k: None,
            session_time_scale=lambda s: 1,
            hit_annotate=lambda *a: None,
            flow_visible_hits=lambda s, nodes, sel: (F.flow_matches(nodes, sel), nodes),
            flow_wait_detail=lambda *a: None,
            time=mock.Mock(
                time=lambda: self.t,
                monotonic=lambda: self.t,
                time_ns=lambda: int(self.t * 1e9),
                sleep=self.sleep,
            ),
        )

    def searched(self) -> bool:
        """every read had the same number; or none had one"""
        assert len(set(self.extras)) == 1, self.extras
        return self.extras[0].startswith(" on=") and int(self.extras[0][4:]) > 0


class Flows(unittest.TestCase):
    def step(self, **step: object) -> tuple[Screen, Any, str | None]:
        ((cmd, arg),) = step.items()
        screen = Screen()
        with screen.patched():
            try:
                return (
                    screen,
                    F._flow_step(
                        {}, {"cmd": cmd, "arg": arg}, None, {"session": {"id": "x"}}
                    ),
                    None,
                )
            except F.StepFailed as failed:
                return screen, None, str(failed)

    def test_a_step_that_wants_a_label_reads_the_whole_screen(self) -> None:
        for step in (
            {"assertVisible": {"text": "Save"}},
            {"extendedWaitUntil": {"visible": {"text": "Save"}, "timeout": 20000}},
        ):
            screen, done, failed = self.step(**step)
            self.assertTrue(screen.searched() and done, (step, failed))
            self.assertEqual(len(screen.extras), 3)

    def test_a_step_that_counts_or_wants_it_gone_does_not_search(self) -> None:
        for step in (
            {"assertVisible": {"text": "Save", "index": 0}},
            {"extendedWaitUntil": {"notVisible": {"text": "Save"}, "timeout": 9000}},
            {"assertNotVisible": {"text": "Save"}},
        ):
            screen, done, failed = self.step(**step)
            self.assertIsNone(done, step)
            self.assertIsNotNone(failed)
            self.assertFalse(screen.searched(), step)

    def test_a_step_that_compares_two_reads_does_not_search(self) -> None:
        """after a lazy tap an answer counts only when the next read gives it again"""
        screen = Screen()
        settle = {"_pending_settle": (0, 0, None, None)}
        step = {"cmd": "assertVisible", "arg": {"text": "Home"}}
        with screen.patched():
            F._flow_step({}, step, None, settle | {"session": {"id": "x"}})
        self.assertEqual(screen.extras, ["", ""])

    def test_the_target_of_a_tap(self) -> None:
        for sel, searches in (
            ({"text": "Save"}, True),
            ({"text": "Save", "index": 0}, False),
        ):
            screen = Screen()
            with screen.patched():
                found, _ = F.flow_find({}, sel, 9)
            self.assertEqual(
                (bool(found), screen.searched()), (searches, searches), sel
            )

    def test_what_is_visible_is_said_of_a_look_from_the_top(self) -> None:
        screen = Screen()
        with screen.patched():
            found, nodes = F.flow_find({}, {"text": "Nope"}, 7)
        self.assertIsNone(found)
        self.assertEqual([n["label"] for n in nodes], ["Home", "Loading"])


class Watch:
    """the display presented nothing after the tap"""

    def __init__(self, *_: object, **__: object) -> None:
        self.base, self.changed, self.restarts, self.size = 1, False, 0, (402, 874)

    def feed(self, *_: object) -> "Watch":
        return self


class Taps(unittest.TestCase):
    """tapOn: the target may stand in the part that one look had no time for"""

    def tap(
        self, label: str, waited: bool, then: Callable[[Screen], None], **state: object
    ) -> tuple[list[tuple[float, float]], Any, Screen]:
        """THEN happens to the screen while it settles"""
        screen, sent = Screen(), list[tuple[float, float]]()

        def ready(*_: object, **how: object) -> dict[str, object]:
            then(screen)
            own_box = how.get("region") is not None
            return {"waited": waited or own_box, "quiet": True, "moving": False}

        with (
            screen.patched(),
            mock.patch.multiple(
                F,
                _ready_to_tap=ready,
                flow_lazy_tap_on=lambda state: bool(state["lazy"]),
                _pay_pending_settle=lambda *a: None,
                _pixel_seed=lambda *a: None,
                _settle_after_flow_tap=lambda *a, **k: True,
                send_plan=lambda s, plan, **k: sent.append(plan),
                plan_tap=lambda x, y, **k: (x, y),
                flow_field_already_focused=lambda *a: False,
                _app_cpu_wait=lambda s: None,
                _wait_while_starved=lambda *a: None,
                screen_size=lambda *a, **k: (402, 874),
                screen_activity=lambda s: None,
                _ui_generation=lambda s: 5,
                _target_region=lambda s, nd: (0, 0, 9, 9),
            ),
            mock.patch.object(F.DEMAND, "ActivityWatch", Watch),
        ):
            step = {"cmd": "tapOn", "arg": {"text": label}}
            try:
                out = F._flow_step(
                    {}, step, None, {"session": {"id": "x"}, "lazy": False} | state
                )
            except F.StepFailed as failed:
                out = str(failed)
        return sent, out, screen

    def test_a_tap_follows_its_target(self) -> None:
        def down(screen: Screen) -> None:
            screen.lower = 300

        for label, y in (("Home", 360), ("Save", 360)):
            sent, out, _ = self.tap(label, True, down)
            self.assertEqual(sent[0][1], y, out)

    def test_an_old_place_is_never_tapped(self) -> None:
        def gone(screen: Screen) -> None:
            screen.looks = (("Home", "Loading"), ("Middle",), ("Other",))

        for label, waited, state in (
            ("Save", True, {}),
            # a tap before it has not settled yet: only the target's own box is watched, and there it is not found again
            ("Save", False, {"_pending_settle": (5, 0, None, None), "lazy": True}),
        ):
            sent, out, _ = self.tap(label, waited, gone, **state)
            self.assertEqual(sent, [], out)
            self.assertIn("was not found again", out)

    def test_a_tap_that_changed_nothing_is_sent_again(self) -> None:
        for label in ("Home", "Save"):
            sent, out, _ = self.tap(label, False, lambda screen: None)
            self.assertEqual((len(sent), out.get("retried")), (2, True), label)

    def test_a_search_ends(self) -> None:
        """at the end of its time it reads the rest of the screen, and nothing more"""
        never = [mock.patch.object(Screen, "end", 99)]
        for name, patches, most in (
            ("the end of the screen", [], 3),
            ("a screen without an end", never, 6),
            (
                "an observer that begins at the top",
                [mock.patch.object(Screen, "rests", False)],
                2,
            ),
            ("a rest that cannot be read", [mock.patch.object(Screen, "fails", 1)], 2),
        ):
            with self.subTest(name):
                screen = Screen()
                for patch in patches:
                    patch.start()
                try:
                    with screen.patched():
                        found, nodes = F.flow_find({}, {"text": "Nope"}, 0)
                finally:
                    for patch in patches:
                        patch.stop()
                self.assertIsNone(found)
                self.assertEqual([n["label"] for n in nodes], ["Home", "Loading"])
                self.assertGreater(len(screen.extras), 1)
                self.assertLessEqual(len(screen.extras), most)


class Slow(Screen):
    """A screen of one look, of which a slow part is left out: for GONE looks, then it is there."""

    looks = (("Home",),)
    end = 1
    gone = 99

    def tree(
        self, _s: object, all_nodes: bool = False, extra: str = "", **more: object
    ) -> dict[str, object]:
        reply = super().tree(_s, all_nodes, extra, **more)
        if len(self.extras) <= self.gone:
            return reply | {"ax_skipped": 1, "ax_slow": ["Shop.Map"]}
        return reply | {"nodes": [node(0, "Home"), node(1, "Map")]}


class Conditions(unittest.TestCase):
    """runFlow when: what a part that was not read may hide decides nothing"""

    def when(self, screen: Screen, **when: object) -> tuple[bool, str | None]:
        env = mock.Mock(secret_values=list)
        with (
            screen.patched(),
            mock.patch.object(F.MAE, "substitute", lambda value, *a: value),
        ):
            return F._flow_when({"id": "x"}, when, env, {})

    def test_visible_reads_on_to_the_end_of_the_screen(self) -> None:
        self.assertEqual(self.when(Screen(), visible={"text": "Save"}), (True, None))
        self.assertEqual(
            self.when(Screen(), visible={"text": "Nope"}),
            (False, "visible {'text': 'Nope'}"),
        )
        holds, why = self.when(Slow(), visible={"text": "Nope"})
        self.assertFalse(holds)
        self.assertIn("but part of the app was not read: Shop.Map", str(why))

    def test_a_screen_without_an_end_is_not_read_for_ever(self) -> None:
        screen = Screen()
        screen.looks, screen.end = (("Home",),) * 50, 50
        holds, why = self.when(screen, visible={"text": "Nope"})
        self.assertFalse(holds)
        self.assertIn("no time for all of it", str(why))
        self.assertLessEqual(len(screen.extras), 7)  # 10 s of looks that take 2 s

    def test_not_visible_needs_the_whole_screen(self) -> None:
        for screen, says in ((Screen(), "no time for all of it"), (Slow(), "Shop.Map")):
            with self.assertRaises(F.StepFailed) as failed:
                self.when(screen, notVisible={"text": "Save"})
            self.assertIn("cannot say that", str(failed.exception))
            self.assertIn(says, str(failed.exception))
            self.assertEqual(
                self.when(
                    type(screen)(), notVisible={"text": "Save"}, allowUnread=True
                ),
                (True, None),
            )

    def test_not_visible_waits_for_a_part_that_comes_back(self) -> None:
        for label, holds in (("Map", False), ("Nope", True)):
            screen = Slow()
            screen.gone = 3
            self.assertEqual(self.when(screen, notVisible={"text": label})[0], holds)

    def test_a_whole_screen_is_answered_as_ever(self) -> None:
        screen = Slow()
        screen.gone = 0
        self.assertEqual(self.when(screen, notVisible={"text": "Nope"}), (True, None))
        self.assertEqual(len(screen.extras), 1)

    def test_allow_unread_is_no_condition_of_its_own(self) -> None:
        wrong: list[dict[str, object]] = [
            {},
            {"allowUnread": True},
            {"visible": "A", "unread": True},
        ]
        for when in wrong:
            with self.assertRaises(F.FlowSpecError):
                self.parsed(when)
        self.parsed({"notVisible": "A", "allowUnread": True})

    def parsed(self, when: dict[str, object]) -> None:
        step = {"runFlow": {"when": when, "commands": [{"tapOn": "B"}]}}
        F.flow_parse(
            [step],
            Path("/x/flow.yaml"),
            [],
            {},
            {"files": 0, "commands": F.collections.Counter()},
            {},
        )


class Scrolls(unittest.TestCase):
    """scrollUntilVisible: a swipe takes away what was not read yet"""

    def scroll(self, screen: Screen, label: str) -> tuple[list[str], Any]:
        swipes = list[str]()
        step = {"cmd": "scrollUntilVisible", "arg": {"element": {"text": label}}}
        with (
            screen.patched(),
            mock.patch.multiple(
                F,
                screen_size=lambda *a, **k: (402, 874),
                flow_swipe=lambda s, way, ms: swipes.append(way),
                flow_settle=lambda *a, **k: True,
            ),
        ):
            try:
                return swipes, F._flow_step({}, step, None, {"session": {"id": "x"}})
            except F.StepFailed as failed:
                return swipes, str(failed)

    def test_the_rest_of_the_screen_is_read_before_a_swipe(self) -> None:
        swipes, out = self.scroll(Screen(), "Save")
        self.assertEqual((swipes, out["swipes"]), ([], 0))

    def test_a_screen_without_an_end_holds_no_swipe_back(self) -> None:
        screen = Screen()
        screen.looks, screen.end = (("Home",),) * 50, 50
        with screen.patched():
            hits, unread = F.flow_pass({"id": "x"}, {"text": "Nope"})
        self.assertEqual(hits, [])
        self.assertIn("no time for all of it", unread)
        self.assertLessEqual(len(screen.extras), 6)  # 10 s of looks that take 2 s

    def test_what_may_have_been_passed_is_said(self) -> None:
        swipes, out = self.scroll(Slow(), "Nope")
        self.assertGreater(len(swipes), 1)
        self.assertIn(
            "it may have been passed: part of the app was not read: Shop.Map", out
        )
        swipes, out = self.scroll(Screen(), "Nope")
        self.assertGreater(len(swipes), 0)
        self.assertNotIn("passed", out)


class FromTheEnd(unittest.TestCase):
    def test_the_last_match_needs_the_whole_screen(self) -> None:
        for screen, index, found in (
            (Screen(), -1, False),
            (Screen(), 0, True),
            (Slow(), -1, False),
        ):
            with screen.patched():
                node_, _ = F.flow_find({}, {"text": "Home", "index": index}, 3)
            self.assertEqual(node_ is not None, found, index)
        whole = Slow()
        whole.gone = 0
        with whole.patched():
            for index, found in ((-1, True), (-2, False), (1, False)):
                node_, _ = F.flow_find({}, {"text": "Home", "index": index}, 3)
                self.assertEqual(node_ is not None, found, index)


class Expect(unittest.TestCase):
    def check(
        self, visible: list[str], gone: list[str], navigated: bool = False
    ) -> tuple[Screen, Any, mock.Mock]:
        screen = Screen()
        e = F.Expect.__new__(F.Expect)
        e.s, e.visible, e.gone, e.pixels = {}, visible, gone, []
        e.change, e.navigated, e.contains, e.busy = False, navigated, False, False
        e.timeout, e.n, e.step, e.base_nodes, e.base_sha = 9, 1, "x", None, None
        e.size, e.ignore_motion = (402, 874), None
        said = mock.Mock(side_effect=lambda nodes: {})
        with screen.patched(), mock.patch.object(e, "_evidence", said, create=True):
            try:
                return screen, bool(e.check()), said
            except F.Fail as failed:
                return screen, failed, said

    def test_a_label_that_should_be_there_is_searched(self) -> None:
        screen, met, _ = self.check(["Save"], [])
        self.assertTrue(screen.searched())
        self.assertIs(met, True)

    def test_what_is_wanted_together_must_be_in_one_look(self) -> None:
        screen, met, _ = self.check(["Home", "Save"], [])
        self.assertFalse(screen.searched())
        self.assertIsInstance(met, F.Fail)
        self.assertIn("not read", str(met))
        screen, met, _ = self.check(["Home", "Loading"], [])
        self.assertIs(met, True)

    def test_a_whole_pass_leaves_nothing_unread(self) -> None:
        """a label that a whole pass over the screen did not show is not there; that a look was a rest says nothing about it"""
        screen, failed, _ = self.check(["Nope"], [])
        self.assertEqual(len(screen.extras), 3)
        self.assertNotIn("not read", str(failed))

    def test_what_is_said_of_the_screen_is_said_of_the_top(self) -> None:
        _, failed, said = self.check(["Nope"], [])
        self.assertEqual(failed.extra["unmet"], ["visible 'Nope'"])
        self.assertEqual(
            [n["label"] for n in said.call_args.args[0]], ["Home", "Loading"]
        )

    def test_gone_and_navigated_need_a_look_from_the_top(self) -> None:
        for visible, gone in (([], ["Save"]), (["Save"], ["Nope"])):
            screen, met, _ = self.check(visible, gone)
            self.assertFalse(screen.searched())
            self.assertIsNot(met, True)
        with mock.patch.object(F, "nav_changed", lambda *a, **k: False):
            screen, met, _ = self.check(["Save"], [], navigated=True)
        self.assertFalse(screen.searched())
        self.assertIsNot(met, True)


class Polling(unittest.TestCase):
    def test_the_app_has_as_long_for_itself_as_a_look_took(self) -> None:
        now, shown = [0.0], [0]

        def look() -> dict[str, object]:
            now[0] += 3.0
            return {"run_ms": 3000, "nodes": []}

        def sleep(seconds: float) -> None:
            now[0] += seconds

        def new_picture() -> int:
            shown[0] += 1
            return shown[0]

        # without a record of what the display presented, with a still screen, and with one that changes all the time
        for count in (lambda: None, lambda: 7, new_picture):
            wait = F.TreeWait({}, 0.3, look, count, lambda: now[0], sleep)
            began = now[0]
            while now[0] - began < 60:
                wait.read()
                wait.pause()
            self.assertIn(wait.reads, (10, 11))

    def test_the_rest_of_a_still_screen_is_read_at_once(self) -> None:
        """it is there to be read: a search does not wait for a new picture"""
        cut = {"run_ms": 30, "nodes": [], "ax_budget_hit": True}
        for search, seconds in ((True, 0.5), (False, 2.0)):
            now = [0.0]

            def sleep(seconds: float, now: list[float] = now) -> None:
                now[0] += seconds

            wait = F.TreeWait(
                {},
                0.3,
                lambda: cut,
                lambda: 7,
                lambda now=now: now[0],
                sleep,
                search=search,
            )
            while wait.reads < 2:
                wait.read()
                wait.pause()
            self.assertAlmostEqual(now[0], seconds, delta=0.12)

    def test_a_check_after_a_step_leaves_the_app_as_long(self) -> None:
        screen, met, _ = Expect().check(["Nope"], [])
        self.assertIsInstance(met, F.Fail)
        self.assertLessEqual(len(screen.extras) * 4.0, screen.t - 1000 + 2)

    def test_the_number_of_a_search_says_when_it_began(self) -> None:
        """as Go's readerNumber, so that the phone can tell which of two commands is the younger one"""
        for ns, number in (
            (1_798_000_000_000_000_000, 179_800_000_000_000 % (1 << 31)),
            (1_798_000_007_201_000_000, 179_800_000_720_100 % (1 << 31)),
            ((1 << 31) * 10_000, 1),
        ):
            with mock.patch.object(F, "time", mock.Mock(time_ns=lambda ns=ns: ns)):
                self.assertEqual(F.search_word(), f" on={number}")


if __name__ == "__main__":
    unittest.main()
