"""d.when(event, handler): events are checked after each call on the run's device returns, through the real prelude and broker."""

import json
import unittest
from pathlib import Path
from typing import Any

import codemode_bridge as bridge


def node(i: int, label: str, **kwargs: object) -> dict[str, Any]:
    return (
        dict(i=i, p=-1, cls="UILabel", label=label, vis=True, c=[100, i * 15 + 25])
        | kwargs
    )


def tree(*nodes: dict[str, Any]) -> dict[str, Any]:
    return dict(ok=True, nodes=list(nodes), truncated=False)


ALERT = tree(
    node(1, "Allow access?", cls="UIAlertController"),
    node(2, "Allow", p=1, button=True),
)
PLAIN = tree(node(1, "Home"))


class Device:
    """A fake CLI: each verb answers from a queue, else a default; every argv is kept."""

    def __init__(self, **queues: list[dict[str, Any]]) -> None:
        self.queues = {verb: list(replies) for verb, replies in queues.items()}
        self.argv: list[list[str]] = []

    def verb(self, argv: list[str]) -> str:
        return "look --raw" if argv[:2] == ["look", "--raw"] else argv[0]

    def __call__(self, argv: list[str], *_: object, **__: object) -> dict[str, Any]:
        argv = argv[3:]
        self.argv.append(argv)
        verb = self.verb(argv)
        queue = self.queues.get(verb)
        if queue:
            return queue.pop(0)
        if verb == "look --raw":
            return PLAIN
        if verb == "look":
            return {
                "ok": True,
                "rows": [{"ref": "e2~s9", "label": "Allow", "c": [100, 55]}],
            }
        if verb == "logs":
            return {"ok": True, "cursor": "1:2:3", "lines": [], "truncated": False}
        if verb == "status":
            return {"ok": True, "state": "ready", "app_alive": True}
        return {"ok": True, "effect": {"screen_changed": False}}

    def verbs(self) -> list[str]:
        return [self.verb(argv) for argv in self.argv]


