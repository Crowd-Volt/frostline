"""`waitToSettleTimeoutMs` of a swipe and of scrollUntilVisible: how long the step waits at most for the screen to come to rest"""

import unittest
from unittest import mock

from test_flow_maestro import F

PHONE = {"device": "one"}


class SettleLimit(unittest.TestCase):
    def waited(self, arg: dict) -> float:
        """the limit that a swipe with ARG gives to the settle after it"""
        step = {"cmd": "swipe", "arg": {"direction": "UP", **arg}}
        with (
            mock.patch.object(F, "flow_swipe", return_value=[0, 0, 0, 0]),
            mock.patch.object(F, "flow_settle", return_value=True) as settle,
        ):
            F._flow_step(PHONE, step, None, {"session": PHONE})
        return settle.call_args.kwargs["timeout"]

    def test_as_long_as_the_flow_says(self) -> None:
        self.assertEqual(self.waited({"waitToSettleTimeoutMs": 50}), 0.05)
        self.assertEqual(self.waited({"waitToSettleTimeoutMs": "7000"}), 7.0)

    def test_as_before_without_it_and_never_longer_than_in_maestro(self) -> None:
        self.assertEqual(self.waited({}), 3.0)
        self.assertEqual(self.waited({"waitToSettleTimeoutMs": 90_000}), 30.0)

    def test_a_scroll_keeps_to_it_after_every_swipe(self) -> None:
        arg = {"element": {"text": "Last"}, "waitToSettleTimeoutMs": 300}
        there = {"label": "Last", "f": [0, 100, 50, 20], "c": [25, 110]}
        with (
            mock.patch.object(F, "screen_size", return_value=(400, 800)),
            mock.patch.object(F, "flow_swipe"),
            mock.patch.object(F, "flow_pass", side_effect=[([], ""), ([there], "")]),
            mock.patch.object(F, "flow_settle") as settle,
        ):
            step = {"cmd": "scrollUntilVisible", "arg": arg}
            F._flow_step(PHONE, step, None, {"session": PHONE})
        self.assertEqual(settle.call_args.args[2], 0.3)

    def test_a_wrong_value_is_refused_before_the_flow_runs(self) -> None:
        for value in ("soon", -5, True, 1.5):
            with self.subTest(value), self.assertRaises(F.StepFailed):
                F.settle_limit({"waitToSettleTimeoutMs": value}, 3.0)


if __name__ == "__main__":
    unittest.main()
