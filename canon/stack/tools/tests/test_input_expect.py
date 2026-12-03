"""REVIEW-1764: `swipe` and `key` are Go and keep --expect-* (judged in Go: service/verbs/observe/around.go). What is Python
here: Code Mode's typed `expect` on d.key and a drag, and the help that must not list what the two verbs refuse."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_expect import fl


class CodeModeKeepsExpect(unittest.TestCase):
    """REVIEW-1764's probe: `expect` on d.key and on a drag is accepted, and reaches the CLI as the --expect-* options the
    Go verbs read."""

    def test_d_key_and_a_drag_take_expect(self) -> None:
        import frostline_run as R
        import frostline_run_verbs as V

        key = {"name": "return", "expect": {"visible": "Results"}}
        drag = {
            "kind": "drag",
            "fromPoint": {"x": 1, "y": 2},
            "to": {"x": 3, "y": 4},
            "expect": {"visible": "X"},
        }
        specs = R.CODE.methods()
        self.assertIsNone(R.CODE.mismatch(key, specs["key"]["args"]))
        self.assertIsNone(R.CODE.mismatch(drag, specs["gesture"]["args"]))
        broker = object.__new__(R.Broker)  # the typed adapter reads no broker state
        adapted = broker._typed_direct(specs["key"], dict(key))
        assert adapted is not None
        op, args, _, flags = adapted
        self.assertEqual((op, args), ("key", {"name": "return"}))
        self.assertEqual(
            R._with_expect(["key", "return"], flags),
            ["key", "--expect-visible=Results", "return"],
        )
        route, options = V.gesture_args(drag)
        _, argv = V.translate(
            route, V.normalized(route, options, admin=True), Path("."), None, "d"
        )
        self.assertEqual(
            argv,
            [
                "gesture",
                "drag",
                "1",
                "2",
                "3",
                "4",
                "--expect-visible=X",
                "--hold-ms=1000",
            ],
        )


class RefusedFlagsAreNotAdvertised(unittest.TestCase):
    """REVIEW-1764 S2: help and help --json do not list what swipe and key refuse."""

    REFUSED = {
        "--only",
        "--verify-settle",
        "--surprise-key",
        "--surprise-config",
        "--keep-target",
    }

    def test_help_and_help_json_list_expect_but_none_of_the_refused(self) -> None:
        import frostline_cliux as CU

        parser = fl.parser()
        for verb in ("swipe", "key"):
            listed = {
                flag
                for v in CU.help_json(parser, only=verb)["verbs"]
                for a in v["args"]
                for flag in a.get("flags", ())
            }
            text = CU.public_verbs(parser)[verb].format_help()
            self.assertEqual(listed & self.REFUSED, set(), verb)
            self.assertEqual({f for f in self.REFUSED if f in text}, set(), verb)
            self.assertLessEqual({"--expect-visible", "--expect-timeout"}, listed, verb)
            self.assertEqual(
                {
                    "--expect-change",
                    "--expect-gone",
                    "--expect-navigated",
                    "--expect-contains",
                }
                & listed,
                set(),
                verb,
            )
        listed = {
            flag
            for v in CU.help_json(parser, only="tap")["verbs"]
            for a in v["args"]
            for flag in a.get("flags", ())
        }
        self.assertLessEqual(
            {"--only", "--step", "--strict"}, listed
        )  # tap still takes them


if __name__ == "__main__":
    unittest.main()
