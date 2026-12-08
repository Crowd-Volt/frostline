"""`watch TARGET --during "STEP; STEP"`: the steps are screen commands, parsed as typed calls (SURFACE-V2: watch replaces take)."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import frostline_client_main as client  # noqa: E402
import frostline_code_mode as code  # noqa: E402
import frostline_run_verbs as verbs  # noqa: E402


class WatchSteps(unittest.TestCase):
    def test_steps_split_on_semicolons_outside_quotes(self) -> None:
        steps = verbs.watch_steps('tap "Sign; in"; wait Done --timeout 5 ; key return')
        self.assertEqual([step["name"] for step in steps], ["tap", "wait", "key"])
        self.assertEqual(steps[0]["args"]["pos"], ["Sign; in"])
        self.assertEqual(steps[1]["args"], {"pos": ["Done"], "flags": {"timeout": 5}})

    def test_steps_compile_to_typed_calls(self) -> None:
        calls = [
            verbs.watch_action(step)
            for step in verbs.watch_steps(
                "tap Save; wait Done --gone; wait --still --ms 300; swipe 1 2 3 4"
            )
        ]
        self.assertEqual(calls[0], 'd.tap({"label": "Save"},{})')
        self.assertEqual(calls[1], 'd.wait("Done",{"gone": true})')
        self.assertIn('d.wait({"still": true, "ms": 300})', calls[2])
        self.assertEqual(calls[3], "d.swipe(1.0, 2.0, 3.0, 4.0)")

    def test_gesture_and_finger_steps_compile_and_read_no_file(self) -> None:
        calls = [
            verbs.watch_action(step)
            for step in verbs.watch_steps(
                "gesture multitouch --plan-json '[[[0,1,1],[9,2,2]]]'; gesture rotate 200 400 -90 --distance 80 --ms 300;"
                "gesture pinch 200 400 2; swipe 1 2 3 4 --fingers 3"
            )
        ]
        self.assertEqual(
            calls,
            [
                'd.gesture({"kind": "multitouch", "plan": [[[0, 1, 1], [9, 2, 2]]]})',
                'd.gesture({"kind": "rotate", "center": {"x": 200.0, "y": 400.0}, "degrees": -90.0, "durationMs": 300, "distance": 80})',
                'd.gesture({"kind": "pinch", "center": {"x": 200.0, "y": 400.0}, "scale": 2.0})',
                'd.swipe({"x1": 1.0, "y1": 2.0, "x2": 3.0, "y2": 4.0, "fingers": 3})',
            ],
        )
        for text in (
            "gesture multitouch paths.json",
            "gesture multitouch -",
            "gesture hold 1 2",
        ):
            with self.assertRaises(ValueError, msg=text):
                verbs.watch_steps(text)

    def compile(self, text: str) -> list[str]:
        return [verbs.watch_action(step) for step in verbs.watch_steps(text)]

    def test_a_number_that_is_not_finite_is_refused_and_never_reaches_the_script(
        self,
    ) -> None:
        huge = "9" * 400
        for text in (
            "gesture rotate 200 400 90 --distance inf",
            "gesture rotate 200 400 90 --ms inf",
            "gesture rotate 200 400 inf",
            "gesture pinch nan 400 2",
            "gesture drag 1 2 3 4 --hold-ms nan",
            "wait Done --timeout 1e999",
            f"swipe 1 2 3 {huge}",
            "gesture multitouch --plan-json '[[[0,NaN,1],[10,2,2]]]'",
            "gesture multitouch --plan-json '[[[0,1,1],[10,Infinity,2]]]'",
            "gesture multitouch --plan-json '[[[0,1,1],[10,-1e999,2]]]'",
            f"""gesture multitouch --plan-json '{{"frame_ms": {huge}}}'""",
        ):
            with self.subTest(text=text[:80]), self.assertRaises(ValueError):
                self.compile(text)

    def test_an_inline_plan_is_capped_before_it_is_parsed(self) -> None:
        with self.assertRaisesRegex(ValueError, "over 32 KiB"):
            self.compile("gesture multitouch --plan-json '[" + "x" * 32768 + "'")

    def test_an_inline_plan_of_32_kib_is_taken(self) -> None:
        body = "[[[0,100,200],[50,110,200]]]"
        plan = body[:-1] + " " * (32 * 1024 - len(body)) + "]"
        self.compile("gesture multitouch --plan-json '" + plan + "'")

    def test_a_deeply_nested_plan_is_refused_without_a_recursion_error(self) -> None:
        for depth in (9, 900, 10000, 16000):
            with (
                self.subTest(depth=depth),
                self.assertRaisesRegex(ValueError, "nests too deeply"),
            ):
                self.compile(
                    "gesture multitouch --plan-json '" + "[" * depth + "]" * depth + "'"
                )

    def test_the_command_answers_a_bad_number_or_plan_as_usage(self) -> None:
        for step in (
            "gesture rotate 200 400 90 --distance inf",
            "gesture multitouch --plan-json '" + "[" * 10000 + "]" * 10000 + "'",
        ):
            out = io.StringIO()
            with self.subTest(step=step[:60]), redirect_stdout(out):
                code_ = client.watch_as_caller(["0,0,10,10", "--during", step], False)
            self.assertEqual((code_, json.loads(out.getvalue())["error"]), (2, "usage"))

    def test_a_gesture_step_takes_the_durations_watch_takes(self) -> None:
        for written, ms in (
            ("1.5s", 1500),
            ("300ms", 300),
            ("app:2s", 2000),
            ("450", 450),
        ):
            for gesture in ("rotate 200 400 90", "pinch 200 400 2"):
                with self.subTest(written=written, gesture=gesture):
                    self.assertIn(
                        f'"durationMs": {ms}',
                        self.compile(f"gesture {gesture} --ms {written}")[0],
                    )

    def test_an_inline_plan_is_an_argument_and_plan_file_is_a_file(self) -> None:
        plan = {"fingers": [[[t, 100, 100 + t] for t in range(0, 900, 16)]]}
        self.assertEqual(
            verbs.gesture_args({"kind": "multitouch", "planFile": "p.json"}),
            ("gesture-multitouch", {"pos": ["p.json"], "flags": {}}),
        )
        route, options = verbs.gesture_args({"kind": "multitouch", "plan": plan})
        self.assertEqual((route, options["pos"]), ("gesture-multitouch", []))
        _, argv = verbs.translate(route, options, Path("/nonexistent"), None, None)
        self.assertEqual(argv[:2], ["gesture", "multitouch"])
        self.assertTrue(argv[2].startswith('--plan-json={"fingers":'))
        shape = code.methods()["gesture"]["args"]
        self.assertIsNone(code.mismatch({"kind": "multitouch", "plan": plan}, shape))
        self.assertIsNone(
            code.mismatch({"kind": "multitouch", "plan": plan["fingers"]}, shape)
        )
        self.assertIsNone(
            code.mismatch({"kind": "multitouch", "planFile": "p.json"}, shape)
        )
        for plan_value in (3, "p.json"):
            self.assertIsNotNone(
                code.mismatch({"kind": "multitouch", "plan": plan_value}, shape)
            )
        types = (Path(__file__).resolve().parents[1] / "fl.d.ts").read_text()
        self.assertIn(
            "type GestureSample = { t: number; x: number; y: number }"
            " | [number, number, number];",
            types,
        )
        self.assertIn("type GestureFingers = GestureSample[][];", types)
        self.assertIn('{ kind: "multitouch"; plan: GesturePlan;', types)
        self.assertIn('{ kind: "multitouch"; planFile: string;', types)

    def test_a_watch_step_takes_object_samples(self) -> None:
        plan = '[[{"t":0,"x":1,"y":1},[9,2,2]]]'
        [call] = self.compile(f"gesture multitouch --plan-json '{plan}'")
        self.assertIn('{"t": 0, "x": 1, "y": 1}, [9, 2, 2]', call)

    def test_a_step_that_would_change_the_session_is_refused(self) -> None:
        for text in (
            "up Notes",
            "down",
            "relaunch",
            "record out",
            "take out",
            "tap Save; down",
        ):
            with self.assertRaises(ValueError, msg=text):
                verbs.watch_steps(text)

    def test_the_step_count_and_options_are_bounded(self) -> None:
        with self.assertRaises(ValueError):
            verbs.watch_steps("; ".join(["key return"] * 13))
        with self.assertRaises(ValueError):
            verbs.watch_steps("")
        with self.assertRaises(ValueError):
            verbs.watch_steps("tap Save --device other")


if __name__ == "__main__":
    unittest.main()