@unittest.skipUnless(bridge.NODE, "node is needed to run the guest prelude")
class Events(unittest.TestCase):
    def run_script(self, script: str, device: Device) -> tuple[int, str]:
        code, out, _ = bridge.run_guest(script, device)
        return code, out.strip()

    def test_no_handler_reads_nothing_more(self) -> None:
        device = Device(tap=[{"ok": True, "effect": {"screen_changed": True}}])
        code, out = self.run_script('d.tap("Next"); d.tap("Next")', device)
        self.assertEqual((code, device.verbs()), (0, ["tap", "tap"]), out)

    def test_an_alert_fires_once_and_its_handler_taps_a_button(self) -> None:
        changed = {"ok": True, "effect": {"screen_changed": True}}
        device = Device(
            tap=[changed, changed, changed],
            **{"look --raw": [PLAIN, ALERT, ALERT, PLAIN]},
        )
        code, out = self.run_script(
            'const seen = []; const sub = d.when("alert", e => { seen.push([e.call, e.alert.title]); e.tap("Allow"); });'
            ' d.tap("Ask"); d.tap("Ask"); return {seen, fired: sub.fired}',
            device,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            json.loads(out.splitlines()[-1]),
            {"seen": [["tap", "Allow access?"]], "fired": 1},
        )
        # on (no alert yet), Ask (alert: handler taps Allow, which raises no event), Ask again (the same alert: not again)
        self.assertEqual(
            device.verbs(),
            ["look --raw", "tap", "look --raw", "look", "tap", "tap", "look --raw"],
        )
        self.assertEqual(device.argv[4][-1], "@e2~s9")

    def test_a_uikit_alert_lists_each_button_once(self) -> None:
        # a UIKit alert button holds a label view with the same text and center: one action, so e.tap finds it
        uikit = tree(
            node(1, "Allow access?", cls="UIAlertController"),
            node(2, "Allow", p=1, button=True, c=[275, 497]),
            node(3, "Allow", p=2, button=True, c=[275, 497]),
            node(4, "Don't Allow", p=1, button=True, c=[127, 497]),
            node(5, "Don't Allow", p=4, button=True, c=[127, 497]),
        )
        device = Device(
            look=[
                {
                    "ok": True,
                    "rows": [{"ref": "e2~s9", "label": "Allow", "c": [275, 497]}],
                }
            ],
            **{"look --raw": [uikit]},
        )
        code, out = self.run_script(
            'let labels; d.when("alert", e => { labels = e.alert.actions.map(a => a.label); e.tap("Allow"); }); return labels',
            device,
        )
        self.assertEqual(
            (code, json.loads(out.splitlines()[-1])), (0, ["Allow", "Don't Allow"]), out
        )
        self.assertEqual(device.verbs()[-1], "tap")

    def test_an_alert_already_up_fires_at_once(self) -> None:
        device = Device(**{"look --raw": [ALERT]})
        code, out = self.run_script(
            'let n = 0; d.when("alert", () => { n++; }); return n', device
        )
        self.assertEqual((code, out.splitlines()[-1]), (0, "1"), out)

    def test_a_failed_wait_is_tried_once_more_after_an_alert_handler_acted(
        self,
    ) -> None:
        missing = {
            "ok": False,
            "error": "not-found",
            "message": "Done is not on screen",
        }
        device = Device(wait=[missing, {"ok": True}], **{"look --raw": [PLAIN, ALERT]})
        code, out = self.run_script(
            'd.when("alert", e => e.tap("Allow")); d.wait("Done"); return "waited"',
            device,
        )
        self.assertEqual((code, out.splitlines()[-1]), (0, "waited"), out)
        self.assertEqual(
            device.verbs(),
            ["look --raw", "wait", "wait", "look --raw", "look", "tap", "wait", "wait"],
        )

    def test_a_failed_tap_is_never_tried_again(self) -> None:
        missing = {
            "ok": False,
            "error": "not-found",
            "message": "Save is not on screen",
        }
        device = Device(tap=[missing], **{"look --raw": [PLAIN, ALERT]})
        code, out = self.run_script(
            'd.when("alert", e => e.tap("Allow"));'
            ' try { d.tap("Save"); } catch (e) { return [e.code, e.events]; }',
            device,
        )
        self.assertEqual(
            (code, json.loads(out.splitlines()[-1])), (0, ["not-found", ["alert"]]), out
        )
        self.assertEqual(
            device.verbs().count("tap"), 2
        )  # Save, then the handler's Allow; Save is not sent again

    def test_screen_fires_only_when_a_call_says_the_screen_changed(self) -> None:
        device = Device(
            tap=[
                {"ok": True, "effect": {"screen_changed": True}},
                {"ok": True, "effect": {"screen_changed": False}},
            ]
        )
        code, out = self.run_script(
            'const calls = []; d.when("screen", e => calls.push(e.call)); d.tap("A"); d.tap("B"); return calls',
            device,
        )
        self.assertEqual((code, json.loads(out.splitlines()[-1])), (0, ["tap"]), out)
        self.assertEqual(device.verbs(), ["tap", "tap"])  # screen costs no read

    def test_an_unsettled_actions_change_comes_with_the_next_reply(self) -> None:
        later = {
            "ok": True,
            "rows": [],
            "previous_input": {"effect": {"screen_changed": True}},
        }
        device = Device(tap=[{"ok": True, "settled": False}], look=[later])
        code, out = self.run_script(
            'const calls = []; d.when("screen", e => calls.push(e.call)); d.tap("A"); d.look(); return calls',
            device,
        )
        self.assertEqual((code, json.loads(out.splitlines()[-1])), (0, ["look"]), out)

    def test_a_handlers_own_calls_raise_no_events(self) -> None:
        changed = {"ok": True, "effect": {"screen_changed": True}}
        device = Device(tap=[changed, changed, changed])
        code, out = self.run_script(
            'let n = 0; d.when("screen", () => { n++; d.tap("Back"); }); d.tap("Go"); return n',
            device,
        )
        self.assertEqual((code, out.splitlines()[-1]), (0, "1"), out)

    def test_a_crash_fires_once_with_the_call_that_saw_it(self) -> None:
        dead = {"ok": True, "state": "ready", "app_alive": False}
        device = Device(
            tap=[
                {"ok": True, "effect": {"screen_changed": True}},
                {"ok": True, "effect": {"screen_changed": True}},
            ],
            status=[{"ok": True, "app_alive": True}, dead, dead],
        )
        code, out = self.run_script(
            'const seen = []; d.when("crash", e => seen.push([e.call, e.app_alive])); d.tap("Crash"); d.tap("Again"); return seen',
            device,
        )
        self.assertEqual(
            (code, json.loads(out.splitlines()[-1])), (0, [["tap", False]]), out
        )
        self.assertEqual(device.verbs(), ["status", "tap", "status", "tap"])

    def test_log_lines_fire_from_a_cursor_of_their_own(self) -> None:
        def logs(lines: list[str], cursor: str) -> dict[str, Any]:
            return {"ok": True, "cursor": cursor, "lines": lines, "truncated": False}

        device = Device(
            logs=[
                logs(["old"], "0:0:1"),
                logs(["boom", "boom 2"], "0:0:3"),
                logs(["mine"], "0:0:4"),
                logs([], "0:0:4"),
            ]
        )
        code, out = self.run_script(
            'const lines = []; d.when("log", e => lines.push(e.line), {source: "native", grep: "boom"});'
            ' d.tap("Go"); const own = d.logs({source: "native", sinceLast: true}); return [lines, own.lines]',
            device,
        )
        self.assertEqual(
            (code, json.loads(out.splitlines()[-1])),
            (0, [["boom", "boom 2"], ["mine"]]),
            out,
        )
        windows = [
            arg
            for argv in device.argv
            if argv[0] == "logs"
            for arg in argv
            if arg.startswith("--broker-window=")
        ]
        # the handler's priming read and its read after the tap; then the script's own sinceLast starts from nothing
        self.assertEqual(
            windows,
            [
                "--broker-window=",
                "--broker-window=0:0:1",
                "--broker-window=",
                "--broker-window=0:0:3",
            ],
        )

    def test_once_and_off(self) -> None:
        changed = {"ok": True, "effect": {"screen_changed": True}}
        device = Device(tap=[changed, changed, changed])
        code, out = self.run_script(
            'let a = 0, b = 0; d.when("screen", () => a++, {once: true}); const sub = d.when("screen", () => b++);'
            ' d.tap("1"); sub.off(); d.tap("2"); return [a, b, sub.fired]',
            device,
        )
        self.assertEqual((code, json.loads(out.splitlines()[-1])), (0, [1, 1, 1]), out)

    def test_refusals_name_the_fix(self) -> None:
        for script, words in (
            ('d.when("buyer")', 'another device is d.on(\\"buyer\\")'),
            ('d.when("alret", () => {})', 'did you mean \\"alert\\"?'),
            ('d.when("alert")', "takes a handler function second"),
            ('d.when("alert", () => {}, {grep: "x"})', 'refused grep for \\"alert\\"'),
            ('d.on("b").when("alert", () => {})', "runs on the run's own device"),
        ):
            with self.subTest(script=script):
                code, out = self.run_script(
                    f'try {{ {script}; return "ran"; }} catch (e) {{ return JSON.stringify([e.name, e.message]); }}',
                    Device(),
                )
                self.assertEqual(code, 0, out)
                self.assertIn("TypeError", out)
                self.assertIn(words, out)


