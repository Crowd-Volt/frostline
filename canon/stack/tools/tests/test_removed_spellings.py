"""Surface purge: every removed verb or flag answers with the command that does its job now, and the commands that took over
`double-tap` and `hold` work as a team member types them: they send the same injector plans the removed verbs sent.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_removed_spellings"""

import argparse
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TOOLS), str(Path(__file__).resolve().parent)]
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_cliux as CU  # noqa: E402
import frostline_run_verbs as VERBS  # noqa: E402
import frostline_serve as FS  # noqa: E402
from frostline_commands import input as command_input  # noqa: E402
from frostline_commands import tap  # noqa: E402
from test_read_route_matrix import Base, run_cli  # noqa: E402

REMOVED = (
    (["use", "d2"], "--device NAME"),
    (["session", "start"], "export FROSTLINE_DEVICE=NAME"),
    (["explore", "Wikipedia"], "frostline run check.ts"),
    (["strip", "/tmp/take"], "frostline record DIR --seconds N --strip"),
    (["capture", "/tmp/clip"], "frostline record DIR --seconds N --video"),
    (["locate", "the past tab"], "frostline look --only buttons"),
    (["tap", "--locate", "past"], "frostline tap REF"),
    (["type", "--locate=user", "alice"], "frostline look --only buttons"),
    (["wait-home"], "frostline wait --for first-ui"),
    (["do", "steps.json"], "frostline flow FILE.yaml"),
    (["double-tap", "201", "437"], "frostline tap X Y --count 2"),
    (["hold", "105", "165"], "frostline swipe X1 Y1 X2 Y2 MS --hold MS"),
    (["recipe", "save"], "frostline flow FILE"),
)
REPLACEMENTS = (
    ["tap", "201", "437", "--count", "2"],
    ["tap", "105", "165", "--hold", "20000"],
    ["swipe", "105", "165", "186", "110", "500", "--hold", "300ms", "--after", "15s"],
)


class Pointers(Base):
    def test_a_member_typing_a_removed_spelling_is_told_what_to_run(self) -> None:
        for argv, now in REMOVED:
            with self.subTest(argv=argv):
                _, reply, text = run_cli(argv, self.state, "flalice")
                self.assertEqual(reply.get("error"), "removed", text[-300:])
                self.assertIn(now, reply.get("message", ""))

    def test_text_to_type_is_not_read_as_a_removed_flag(self) -> None:
        self.assertIsNone(CU.removed_box_command(["type", "--", "--locate"]))

    def test_the_go_front_answers_with_the_same_lines(self) -> None:
        go = (TOOLS.parents[1] / "go/cmd/frostline/refusals.go").read_text()
        for verb, line in CU.REPLACED.items():
            with self.subTest(verb=verb):
                self.assertIn(f'"{verb}":', go)
                self.assertIn(line, go)

    def test_the_shipped_removed_list_names_only_removed_verbs(self) -> None:
        listed = json.loads((TOOLS / "removed_verbs.json").read_text())["verbs"]
        catalog = json.loads((TOOLS / "verbs.json").read_text())["verbs"]
        self.assertTrue(listed)
        for verb, row in listed.items():
            with self.subTest(verb=verb):
                self.assertNotIn(verb, catalog)
                self.assertIn(verb, CU.REPLACED)
                self.assertIsInstance(row["pr"], int)
                self.assertTrue(row["ruling"].strip())
        kit = (TOOLS.parent / "kit/make_kit412.py").read_text()
        self.assertIn("'removed_verbs.json'", kit)

    def test_a_member_runs_the_replacements(self) -> None:
        for argv in REPLACEMENTS:
            with self.subTest(argv=argv):
                _, reply, text = run_cli(
                    ["--device", "flalice"] + argv, self.state, "flalice"
                )
                self.assertNotIn(
                    reply.get("error"), ("usage", "removed", "permission"), text[-300:]
                )

    def test_a_laptop_drive_token_may_send_the_replacements(self) -> None:
        rec = {"name": "u", "scopes": ["drive"], "devices": ["d1"], "hash": "h"}
        for argv in REPLACEMENTS:
            with self.subTest(argv=argv):
                sent = FS.checked_argv(rec, argv)
                self.assertEqual(sent[0], argv[0], sent)


def fake_host() -> mock.Mock:
    host = mock.Mock()
    host.screen_size.return_value = (402, 874)
    host.scene_orientation.return_value = 1
    host.interface_size.return_value = (402, 874)
    host.action_point.side_effect = lambda session, a, verb: (a.x, a.y, {})
    host.to_display.side_effect = lambda o, x, y, size=None: (x, y)
    host.step.side_effect = lambda kind, x=0.0, y=0.0, delay=0, **kw: (
        kind,
        x,
        y,
        delay,
    )
    host.STEP_DOWN, host.STEP_UP = "down", "up"
    host.send_plan.return_value = (7, {"status": "done"})
    host.FRAME.plan_done.return_value = True
    host.FRAME.frame_step_hold.return_value = False
    host.session_time_scale.return_value = 1
    host.tap_shadow = None
    host.parse_ms.side_effect = lambda value, what: int(str(value).removesuffix("ms"))
    host.plan_multitouch_fit.side_effect = lambda paths, frame_ms, size=None: (
        paths,
        frame_ms,
    )
    host._frames.return_value = 3
    return host


