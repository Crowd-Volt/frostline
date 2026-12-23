"""Which Python readers of the screen read on where a look had no more time (text_input.m, ax_tour_t): only those that look for something
that is there. Whoever compares two looks, counts in one or wants to know that something is gone gets a look from the top each time."""

import importlib.util
import os
import sys
import tempfile
import unittest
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


def node(i: int, label: str) -> dict[str, object]:
    return {
        "i": i,
        "p": -1,
        "cls": "UILabel",
        "label": label,
        "vis": True,
        "c": [60, 60 + 40 * i],
        "f": [40, 50 + 40 * i, 40, 20],
    }


class Screen:
    """A screen that needs three looks: a reader that searches goes on where its last look stopped, any other sees the top each time."""

    LOOKS = (("Home", "Loading"), ("Middle",), ("Save",))

    def __init__(self) -> None:
        self.extras: list[str] = []
        self.t = 1000.0
        self.at: dict[str, int] = {}

    def tree(
        self, _s: object, all_nodes: bool = False, extra: str = "", **_: object
    ) -> dict[str, object]:
        self.extras.append(extra)
        self.t += 2.0
        k = self.at.get(extra, 0) if extra else 0
        self.at[extra] = (k + 1) % len(self.LOOKS)
        marks = {"ax_budget_hit": True} if k < 2 else {}
        marks |= {"ax_rest": True} if k else {}
        nodes = [node(i, label) for i, label in enumerate(self.LOOKS[k])]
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