@unittest.skipUnless(bridge.NODE, "node is needed to run the guest prelude")
class ReviewFindings(unittest.TestCase):
    """REVIEW-2228: each finding, as a test that failed before its fix."""

    def last(self, script: str, device: Device) -> object:
        code, out, _ = bridge.run_guest(script, device)
        self.assertEqual(code, 0, out)
        return json.loads(out.strip().splitlines()[-1])

    def test_a_status_that_cannot_say_is_no_crash(self) -> None:
        unknown = {"ok": True, "state": "ready"}  # no app_alive: before the first frame
        device = Device(
            status=[unknown, unknown],
            tap=[{"ok": True, "effect": {"screen_changed": True}}],
        )
        self.assertEqual(
            self.last(
                'let n = 0; d.when("crash", () => n++); d.tap("A"); return n', device
            ),
            0,
        )

    def test_a_relaunch_rearms_crash(self) -> None:
        dead, alive = {"ok": True, "app_alive": False}, {"ok": True, "app_alive": True}
        changed = {"ok": True, "effect": {"screen_changed": True}}
        device = Device(status=[alive, dead, alive, dead], tap=[changed, changed])
        got = self.last(
            'const c = []; d.when("crash", e => c.push(e.call)); d.tap("Crash"); d.relaunch(); d.tap("Crash"); return c',
            device,
        )
        self.assertEqual(
            got, ["tap", "tap"]
        )  # the second crash, after the relaunch, is reported too

    def test_a_failed_event_read_never_fails_the_call(self) -> None:
        device = Device(
            tap=[{"ok": True, "effect": {"screen_changed": True}}],
            **{
                "look --raw": [
                    PLAIN,
                    {"ok": False, "error": "not-found", "message": "no tree"},
                ]
            },
        )
        got = self.last(
            'd.when("alert", () => {}); const r = d.tap("Go"); return [r.ok, r.event_failures.map(f => f.event)]',
            device,
        )
        self.assertEqual(got, [True, ["alert"]])
        self.assertEqual(device.verbs().count("tap"), 1)

    def test_a_failed_calls_own_error_survives_a_failed_event_read(self) -> None:
        unmet = {"ok": False, "error": "expectation", "message": "Done is not visible"}
        device = Device(
            expect=[unmet],
            logs=[
                {"ok": True, "cursor": "0:0:1", "lines": [], "truncated": False},
                {"ok": False, "error": "not-found", "message": "no logs"},
            ],
        )
        got = self.last(
            'd.when("log", () => {}); try { d.expect({visible: "Done"}); } catch (e) { return [e.code, e.event_failures.map(f => f.event)]; }',
            device,
        )
        self.assertEqual(got, ["expectation", ["log"]])

    def test_a_when_inside_a_handler_keeps_its_calls_quiet(self) -> None:
        changed = {"ok": True, "effect": {"screen_changed": True}}
        device = Device(tap=[changed, changed, changed])
        got = self.last(
            'let n = 0; d.when("screen", () => { n++; d.when("log", () => {}); d.tap("Back"); }); d.tap("Go"); return n',
            device,
        )
        self.assertEqual(got, 1)

    def test_a_new_alert_handler_does_not_refire_the_others(self) -> None:
        device = Device(**{"look --raw": [ALERT, ALERT]})
        got = self.last(
            'let a = 0, b = 0; d.when("alert", () => a++); d.when("alert", () => b++); return [a, b]',
            device,
        )
        self.assertEqual(got, [1, 1])

    def test_a_new_handlers_first_read_still_reaches_the_others(self) -> None:
        # the alert came up during a call that read nothing; a handler added then must not hide it from the first one
        device = Device(**{"look --raw": [PLAIN, ALERT]})
        got = self.last(
            'let a = 0, b = 0; d.when("alert", () => a++); d.wait({ms: 10}); d.when("alert", () => b++); return [a, b]',
            device,
        )
        self.assertEqual(got, [1, 1])

    def test_an_expect_for_change_is_not_retried(self) -> None:
        unmet = {"ok": False, "error": "expectation", "message": "nothing changed"}
        device = Device(expect=[unmet, {"ok": True}], **{"look --raw": [PLAIN, ALERT]})
        got = self.last(
            'd.when("alert", e => e.tap("Allow")); try { d.expect({change: true}); return ["passed"]; } catch (e) { return [e.code]; }',
            device,
        )
        self.assertEqual(got, ["expectation"])
        self.assertEqual(device.verbs().count("expect"), 1)


EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "run"


@unittest.skipUnless(bridge.NODE, "node is needed to run the guest prelude")
class Examples(unittest.TestCase):
    def test_allow_prompts(self) -> None:
        missing = {
            "ok": False,
            "error": "not-found",
            "message": "Location shared is not on screen",
        }
        device = Device(wait=[missing, {"ok": True}], **{"look --raw": [PLAIN, ALERT]})
        code, out, _ = bridge.run_guest(
            (EXAMPLES / "allow-prompts.js").read_text(), device
        )
        self.assertEqual((code, out.strip().splitlines()[-1]), (0, "shared"), out)
        self.assertEqual(device.verbs().count("tap"), 2)

    def test_report_a_crash(self) -> None:
        changed = {"ok": True, "effect": {"screen_changed": True}}
        device = Device(
            tap=[changed, changed],
            status=[
                {"ok": True, "app_alive": True},
                {"ok": True, "app_alive": True},
                {"ok": True, "app_alive": False},
            ],
        )
        code, out, _ = bridge.run_guest(
            (EXAMPLES / "report-a-crash.js").read_text(), device
        )
        self.assertEqual(
            (code, json.loads(out.strip().splitlines()[-1])),
            (0, [{"after": "tap", "code": None}]),
            out,
        )
        self.assertEqual(
            device.verbs(), ["status", "tap", "status", "tap", "status"]
        )  # stops after Save

    def test_pinch_rotate_swipe(self) -> None:
        device = Device()
        code, out, _ = bridge.run_guest(
            (EXAMPLES / "pinch-rotate-swipe.js").read_text(), device
        )
        self.assertEqual((code, out.strip().splitlines()[-1]), (0, "done"), out)
        self.assertEqual(
            [argv[:2] for argv in device.argv],
            [
                ["gesture", "pinch"],
                ["gesture", "rotate"],
                ["swipe", "--no-settle"],
                ["gesture", "multitouch"],
            ],
        )


if __name__ == "__main__":
    unittest.main()