class SamePlans(unittest.TestCase):
    def test_count_2_is_one_plan_of_two_taps_with_the_old_timing(self) -> None:
        host = fake_host()
        result = tap.run(tap.TapArgs(x=201.0, y=437.0, count=2), host)
        plan = host.send_plan.call_args.args[1]
        self.assertEqual(
            plan,
            [
                ("down", 201.0, 437.0, 40),
                ("up", 201.0, 437.0, 90),
                ("down", 201.0, 437.0, 40),
                ("up", 201.0, 437.0, 0),
            ],
        )
        self.assertEqual((result["ok"], result["count"]), (True, 2))
        host._control_socket_call.assert_not_called()
        host.reset_mock()
        tap.run(tap.TapArgs(x=1.0, y=2.0, count=2, gap=150, hold=60), host)
        self.assertEqual(
            [step[3] for step in host.send_plan.call_args.args[1]], [60, 150, 60, 0]
        )

    def test_count_and_gap_refuse_what_they_cannot_do(self) -> None:
        host = fake_host()
        host.Fail = type(
            "Fail",
            (Exception,),
            {"__init__": lambda self, kind, message: Exception.__init__(self, message)},
        )
        for args, why in (
            (tap.TapArgs(text="Save", count=2), "not --text"),
            (tap.TapArgs(x=1.0, y=2.0, gap=90), "--gap goes"),
        ):
            with self.subTest(why=why), self.assertRaisesRegex(host.Fail, why):
                tap.run(args, host)
        host.send_plan.assert_not_called()

    def test_a_hold_longer_than_the_control_socket_takes_is_one_finger_and_waited_for(
        self,
    ) -> None:
        host = fake_host()
        host.session_time_scale.return_value = 8
        tap.run(tap.TapArgs(x=105.0, y=165.0, hold=20000), host)
        self.assertEqual(
            host.plan_multitouch_fit.call_args.args[0],
            [[(0.0, 105.0, 165.0), (20000.0, 105.0, 165.0)]],
        )
        self.assertEqual(host.send_plan.call_args.kwargs["timeout"], 10 + 20 * 8)
        host._control_socket_call.assert_not_called()

    def drag(
        self, fail: type[Exception] | None = None, **over: str | None
    ) -> tuple[mock.Mock, dict]:
        host = fake_host()
        host.Fail = fail
        args = argparse.Namespace(
            x1=105.0,
            y1=165.0,
            x2=186.0,
            y2=110.0,
            ms=500,
            duration=None,
            between=None,
            ease=None,
            curve=None,
            no_kick=False,
            hold="300ms",
            after="15000ms",
        )
        vars(args).update(over)
        host.parse_dur.return_value = (500, "app")
        host.dur.side_effect = lambda raw, *a, **k: raw
        host.SWIPE_MAX_MS = 60000
        return host, command_input.swipe(args, host)

    def test_swipe_hold_is_the_old_drag_path(self) -> None:
        host, result = self.drag()
        self.assertEqual(
            host.plan_multitouch_fit.call_args.args[0],
            [
                [
                    (0.0, 105.0, 165.0),
                    (300.0, 105.0, 165.0),
                    (800.0, 186.0, 110.0),
                    (15800.0, 186.0, 110.0),
                ]
            ],
        )
        self.assertEqual(
            (result["hold_ms"], result["after_ms"], result["duration_ms"]),
            (300, 15000, 15800.0),
        )
        host.plan_swipe.assert_called_once()  # only the early shape check: the drag is not a swipe plan

    def test_swipe_refuses_what_a_drag_cannot_do(self) -> None:
        refused = type(
            "Fail",
            (Exception,),
            {
                "__init__": lambda self, kind, message, **extra: Exception.__init__(
                    self, message
                )
            },
        )
        for over, why in (
            ({"hold": None}, "--after goes with --hold"),
            ({"ease": "linear"}, "no --ease or --curve"),
            ({"curve": "pan"}, "no --ease or --curve"),
        ):
            with self.subTest(over=over), self.assertRaisesRegex(refused, why):
                self.drag(fail=refused, **over)

    def test_code_mode_drag_sends_swipe_with_the_old_defaults(self) -> None:
        drag = {"kind": "drag", "fromPoint": {"x": 1, "y": 2}, "to": {"x": 3, "y": 4}}
        self.assertEqual(
            VERBS.gesture_args(dict(drag)),
            ("swipe", {"pos": [1, 2, 3, 4], "flags": {"hold": "1000ms"}}),
        )
        self.assertEqual(
            VERBS.gesture_args(dict(drag, holdMs=200, moveMs=500, afterMs=50)),
            (
                "swipe",
                {"pos": [1, 2, 3, 4, 500], "flags": {"hold": "200ms", "after": "50ms"}},
            ),
        )


if __name__ == "__main__":
    unittest.main()
